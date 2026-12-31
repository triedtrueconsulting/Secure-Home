"""This TrueNAS runs the cameras, with and without a laptop."""

import asyncio
import http.client
import json
import re
import ssl
import subprocess
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).parents[2]
sys.path[:0] = [
    str(ROOT / part) for part in ("truenas/command", "usb-os", "tapo-bridge")
]
import extras
import phone_service
from secure_home import camera_net, clips_only, files, handover, nas_cameras
from secure_home import cameras as laptop_cameras
from secure_home.windows_link import Door
from test_command import CLIP, PASSWORD, CenterTest, center, phones

import cameras


KEY = "key"
RECORDED = int(time.time()) - 60


class FakeProgram(BaseHTTPRequestHandler):
    """The control center and the bridge of the camera program."""

    cameras: dict[str, dict] = {}
    refuse: str | None = None
    asked: list = []

    def do_GET(self) -> None:
        name = f"{RECORDED}-{RECORDED + 30}+0"
        answers = {
            "/api/phones": lambda: phones.view(),
            "/api/cameras": lambda: {n: c["host"] for n, c in self.cameras.items()},
            "/api/cameras/quality": lambda: {"cameras": self.cameras},
            "/api/clips": lambda: [{"camera": "gate", "file": name}],
            "/api/watch": lambda: {"cameras": [], "activity": []},
            "/status": lambda: {"gate": {"battery": 55}},
        }
        self.asked.append((self.path, self.headers["Host"]))
        if self.path in answers:
            self.answer(json.dumps(answers[self.path]()).encode())
        elif self.path in ("/live/gate.ts", f"/clips/gate/{name}.mp4"):
            self.answer(CLIP, length="/clips" in self.path)
        else:
            self.send_error(503, explain="The battery is low")

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.asked.append((self.path, body))
        if self.path == "/api/phones/code":
            phones.make_code({})
        elif self.refuse and self.path.startswith("/api/cameras/"):
            self.answer(json.dumps({"error": self.refuse}).encode(), 400)
            return
        elif self.path == "/api/cameras/add":
            one = {"host": body["host"], "quality": "full"}
            self.cameras[body["name"]] = one
        elif self.path == "/api/cameras/remove":
            del self.cameras[body["name"]]
        elif self.path == "/api/cameras/quality":
            self.cameras[body["name"]]["quality"] = body["quality"]
        self.answer(b"{}")

    def answer(self, body: bytes, status: int = 200, length: bool = True) -> None:
        self.send_response(status)
        if length:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_) -> None:
        pass


