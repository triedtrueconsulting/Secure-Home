import contextlib
import http.client
import io
import json
import lzma
import os
import re
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from ruamel.yaml import YAML

ROOT = Path(__file__).parents[2]
COMMAND = ROOT / "truenas/command"
sys.path[:0] = [str(COMMAND), str(ROOT / "usb-os"), str(ROOT / "tapo-bridge")]
import center

# The laptop's real service, so that both sides are tested together
from secure_home import alerts, phones

PASSWORD = "a long password"
CLIP = bytes(range(256)) * 40
NAME = "/clips/gate/1700000000-1700000030"


class FakeControl(BaseHTTPRequestHandler):
    """The laptop's control center, with one camera."""

    asked: list[str] = []
    live_error: str | None = None

    def do_GET(self) -> None:
        self.asked.append(self.path)
        status, body = 200, CLIP
        if self.path == "/api/watch":
            camera = {"name": "gate", "time": 1700000000, "can_go_live": True}
            pictures = {"picture": f"{NAME}.jpg", "large": f"{NAME}.large.jpg"}
            seen = {"kind": "camera", "what": "Movement", "place": "gate"}
            seen |= {"time": 1700000000, "picture": f"{NAME}.jpg"}
            body = json.dumps(
                {
                    "cameras": [camera | pictures],
                    "activity": [seen | {"clip": f"{NAME}.mp4"}],
                }
            ).encode()
        elif self.path.startswith("/live/") and self.live_error:
            status, body = 503, json.dumps({"error": self.live_error}).encode()
        self.send_response(status)
        if not self.path.startswith("/live/") or status != 200:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.asked.append(json.loads(body))
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *_) -> None:
        pass


class CenterTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        self.laptop_folder, self.state = base / "laptop", base / "nas"
        self.spool = base / "spool"
        for each in (self.laptop_folder, self.state, self.spool):
            each.mkdir()
        FakeControl.asked, FakeControl.live_error = [], None
        control = ThreadingHTTPServer(("127.0.0.1", 0), FakeControl)
        self.serve(control)
        self.silent = False
        local = [center.ipaddress.ip_network("127.0.0.0/8")]
        self.patch(phones, "FOLDER", self.laptop_folder)
        self.patch(phones, "CODE", self.laptop_folder / "code.json")
        self.patch(phones, "CONTROL", control.server_address)
        self.patch(phones, "is_silent", lambda: self.silent)
        self.patch(phones.overview, "camera_health", dict)
        self.patch(phones.sounds, "view", dict)
        places = [
            (pattern, control.server_address if place[1] == 8080 else place)
            for pattern, place in phones.FILES
        ]
        self.patch(phones, "FILES", places)
        self.patch(alerts, "APP", self.spool)
        self.patch(alerts, "SETTINGS", base / "none.json")
        self.patch(phones.shutil, "chown", lambda *_, **__: None)
        self.patch(center, "HOME_NETWORKS", local)
        self.patch(center, "RETRY_SECONDS", (0.1,))
        self.board = phones.AlertBoard(self.spool)
        self.laptop = phones.PhoneServer(("127.0.0.1", 0), self.board)
        self.serve(self.laptop)
        self.patch(center, "LAPTOP_PORT", self.laptop.server_port)
        self.printed = io.StringIO()
        quiet = contextlib.redirect_stdout(self.printed)
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)
        self.center = center.Center(("127.0.0.1", 0), self.state)
        self.serve(self.center)
        self.center.laptop.start()
        self.cookie = ""

    def patch(self, *details) -> None:
        patch = mock.patch.object(*details)
        patch.start()
        self.addCleanup(patch.stop)

    def serve(self, server) -> None:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def ask(self, method, path, body=None, **headers):
        link = http.client.HTTPSConnection(
            "127.0.0.1",
            self.center.server_port,
            timeout=10,
            context=ssl._create_unverified_context(),
        )
        self.addCleanup(link.close)
        if isinstance(body, dict):
            body = json.dumps(body)
            headers.setdefault("Content-Type", "application/json")
        link.request(method, path, body, {"Cookie": self.cookie} | headers)
        return link.getresponse()

    def post(self, path, body, **headers):
        answer = self.ask("POST", path, body, **headers)
        if cookie := answer.getheader("Set-Cookie"):
            self.cookie = cookie.partition(";")[0]
        return answer.status, json.loads(answer.read())

    def code(self) -> str:
        phones.make_code({})
        return phones.view()["code"]

    def set_up(self, password=PASSWORD):
        body = {"address": "127.0.0.1", "code": self.code(), "password": password}
        result = self.post("/api/setup", body)
        self.assertEqual(result, (200, {}))

    def until(self, check) -> None:
        end = time.monotonic() + 10
        while not check():
            self.assertLess(time.monotonic(), end, "It took too long")
            time.sleep(0.02)

    def connected(self) -> None:
        self.until(lambda: self.center.laptop.view()["connected"])

    def titles(self) -> list[str]:
        return [alert["title"] for alert in self.center.laptop.view()["alerts"]]

    def test_nothing_is_shown_before_signing_in(self) -> None:
        self.set_up()
        self.cookie = ""
        for path in ("/api/events", "/api/live-problem", f"/laptop{NAME}.mp4"):
            self.assertEqual(self.ask("GET", path).status, 401, path)
        self.assertEqual(self.post("/api/laptop", {"address": "127.0.0.1"})[0], 401)
        start = json.loads(self.ask("GET", "/api/start").read())
        self.assertEqual(start, {"set_up": True, "signed_in": False, "here": False})
        self.assertEqual(self.post("/api/sign-in", {"password": PASSWORD})[0], 200)
        self.assertEqual(self.ask("GET", f"/laptop{NAME}.mp4").status, 200)
        self.assertEqual(self.post("/api/sign-out", {})[0], 200)
        self.assertEqual(self.ask("GET", f"/laptop{NAME}.mp4").status, 401)

    def test_page_shows_cameras_recordings_and_alerts(self) -> None:
        alerts.send("Before", "")
        self.board.collect()
        self.set_up()
        self.assertEqual([p["name"] for p in phones.view()["phones"]], [center.NAME])
        events = self.ask("GET", "/api/events")

        def newest(check):
            while True:
                line = events.readline().decode()
                if line.startswith("data: ") and check(shown := json.loads(line[6:])):
                    return shown

        shown = newest(lambda one: one["cameras"] and one["alerts"])
        self.assertTrue(shown["connected"])
        self.assertEqual(shown["cameras"][0]["large"], f"/laptop{NAME}.large.jpg")
        self.assertEqual(shown["cameras"][0]["live"], "/laptop/live/gate.mp4")
        self.assertEqual(shown["recordings"][0]["clip"], f"/laptop{NAME}.mp4")
        alerts.send("Movement at Gate", "02:10", urgent=True, camera="gate")
        started = time.monotonic()
        self.board.collect()
        alert = newest(lambda one: len(one["alerts"]) > 1)["alerts"][0]
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(
            (alert["title"], alert["urgent"], alert["camera"]),
            ("Movement at Gate", True, "gate"),
        )
        self.assertLess(abs(alert["time"] - time.time()), 5)

    def test_silent_mode_arrives(self) -> None:
        self.silent = True
        self.set_up()
        self.until(lambda: self.center.laptop.view()["silent"])

    def test_missed_alerts_arrive_once_after_a_restart(self) -> None:
        self.set_up()
        alerts.send("One", "")
        self.board.collect()
        self.until(lambda: self.titles() == ["One"])
        again = center.Laptop(self.state)
        alerts.send("Two", "")
        self.board.collect()
        again.start()
        self.until(
            lambda: again.view()["connected"] and len(again.view()["alerts"]) > 1
        )
        self.assertEqual([a["title"] for a in again.view()["alerts"]], ["Two", "One"])

    def test_another_laptop_keeps_the_numbers_of_the_alerts_going_up(self) -> None:
        self.set_up()
        alerts.send("One", "")
        self.board.collect()
        [one] = self.center.laptop.alerts_after(0, 10)
        self.assertEqual(self.center.laptop.alerts_after(one["id"], 0), [])
        self.center.laptop.link["fingerprint"] = "00" * 32  # as if it was another one
        body = {"address": "127.0.0.1", "code": self.code()}
        self.assertEqual(self.post("/api/laptop", body), (200, {}))
        [again] = self.center.laptop.alerts_after(one["id"], 10)
        self.assertGreater(again["id"], one["id"])

    def test_says_when_the_laptop_is_gone_and_back(self) -> None:
        self.set_up()
        self.connected()
        laptop = self.center.laptop
        laptop.check_gone()
        self.assertEqual(self.titles(), [])
        with laptop.changed:
            laptop._heard = (time.monotonic() - center.GONE_SECONDS - 1, time.time())
            laptop.check_gone()
            laptop.check_gone()
            self.assertEqual(self.titles(), ["The laptop stopped answering"])
        alerts.send("Movement", "")
        self.board.collect()
        self.until(lambda: len(self.titles()) == 3)
        self.assertEqual(self.titles()[1], "The laptop answers again")

    def test_removing_it_on_the_laptop_ends_its_access(self) -> None:
        self.set_up()
        self.connected()
        phones.remove({"id": phones.view()["phones"][0]["id"]})
        self.until(
            lambda: "no longer accepts" in str(self.center.laptop.view()["problem"])
        )
        self.assertEqual(self.ask("GET", "/laptop/live/gate.mp4").status, 503)
        body = {"address": "127.0.0.1", "code": self.code()}
        self.assertEqual(self.post("/api/laptop", body), (200, {}))
        self.connected()

    def test_clip_in_parts_is_asked_from_the_laptop_once(self) -> None:
        self.set_up()
        path = f"/laptop{NAME}.mp4"
        whole = self.ask("GET", path)
        self.assertEqual((whole.status, whole.read()), (200, CLIP))
        for wanted, first, last in (
            ("bytes=0-1", 0, 1),
            ("bytes=100-", 100, len(CLIP) - 1),
            ("bytes=-10", len(CLIP) - 10, len(CLIP) - 1),
            ("bytes=5-999999", 5, len(CLIP) - 1),
        ):
            part = self.ask("GET", path, Range=wanted)
            self.assertEqual(part.status, 206)
            self.assertEqual(
                part.getheader("Content-Range"), f"bytes {first}-{last}/{len(CLIP)}"
            )
            self.assertEqual(part.read(), CLIP[first : last + 1])
        self.assertEqual(self.ask("GET", path, Range="bytes=99999-").status, 416)
        self.assertEqual(FakeControl.asked.count(f"{NAME}.mp4"), 1)

    def test_old_clips_make_room(self) -> None:
        self.set_up()
        self.patch(center, "CACHE_BYTES", len(CLIP))
        self.ask("GET", f"/laptop{NAME}.mp4").read()
        self.ask("GET", f"/laptop{NAME}.jpg").read()
        self.assertEqual(len(list((self.state / "clips").iterdir())), 1)

    def test_live_view_and_why_it_did_not_start(self) -> None:
        self.set_up()
        self.assertEqual(self.ask("GET", "/laptop/live/gate.mp4").read(), CLIP)
        FakeControl.live_error = "The camera is asleep"
        self.assertEqual(self.ask("GET", "/laptop/live/gate.mp4").status, 503)
        problem = json.loads(self.ask("GET", "/api/live-problem").read())
        self.assertEqual(problem, {"problem": "The camera is asleep"})

    def test_asks_the_laptop_for_nothing_but_pictures_and_video(self) -> None:
        self.set_up()
        for path in (
            "/laptop/home",
            "/laptop/sounds/play",
            "/laptop/clips/../../api/phones",
            "/laptop/frigate/api/events/../config/clip.mp4",
            "/laptop/live/gate.mp4?motion=1",
            "/center.py",
            "/../state/laptop.json",
        ):
            self.assertEqual(self.ask("GET", path).status, 404, path)

    def test_wrong_passwords_are_limited(self) -> None:
        self.set_up()
        for _ in range(center.MAX_WRONG):
            self.assertEqual(self.post("/api/sign-in", {"password": "no"})[0], 403)
        self.assertEqual(self.post("/api/sign-in", {"password": PASSWORD})[0], 429)

    def test_setup_needs_the_code_and_a_long_password(self) -> None:
        body = {"address": "127.0.0.1", "code": self.code(), "password": "short"}
        self.assertEqual(self.post("/api/setup", body)[0], 400)
        body |= {"password": PASSWORD, "code": "AAAA-AAAA-AAAA"}
        self.assertEqual(
            self.post("/api/setup", body), (403, {"error": "That code is not right"})
        )
        self.assertFalse(self.center.door.is_set)
        self.patch(center, "HOME_NETWORKS", [])
        self.assertEqual(self.post("/api/setup", body)[0], 400)

    def test_forgotten_password_needs_a_code_from_the_same_laptop(self) -> None:
        self.set_up()
        old = self.cookie
        self.set_up("another password")
        self.assertEqual(self.ask("GET", f"/laptop{NAME}.jpg").status, 200)
        self.cookie = old
        self.assertEqual(self.ask("GET", f"/laptop{NAME}.jpg").status, 401)
        self.assertEqual(self.post("/api/sign-in", {"password": PASSWORD})[0], 403)
        # Another computer at that address is not even told anything.
        self.center.laptop.link["fingerprint"] = "00" * 32
        body = {"address": "127.0.0.1", "code": self.code(), "password": PASSWORD}
        status, answer = self.post("/api/setup", body)
        self.assertEqual(status, 503)
        self.assertIn("Another computer", answer["error"])

    def test_changing_the_password_signs_out_the_others(self) -> None:
        self.set_up()
        old = self.cookie
        body = {"current": "wrong one", "new": "another password"}
        self.assertEqual(self.post("/api/password", body)[0], 403)
        body["current"] = PASSWORD
        self.assertEqual(self.post("/api/password", body)[0], 200)
        self.assertEqual(self.ask("GET", f"/laptop{NAME}.jpg").status, 200)
        self.cookie = old
        self.assertEqual(self.ask("GET", f"/laptop{NAME}.jpg").status, 401)

    def test_new_address_keeps_the_connection_and_the_alerts(self) -> None:
        self.set_up()
        alerts.send("One", "")
        self.board.collect()
        self.until(lambda: self.titles() == ["One"])
        body = {"address": "127.0.0.1", "code": ""}
        self.assertEqual(self.post("/api/laptop", body), (200, {}))
        self.connected()
        self.assertEqual(self.titles(), ["One"])

    def test_refuses_other_websites_and_unreadable_requests(self) -> None:
        self.set_up()
        for headers in (
            {"Origin": "https://example.com"},
            {"Content-Type": "text/plain"},
        ):
            self.assertIn(self.post("/api/sign-out", {}, **headers)[0], (400, 403))
        for length in ("-1", "99999", "x"):
            answer = self.ask("POST", "/api/sign-in", **{"Content-Length": length})
            self.assertEqual(answer.status, 400, length)
        self.assertEqual(self.ask("GET", f"/laptop{NAME}.jpg").status, 200)

    def test_secrets_are_not_printed_or_readable_by_others(self) -> None:
        self.set_up()
        self.connected()
        token = self.center.laptop.link["token"]
        self.assertNotIn(token, self.printed.getvalue())
        self.assertNotIn(token, json.dumps(self.center.laptop.view()))
        for name in ("laptop.json", "password.json", "sessions.json", "center.key"):
            self.assertEqual((self.state / name).stat().st_mode & 0o077, 0, name)
        self.assertNotIn(PASSWORD, (self.state / "password.json").read_text())

    def test_shows_the_copies_and_nothing_else_there(self) -> None:
        copies, shared = self.state / "copies", self.state / "shared"
        day = "2026-01-31"
        clip = f"gate/{day}/{day} 22-15-04 to 22-15-34 gate.mp4"
        report = f"Incident reports/{day}/{day} 22-15-04 to 22-40-00 person (2).zip"
        for name in (clip, report, f"gate/{day}/secret.txt", ".incoming/abc"):
            (copies / name).parent.mkdir(parents=True, exist_ok=True)
            (copies / name).write_bytes(CLIP)
        shared.mkdir()
        self.patch(center.extras, "COPIES", copies)
        self.patch(center.extras, "SHARED", shared)
        self.assertEqual(self.ask("GET", "/api/copies").status, 401)
        self.set_up()
        address = json.loads((shared / "laptop.json").read_text())
        self.assertEqual(address, {"address": "127.0.0.1"})
        self.assertEqual(json.loads(self.ask("GET", "/api/copies").read()), [day])
        found = json.loads(self.ask("GET", f"/api/copies/{day}").read())
        self.assertEqual([one["report"] for one in found], [True, False])
        self.assertEqual((found[1]["camera"], found[1]["time"]), ("gate", "22:15"))
        part = self.ask("GET", found[1]["address"], Range="bytes=5-9")
        self.assertEqual((part.status, part.read()), (206, CLIP[5:10]))
        self.assertEqual(self.ask("GET", found[0]["address"]).read(), CLIP)
        for wrong in (
            f"/copies/gate/{day}/secret.txt",
            "/copies/.incoming/abc",
            "/copies/../laptop.json",
            "/copies/%2e%2e/laptop.json",
            "/api/copies/..",
        ):
            self.assertEqual(self.ask("GET", wrong).status, 404, wrong)
        self.assertEqual(
            json.loads(self.ask("GET", "/api/extras").read())["copies"], None
        )
        center.write_json(shared / "copies.json", {"code": "ABCD"})
        extras = json.loads(self.ask("GET", "/api/extras").read())
        self.assertFalse(extras.pop("station")["on"])
        self.assertEqual(extras, {"copies": {"code": "ABCD"}, "plates": None})
        os.utime(shared / "copies.json", (0, 0))  # that part stopped long ago
        extras = json.loads(self.ask("GET", "/api/extras").read())
        self.assertIsNone(extras["copies"])

    def test_strangers_leave_room_for_signed_in_browsers(self) -> None:
        places = center.Places()
        places.welcome("10.0.0.9")
        taken = sum(places.take(f"10.0.1.{n % 20}") for n in range(200))
        self.assertEqual(taken, center.MAX_STRANGERS)
        self.assertTrue(places.take("10.0.0.9"))