class CamerasTest(CenterTest):
    def setUp(self) -> None:
        super().setUp()
        self.shared = self.state.parent / "shared"
        self.shared.mkdir()
        self.patch(extras, "SHARED", self.shared)
        self.patch(phone_service, "TUNNEL", self.state / "tunnel.json")
        # The laptop of these tests is at 127.0.0.1.
        self.patch(cameras, "HOST", "localhost")
        FakeProgram.cameras, FakeProgram.refuse, FakeProgram.asked = {}, None, []
        self.program = ThreadingHTTPServer(("127.0.0.1", 0), FakeProgram)
        self.serve(self.program)
        self.patch(phones, "CONTROL", self.program.server_address)
        self.patch(
            phones, "FILES", [(p, self.program.server_address) for p, _ in phones.FILES]
        )
        self.open_door()
        self.station = self.center.station
        self.dashboard = cameras.DashboardServer(("127.0.0.1", 0), self.center)
        self.serve(self.dashboard)

    def open_door(self) -> None:
        there = self.program.server_address
        door = Door(KEY, {b"control": there, b"bridge": there})
        loop = asyncio.new_event_loop()
        server = loop.run_until_complete(
            asyncio.start_server(door.enter, "127.0.0.1", 0)
        )
        self.patch(cameras, "DOOR", server.sockets[0].getsockname()[1])
        thread = threading.Thread(target=loop.run_forever, daemon=True)
        thread.start()

        def end() -> None:
            loop.call_soon_threadsafe(loop.stop)
            thread.join()

        self.addCleanup(end)

    def log_code(self) -> str:
        return re.findall(r"password: (\S+)", self.printed.getvalue())[-1]

    def start(self) -> None:
        body = {"here": True, "code": self.log_code(), "password": PASSWORD}
        self.assertEqual(self.post("/api/setup", body), (200, {}))
        self.runs()

    def runs(self) -> None:
        told = {"state": "on", "problem": None, "key": KEY}
        (self.shared / "station.json").write_text(json.dumps(told))
        if not self.station.ready():
            self.station.connect()

    def control(self, method, path, body=None, cookie=None, **headers):
        link = http.client.HTTPSConnection(
            "127.0.0.1",
            self.dashboard.server_port,
            timeout=10,
            context=ssl._create_unverified_context(),
        )
        self.addCleanup(link.close)
        cookie = self.cookie if cookie is None else cookie
        kind = {"Content-Type": "application/json", "Cookie": cookie}
        link.request(method, path, body, kind | headers)
        answer = link.getresponse()
        return answer, answer.read()

    def test_starts_without_a_laptop(self) -> None:
        body = {"here": True, "code": "AAAA-AAAA-AAAA", "password": PASSWORD}
        self.assertEqual(self.post("/api/setup", body)[0], 403)
        self.assertFalse(self.station.on)
        first = self.log_code()
        self.start()
        self.connected()
        self.assertEqual(self.station.view()["state"], "ready")
        self.assertTrue(self.center.laptop.view()["here"])
        wanted = json.loads((self.shared / "run-cameras.json").read_text())
        self.assertEqual(wanted, {"on": True, "networks": ["127.0.0.0/24"]})
        # The code works once, also for a forgotten password.
        body = {"here": True, "code": first, "password": "another password"}
        self.assertEqual(self.post("/api/setup", body)[0], 403)
        body["code"] = self.log_code()
        self.assertEqual(self.post("/api/setup", body)[0], 200)
        self.assertTrue(self.station.ready())

    def test_too_many_guesses_of_the_code_are_refused(self) -> None:
        body = {"here": True, "code": "WRONG", "password": PASSWORD}
        for _ in range(center.MAX_WRONG):
            self.post("/api/setup", body)
        body["code"] = self.log_code()
        self.assertNotEqual(self.post("/api/setup", body)[0], 200)
        self.assertFalse(self.center.door.is_set)

    def test_control_center_needs_the_same_sign_in(self) -> None:
        self.start()
        for method, path in (("GET", "/api/cameras"), ("POST", "/api/cameras/add")):
            answer, _ = self.control(method, path, "{}", cookie="")
            self.assertEqual(answer.status, 401)
        self.assertEqual(self.control("GET", "/", cookie="")[0].status, 303)
        answer, body = self.control("GET", "/api/cameras")
        self.assertEqual((answer.status, body), (200, b"{}"))
        self.assertIn(
            "frame-ancestors 'none'", answer.getheader("Content-Security-Policy")
        )
        # The program only answers to its own name.
        self.assertIn(("/api/cameras", cameras.CONTROL_HOST), FakeProgram.asked)
        camera = json.dumps({"name": "gate", "host": "192.168.1.50"})
        other = {"Origin": "https://example.com"}
        answer, _ = self.control("POST", "/api/cameras/add", camera, **other)
        self.assertEqual(answer.status, 403)
        length = {"Content-Length": "-1"}
        answer, _ = self.control("POST", "/api/cameras/add", None, **length)
        self.assertEqual(answer.status, 400)
        self.assertEqual(FakeProgram.cameras, {})
        self.control("POST", "/api/cameras/add", camera)
        self.assertIn("gate", FakeProgram.cameras)

    def test_takes_over_from_a_laptop_and_gives_back(self) -> None:
        self.set_up()  # with the laptop
        before = self.center.laptop.link
        self.assertEqual(self.post("/api/station", {"on": True})[0], 200)
        self.runs()
        self.assertNotEqual(self.center.laptop.link, before)
        self.assertEqual(self.post("/api/laptop", {"address": "127.0.0.1"})[0], 400)
        self.post("/api/station", {"on": False})
        self.assertEqual(self.center.laptop.link, before)
        self.assertEqual(self.station.view()["state"], "off")

    def test_warns_about_a_laptop_that_also_uses_its_cameras(self) -> None:
        self.start()
        self.station._former = self.center.laptop.link
        home = {"cameras": [{"name": "gate", "live": "/v1/live/gate.mp4"}]}
        with mock.patch.object(phones, "home", lambda _: home):
            self.station.look_for_rival()
            self.assertTrue(self.station.view()["rival"])
            self.assertIn("The laptop also connects to its cameras", self.titles())
            camera = json.dumps({"name": "gate", "host": "192.168.1.50"})
            answer, _ = self.control("POST", "/api/cameras/add", camera)
            self.assertEqual(answer.status, 400)
        home |= {"station": True}  # it handed them over
        with mock.patch.object(phones, "home", lambda _: home):
            self.station.look_for_rival()
        self.assertFalse(self.station.view()["rival"])


class LaptopTest(CamerasTest):
    """A laptop with cameras, and the TrueNAS that it hands them to."""

    def setUp(self) -> None:
        super().setUp()
        self.service = phone_service.PhoneServer(("127.0.0.1", 0), self.center)
        self.serve(self.service)
        self.patch(nas_cameras, "PORT", self.service.server_port)
        base = self.state.parent
        for name in ("SETTINGS", "TAPO_CONFIG", "TAPO_PASSWORD", "NAS_CAMERAS"):
            self.patch(files, name, base / name.lower())
        self.patch(files, "NAS_RUNS", base / "nas_runs")
        self.patch(files, "CAMERA_IDS", base / "ids")
        self.patch(files, "CLIPS", base / "clips")
        self.patch(files, "is_guest", lambda: False)
        self.patch(files.shutil, "chown", lambda *_, **__: None)
        self.patch(camera_net, "is_inside", lambda host: host.startswith("10."))
        self.patch(camera_net, "reserve", lambda _: None)
        self.orders: list[tuple[str, ...]] = []
        self.patch(subprocess, "run", self.order)
        self.start()
        self.hand = handover.Handover()
        self.patch(handover, "handover", self.hand)
        laptop_cameras.add_camera("gate", "192.168.1.50", 'a "pass"', "lite")
        laptop_cameras.add_camera("barn", "192.168.1.51", "", "lite")
        laptop_cameras.set_quality("barn", "low", "lite")

    def order(self, command, **_):
        self.orders.append(tuple(command))
        return subprocess.CompletedProcess(command, 0)

    def connect(self) -> None:
        code = self.post("/api/phones/code", {})[1]["code"]
        self.hand.connect({"host": "127.0.0.1", "code": code})

    def test_hands_over_every_camera_and_stops_its_own(self) -> None:
        self.connect()
        self.assertFalse(files.NAS_RUNS.exists())
        self.orders.clear()
        self.hand.look()
        self.assertEqual(
            self.hand.view(), {"host": "127.0.0.1", "done": True, "problem": None}
        )
        self.assertEqual(
            FakeProgram.cameras,
            {
                "gate": {"host": "192.168.1.50", "quality": "full"},
                "barn": {"host": "192.168.1.51", "quality": "low"},
            },
        )
        # It stopped before the TrueNAS got the first one.
        self.assertEqual(self.orders[0], ("systemctl", "stop", "secure-home-clips"))
        added = [b for p, b in FakeProgram.asked if p == "/api/cameras/add"]
        self.assertEqual(added[0]["password"], 'a "pass"')
        self.assertEqual(laptop_cameras.qualities(), {"gate": "full", "barn": "low"})
        # Even if somebody chooses another mode now
        settings = files.load_settings() | {"mode": "full"}
        self.assertEqual(files.way_to_run(settings), "lite")

    def test_goes_on_itself_if_the_truenas_refuses_a_camera(self) -> None:
        self.connect()
        FakeProgram.refuse = "Too many cameras"
        self.hand.look()
        self.assertEqual(self.hand.view()["problem"], "Too many cameras")
        self.assertFalse(files.NAS_RUNS.exists())
        self.assertEqual(set(laptop_cameras.list_cameras()), {"gate", "barn"})
        self.assertIn("restart", self.orders[-1])
        FakeProgram.refuse = None
        self.hand.look()
        self.assertTrue(self.hand.view()["done"])

    def test_power_cut_while_handing_over_loses_no_camera(self) -> None:
        self.connect()
        files.NAS_RUNS.touch()
        FakeProgram.cameras["gate"] = {"host": "192.168.1.50", "quality": "full"}
        self.hand.look()
        self.assertEqual(set(FakeProgram.cameras), {"gate", "barn"})
        self.assertEqual(set(laptop_cameras.list_cameras()), {"gate", "barn"})

    def test_waits_until_the_truenas_is_ready(self) -> None:
        self.connect()
        (self.shared / "station.json").write_text('{"state": "downloading"}')
        self.hand.look()
        self.assertFalse(files.NAS_RUNS.exists())
        self.assertIn("getting its program", self.hand.view()["problem"])

    def test_changes_on_either_side_reach_the_other(self) -> None:
        self.connect()
        self.hand.look()
        laptop_cameras.remove_camera("barn", "lite")
        self.assertEqual(set(FakeProgram.cameras), {"gate"})
        laptop_cameras.add_camera("yard", "192.168.1.52", "", "lite")
        laptop_cameras.set_quality("yard", "auto", "lite")
        self.assertEqual(FakeProgram.cameras["yard"]["quality"], "auto")
        del FakeProgram.cameras["gate"]
        self.hand.look()
        self.assertEqual(laptop_cameras.qualities(), {"yard": "auto"})

    def test_stopping_never_leaves_two_programs_at_one_camera(self) -> None:
        self.connect()
        self.hand.look()
        self.hand.disconnect({})
        self.assertEqual(laptop_cameras.list_cameras(), {})
        self.assertEqual(self.hand.view(), {"host": None})

    def test_gets_its_cameras_back_when_the_truenas_stopped(self) -> None:
        self.connect()
        self.hand.look()
        self.station.turn_off()
        self.hand.look()
        self.assertEqual(self.hand.view()["problem"], handover.STOPPED)
        self.hand.disconnect({})
        self.assertEqual(set(laptop_cameras.list_cameras()), {"gate", "barn"})

    def test_cameras_on_the_laptops_own_wifi_stay(self) -> None:
        laptop_cameras.add_camera("shed", "10.42.0.9", "", "lite")
        with self.assertRaisesRegex(ValueError, "shed"):
            self.connect()

    def test_an_ordinary_phone_may_not_use_the_cameras(self) -> None:
        self.connect()
        for phone in self.center.phones._phones:
            phone["laptop"] = False
        with self.assertRaisesRegex(nas_cameras.NasError, "Only the laptop"):
            nas_cameras.ask(nas_cameras.connection(), "/v1/station/cameras")
        with self.assertRaisesRegex(nas_cameras.NasError, "Only the laptop"):
            nas_cameras.ask(nas_cameras.connection(), "/v1/station/alert", {})

    def test_another_certificate_gets_nothing(self) -> None:
        self.connect()
        link = nas_cameras.connection() | {"fingerprint": "00" * 32}
        with self.assertRaisesRegex(nas_cameras.NasError, "Another computer"):
            nas_cameras.ask(link, "/v1/station")

    def test_gets_clips_battery_and_live_video(self) -> None:
        self.connect()
        self.hand.look()
        stores = {"gate": clips_only.KeepingStore(files.CLIPS / "gate")}
        nas_cameras.fetch_clips(stores, 10**9, 14)
        clip = stores["gate"].played / f"{RECORDED}-{RECORDED + 30}+0.mp4"
        self.assertEqual(clip.read_bytes(), CLIP)
        changed = clip.stat().st_ino
        nas_cameras.fetch_clips(stores, 10**9, 14)
        self.assertEqual(clip.stat().st_ino, changed)  # only once
        relay = ThreadingHTTPServer(("127.0.0.1", 0), nas_cameras.Relay)
        self.serve(relay)

        def get(path):
            link = http.client.HTTPConnection("127.0.0.1", relay.server_port, timeout=9)
            self.addCleanup(link.close)
            link.request("GET", path)
            answer = link.getresponse()
            return answer.status, answer.read()

        self.assertEqual(get("/status"), (200, b'{"gate": {"battery": 55}}'))
        self.assertEqual(get("/live/gate.ts"), (200, CLIP))
        status, page = get("/live/barn.ts")
        self.assertEqual(status, 503)
        self.assertIn(b"503 - The battery is low", page)
        self.assertEqual(get("/anything")[0], 404)

    def test_passes_on_what_only_the_laptop_noticed(self) -> None:
        self.connect()
        self.hand.look()
        forwarder = nas_cameras.Forwarder()
        forwarder.add({"title": "Movement", "text": "", "camera": "gate"})
        forwarder.add({"title": "Unknown phone", "text": "", "urgent": True})
        self.until(lambda: "Unknown phone" in self.titles())
        self.assertNotIn("Movement", self.titles())


def load_tests(loader, *_):
    """The tests of the parent classes run in their own files."""
    suite = unittest.TestSuite()
    for case in (CamerasTest, LaptopTest):
        suite.addTests(case(name) for name in vars(case) if name.startswith("test_"))
    return suite