class AppTextTest(unittest.TestCase):
    def setUp(self) -> None:
        # Another folder here has a file of the same name.
        self.text = subprocess.run(
            [sys.executable, "make_app.py", "/dev/stdout"],
            cwd=COMMAND,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.removesuffix("/dev/stdout\n")
        self.services = YAML(typ="safe").load(self.text)["services"]
        self.app = self.services["center"]

    def test_is_small_enough_to_paste(self) -> None:
        """TrueNAS refuses messages of more than 64 KB."""
        self.assertLess(len(json.dumps(self.text)), 62_000)

    def test_opens_only_its_own_ports(self) -> None:
        ports = [center.PORT, center.phone_service.PORT, center.cameras.PORT]
        self.assertEqual(self.app["ports"], [f"{port}:{port}" for port in ports])
        # The tunnel opens none, and passes on the same ones.
        tunnel = self.services["tunnel"]
        self.assertNotIn("ports", tunnel)
        self.assertNotIn("ports", self.services["station"])
        self.assertNotIn("ports", self.services["reader"])
        passed = re.search(r"echo '(.*)'", tunnel["entrypoint"][-1])[1]
        self.assertEqual(
            json.loads(passed)["TCP"],
            {str(port): {"TCPForward": f"center:{port}"} for port in ports},
        )

    def test_reading_comes_after_everything_else(self) -> None:
        """It may use what is left, and can't change a recording."""
        reader = self.services["reader"]
        others = [one for name, one in self.services.items() if name != "reader"]
        self.assertLess(
            reader["cpu_shares"] * 100, min(o["cpu_shares"] for o in others)
        )
        self.assertEqual(reader["oom_score_adj"], 1000)
        self.assertEqual(reader["mem_limit"], "1g")
        self.assertIn("recordings:/srv/secure-home:ro", reader["volumes"])
        self.assertIn("known:/known:ro", reader["volumes"])
        self.assertNotIn("lease:/lease", reader["volumes"])
        for name in ("station", "reader"):
            settings = self.services[name]["environment"]
            self.assertRegex(settings["PACKAGE_SHA256"], "^[0-9a-f]{64}$")
            self.assertIn(settings["PACKAGE_SHA256"][:16], settings["PACKAGE"])

    def test_has_the_same_code_as_the_repository(self) -> None:
        import base64

        self.assertEqual(self.services["receiver"]["command"], self.app["command"])
        letters = str.maketrans(",.:", "${}")
        packed = "".join(self.app["command"][-1].split()).translate(letters)
        program = lzma.decompress(base64.b85decode(packed))
        packed = zipfile.ZipFile(io.BytesIO(program))
        receiver = (ROOT / "truenas/copies/receiver.py").read_bytes()
        self.assertEqual(packed.read("receiver.py"), receiver)
        for name in packed.namelist():
            if name not in ("__main__.py", "receiver.py"):
                self.assertEqual(packed.read(name), (COMMAND / name).read_bytes())
        for name, _ in center.PAGES.values():
            self.assertIn(f"web/{name}", packed.namelist())

    def test_uses_the_numbers_of_the_laptop(self) -> None:
        self.assertEqual(center.LAPTOP_PORT, phones.PORT)
        self.assertEqual(center.ROUNDS, phones.ROUNDS)
        firewall = (ROOT / "usb-os/rootfs/etc/nftables.conf").read_text()
        for network in center.HOME_NETWORKS:
            self.assertTrue(re.search(re.escape(str(network)), firewall), network)


if __name__ == "__main__":
    unittest.main()
