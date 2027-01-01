import http.client
import json
import math
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import yaml

from secure_home import alerts, cameras, control, files, hardware, lock
from secure_home.live import LiveError
from secure_home.motion_live import MotionLive

PHONE = "a2:b4:c6:d8:e0:f2"


class ControlTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        places = {
            "ETC": base,
            "DATA": base,
            "SETTINGS": base / "settings.json",
            "TAPO_CONFIG": base / "tapo.yml",
            "TAPO_PASSWORD": base / "tapo.env",
            "FRIGATE_CONFIG": base / "frigate" / "config.yml",
            "CLIPS": base / "clips",
            "DEVICES": base / "devices.json",
            "WIFI_LOG": base / "log.json",
            "WIFI_NOW": base / "wifi.json",
            "WIFI_SEEN": base / "seen.json",
            "WIFI_EVENTS": base / "events.json",
            "WAKE": base / "wake",
            "IDLE": base / "idle",
            "POWER": base / "power.json",
            "DASHBOARD": base / "dashboard",
            "PROTECTION_NOW": base / "protection.json",
            "PROTECTION_SEEN": base / "protection-seen.json",
        }
        for name, path in places.items():
            patch = mock.patch.object(files, name, path)
            patch.start()
            self.addCleanup(patch.stop)
        for target in ("subprocess.run", "shutil.chown"):
            patch = mock.patch(target)
            self.run = patch.start()
            self.addCleanup(patch.stop)

        server = ThreadingHTTPServer(("127.0.0.1", 0), control.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_port

    def request(self, method, path, body=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(connection.close)
        headers = {"Host": "127.0.0.1:8080", **headers}
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        return response, response.read()

    def post(self, path, body):
        kind = {"Content-Type": "application/json"}
        response, answer = self.request("POST", path, json.dumps(body), **kind)
        return response.status, json.loads(answer)

    def test_test_alert(self):
        with (
            mock.patch.object(alerts, "send") as send,
            mock.patch.object(control.silent, "get", return_value=False) as quiet,
        ):
            self.assertEqual(self.post("/api/alert-test", {})[0], 200)
            send.assert_called_once()
            self.assertTrue(files.WAKE.exists())
            quiet.return_value = True
            self.assertEqual(self.post("/api/alert-test", {})[0], 400)
            send.assert_called_once()

    def test_the_pin(self):
        change = ("/api/motion-live", {"enabled": False})
        with (
            mock.patch.object(lock, "PIN", files.ETC / "lock.json"),
            mock.patch.object(lock, "ROUNDS", 10),
            mock.patch.object(control.camera_net, "SETTINGS", files.ETC / "net.json"),
            mock.patch.object(control, "service_state", return_value="active"),
        ):
            network = {"kind": "wifi", "name": "Cams", "password": "secret-secret"}
            files.write_json(files.ETC / "net.json", network | {"internet": True})
            self.assertEqual(self.post("/api/lock/set", {"pin": "4711"})[0], 200)
            self.assertEqual(self.post("/api/lock/close", {})[0], 200)
            self.assertEqual(self.post(*change)[0], 423)
            self.assertTrue(files.load_settings()["motion_live"])
            page = self.request("GET", "/api/camera-network")[1]
            self.assertNotIn(b"secret", page)
            self.assertEqual(self.post("/api/lock/open", {"pin": "1"})[0], 400)
            self.assertEqual(self.post("/api/lock/open", {"pin": "4711"})[0], 200)
            self.assertEqual(self.post(*change)[0], 200)
            self.assertEqual(self.post("/api/lock/set", {"pin": ""})[0], 200)

    def test_the_camera_wifi_is_turned_off_only_when_agreed(self):
        off = {"enabled": False}
        path = "/api/camera-network/switch"
        with (
            mock.patch.object(control.camera_net, "SETTINGS", files.ETC / "net.json"),
            mock.patch.object(control.camera_net, "put_aside") as put_aside,
            mock.patch.object(control.cameras, "list_cameras") as cameras,
        ):
            files.write_json(files.ETC / "net.json", {"kind": "wifi"})
            cameras.return_value = {"gate": "10.42.0.60", "barn": "192.168.1.9"}
            self.assertEqual(self.post(path, off)[0], 400)
            put_aside.assert_not_called()
            self.assertEqual(self.post(path, off | {"agree": True})[0], 200)
            cameras.return_value = {"barn": "192.168.1.9"}
            self.assertEqual(self.post(path, off)[0], 200)
        self.assertEqual(put_aside.call_count, 2)

    def test_live_view_by_itself_can_be_turned_off(self):
        self.assertTrue(files.load_settings()["motion_live"])
        self.assertEqual(self.post("/api/motion-live", {"enabled": False})[0], 200)
        self.assertFalse(files.load_settings()["motion_live"])
        self.assertEqual(self.post("/api/motion-live", {"enabled": "no"})[0], 400)

    def test_page_on_the_tv(self):
        def read(path):
            response, answer = self.request("GET", path)
            self.assertEqual(response.status, 200)
            return answer

        with mock.patch.object(control, "_tv_asked", -math.inf):
            self.assertFalse(json.loads(read("/api/status"))["tv"])
            self.assertIn(b"tv.js", read("/tv"))
            for file in ("/tv.js", "/tv.css"):
                self.assertTrue(read(file))
            files.DASHBOARD.unlink()
            self.assertIn("may_alert", json.loads(read("/api/tv")))
            # An update counts as good only when the dashboard itself opens.
            self.assertFalse(files.DASHBOARD.exists())
            self.assertTrue(json.loads(read("/api/status"))["tv"])

    def test_alert_hours(self):
        def save(**body):
            return self.post("/api/alert-hours", body)[0]

        self.assertEqual(save(when="hours", **{"from": "07:00", "to": "21:30"}), 200)
        chosen = files.load_settings()["alert_hours"]
        self.assertEqual(chosen, {"when": "hours", "from": "07:00", "to": "21:30"})
        for wrong in (
            {"when": "never"},
            {},
            {"when": "hours"},
            {"when": "hours", "from": "7", "to": "21:30"},
            {"when": "hours", "from": "07:00", "to": "07:00"},
        ):
            with self.subTest(wrong):
                self.assertEqual(save(**wrong), 400)
        self.assertEqual(files.load_settings()["alert_hours"], chosen)
        self.assertEqual(save(when="always"), 200)  # keeps the times for later
        self.assertEqual(files.load_settings()["alert_hours"]["from"], "07:00")

    def test_page_waits_for_movement(self):
        offer = {"id": int(time.time() * 1000), "camera": "barn"}
        motion = MotionLive()

        def notice():
            with motion._changed:
                motion._offer = offer
                motion._changed.notify_all()

        with mock.patch.object(control, "motion", motion):
            threading.Timer(0.3, notice).start()
            started = time.monotonic()
            _, answer = self.request("GET", "/api/motion-live?after=0")
        self.assertEqual(json.loads(answer), {"motion_live": offer})
        self.assertLess(time.monotonic() - started, 2)

    def test_live_view_says_whether_somebody_asked_for_it(self):
        with (
            mock.patch.object(
                control.cameras, "list_cameras", return_value={"barn": ""}
            ),
            mock.patch.object(
                control.live, "watch", side_effect=LiveError("no")
            ) as watch,
        ):
            self.request("GET", "/live/barn.mp4?motion=1798089600123")
            self.request("GET", "/live/barn.mp4?1798089600123")
        asked = [call.args[2] for call in watch.call_args_list]
        self.assertEqual(asked, [True, False])

    def test_a_failure_gets_an_answer_instead_of_silence(self):
        for error, text in (
            (OSError(28, "No space left on device"), "storage is full"),
            (OSError(5, "Input/output error"), "did not work"),
            (TypeError("unexpected"), "did not work"),
        ):
            with mock.patch.object(files, "save_settings", side_effect=error):
                with self.assertLogs(control.logger, "ERROR"):
                    code, answer = self.post("/api/motion-live", {"enabled": True})
            self.assertEqual(code, 500)
            self.assertIn(text, answer["error"])

    def test_two_cameras_cannot_share_an_address(self):
        files.TAPO_CONFIG.write_text(
            yaml.safe_dump({"cameras": {"barn": {"host": "10.0.0.5"}}})
        )
        body = {"name": "yard", "host": "10.0.0.5", "password": "x"}
        code, answer = self.post("/api/cameras/add", body)
        self.assertEqual(code, 400)
        self.assertIn("belongs to barn", answer["error"])

    def test_an_alert_wakes_the_page_with_the_screen(self):
        files.IDLE.write_text("900000")
        self.assertEqual(control.idle_seconds(), 900)
        files.WAKE.write_text("now")
        self.assertLess(control.idle_seconds(), 5)

    def test_refuses_other_pages(self):
        response, _ = self.request("GET", "/api/status", Host="evil.example")
        self.assertEqual(response.status, 403)
        response, _ = self.request(
            "POST",
            "/api/power",
            '{"action": "poweroff"}',
            **{"Content-Type": "text/plain"},
        )
        self.assertEqual(response.status, 415)

    def test_enrolling_needs_consent_and_the_farm_wifi(self):
        devices = [
            {"id": 1, "own_wifi": False, "address": "x"},
            {"id": 2, "own_wifi": True, "address": PHONE},
        ]
        files.write_json(files.WIFI_NOW, {"state": "listening", "devices": devices})
        enroll = "/api/nearby/enroll"
        self.assertEqual(self.post(enroll, {"id": 2, "name": "Sam"})[0], 400)
        self.assertEqual(
            self.post(enroll, {"id": 1, "name": "Sam", "agreed": True})[0], 400
        )
        self.assertEqual(
            self.post(enroll, {"id": 2, "name": "Sam", "agreed": True})[0], 200
        )
        self.assertEqual(files.read_json(files.DEVICES, {}), {PHONE: "Sam"})
        _, page = self.request("GET", "/api/nearby")
        self.assertNotIn(PHONE.encode(), page)
        self.post("/api/nearby/forget", {"name": "Sam"})
        self.assertEqual(files.read_json(files.DEVICES, {}), {})

    def test_losing_power_is_shown_until_marked_as_seen(self):
        lost = {"since": time.time(), "told": True, "low": False}
        with mock.patch.dict(control.mains_watch._state, lost):
            self.assertIn("power", control.status()["alerts"])
            self.assertEqual(self.post("/api/power/seen", {})[0], 200)
            self.assertNotIn("power", control.status()["alerts"])
        control.mains_watch._state = {}

    def test_night_alert_stays_until_dismissed(self):
        day = {"start": 10, "end": 20, "night": False}
        night = {"start": 30, "end": 40, "night": True}
        files.write_json(files.WIFI_LOG, [day])
        self.assertIsNone(control.wifi_alert({}))
        files.write_json(files.WIFI_LOG, [day, night, day | {"start": 50, "end": 60}])
        self.assertEqual(control.wifi_alert({}), night)
        control.dismiss_alert({})
        self.assertIsNone(control.wifi_alert({}))

    def test_an_attack_is_shown_before_a_newer_lost_camera(self):
        def event(start, kind, outcome="alert"):
            return {"id": start, "kind": kind, "start": start, "outcome": outcome}

        events = [event(10, "attack"), event(20, "camera"), event(30, "hotspot", "log")]
        files.write_json(files.WIFI_EVENTS, events)
        self.assertEqual(control.protection_alert()["id"], 10)
        self.post("/api/protection/seen", {})
        self.assertIsNone(control.protection_alert())

    def test_only_a_heard_transmitter_can_be_marked_as_ours(self):
        router = "00:11:22:33:44:55"
        self.post("/api/protection/network", {"network": "Farm"})
        mark = "/api/protection/trust"
        self.assertEqual(self.post(mark, {"address": router})[0], 400)
        files.write_json(files.PROTECTION_NOW, {"unconfirmed": [{"address": router}]})
        self.assertEqual(self.post(mark, {"address": router})[0], 200)
        self.assertEqual(files.load_settings()["wifi"]["access_points"], [router])
        # Another network needs its own transmitters marked.
        self.post("/api/protection/network", {"network": "Barn"})
        self.assertEqual(files.load_settings()["wifi"]["access_points"], [])

    def test_removing_a_person_removes_their_arrivals(self):
        events = [{"id": 1, "name": "Sam"}, {"id": 2, "name": "Alex"}]
        files.write_json(files.WIFI_EVENTS, events)
        self.post("/api/nearby/forget", {"name": "Sam"})
        self.assertEqual(files.read_json(files.WIFI_EVENTS, []), events[1:])

    def test_three_cameras_at_most(self):
        files.save_settings(files.load_settings() | {"mode": "lite"})
        for number in range(1, 5):
            camera = {
                "name": f"cam{number}",
                "host": f"192.168.1.{number}",
                "password": "secret",
            }
            status, _ = self.post("/api/cameras/add", camera)
            self.assertEqual(status, 200 if number <= 3 else 400)
        self.assertEqual(yaml.safe_load(files.TAPO_CONFIG.read_text())["max_gb"], 12)

    @mock.patch.object(cameras, "core_count", lambda: 4)
    def test_adding_a_camera_in_full_mode(self):
        files.write_json(files.SETTINGS, {"mode": "full"})
        camera = {"name": "barn", "host": "192.168.1.50", "password": 'a"b$c\\d'}
        self.assertEqual(self.post("/api/cameras/add", camera), (200, {}))
        self.assertEqual(
            files.TAPO_PASSWORD.read_text(), 'TAPO_PASSWORD="a\\"b\\$c\\\\d"\n'
        )
        self.assertEqual(files.TAPO_PASSWORD.stat().st_mode & 0o777, 0o600)
        text = files.FRIGATE_CONFIG.read_text()
        self.assertIn("# Plate and face reading", text)
        config = yaml.safe_load(text)
        self.assertIn("barn", config["go2rtc"]["streams"])
        self.assertEqual(config["cameras"]["barn"]["detect"]["width"], 1280)
        self.assertEqual(self.post("/api/cameras/add", camera)[0], 400)

        second = {"name": "gate", "host": "192.168.1.51"}
        self.assertEqual(self.post("/api/cameras/add", second)[0], 200)
        self.assertEqual(self.post("/api/cameras/remove", {"name": "barn"})[0], 200)
        self.assertEqual(cameras.list_cameras(), {"gate": "192.168.1.51"})
        config = yaml.safe_load(files.FRIGATE_CONFIG.read_text())
        self.assertEqual(list(config["cameras"]), ["gate"])
        self.assertEqual(list(config["go2rtc"]["streams"]), ["gate"])

    def test_few_cores_search_a_smaller_picture(self):
        files.write_json(files.SETTINGS, {"mode": "full"})
        info = files.SETTINGS.with_name("cpuinfo")
        # Two cores with two threads each
        info.write_text(
            "".join(f"physical id\t: 0\ncore id\t\t: {n}\n\n" for n in (0, 1, 0, 1))
        )
        camera = {"name": "barn", "host": "192.168.1.50", "password": "p"}
        with mock.patch.object(cameras, "CPU_INFO", info):
            self.assertEqual(cameras.core_count(), 2)
            self.assertEqual(self.post("/api/cameras/add", camera)[0], 200)
        config = yaml.safe_load(files.FRIGATE_CONFIG.read_text())
        detect = config["cameras"]["barn"]["detect"]
        self.assertEqual((detect["width"], detect["height"]), (640, 360))
        # The video itself, and so the recording, stays larger.
        bridge = yaml.safe_load(files.TAPO_CONFIG.read_text())
        self.assertEqual((bridge["width"], bridge["height"]), (1280, 720))

    def test_choosing_a_lower_quality(self):
        files.write_json(files.SETTINGS, {"mode": "lite"})
        for name, host in (("barn", "192.168.1.50"), ("gate", "192.168.1.51")):
            camera = {"name": name, "host": host, "password": "p"}
            self.assertEqual(self.post("/api/cameras/add", camera)[0], 200)
        path = "/api/cameras/quality"
        self.assertEqual(self.post(path, {"name": "barn", "quality": "auto"})[0], 200)
        # Adding or removing another camera keeps the choice.
        self.post("/api/cameras/remove", {"name": "gate"})
        saved = yaml.safe_load(files.TAPO_CONFIG.read_text())
        barn = {"host": "192.168.1.50", "quality": "auto"}
        self.assertEqual(saved["cameras"], {"barn": barn})
        self.assertEqual(saved["max_gb"], 12)
        _, answer = self.request("GET", path)
        self.assertEqual(
            json.loads(answer),
            {
                "cameras": {
                    "barn": {
                        "quality": "auto",
                        "recording": None,
                        "battery": None,
                        "failures": 0,
                        "online": None,
                    }
                },
                "light_video": None,
            },
        )
        for wrong in ({"name": "x", "quality": "low"}, {"name": "barn"}):
            self.assertEqual(self.post(path, wrong)[0], 400)
        light = "/api/cameras/light-video"
        self.assertEqual(self.post(light, {"enabled": True})[0], 400)

    def test_camera_mistakes_are_explained(self):
        for change in ({"name": "../x"}, {"host": "barn"}, {"password": ""}):
            camera = {"name": "barn", "host": "192.168.1.50", "password": "p"} | change
            status, answer = self.post("/api/cameras/add", camera)
            self.assertEqual(status, 400)
            self.assertTrue(answer["error"])
        self.assertFalse(files.TAPO_CONFIG.exists())

    def test_clips_can_be_listed_and_skipped_through(self):
        folder = files.CLIPS / "barn" / "played"
        folder.mkdir(parents=True)
        (folder / "100-130+95.mp4").write_bytes(b"0123456789")
        _, listing = self.request("GET", "/api/clips")
        self.assertEqual(
            json.loads(listing),
            [{"camera": "barn", "start": 100, "end": 130, "file": "100-130+95"}],
        )
        response, body = self.request(
            "GET", "/clips/barn/100-130+95.mp4", Range="bytes=2-4"
        )
        self.assertEqual((response.status, body), (206, b"234"))
        self.assertEqual(response.getheader("Content-Range"), "bytes 2-4/10")
        response, body = self.request(
            "GET", "/clips/barn/100-130+95.mp4", Range="bytes=8-"
        )
        self.assertEqual(body, b"89")
        response, _ = self.request(
            "GET", "/clips/barn/100-130+95.mp4", Range="bytes=10-"
        )
        self.assertEqual(response.status, 416)
        response, _ = self.request("GET", "/clips/../../etc/passwd")
        self.assertEqual(response.status, 404)


class HardwareTest(unittest.TestCase):
    def suggest(self, flags, megabytes):
        return hardware.suggest_mode(
            f"model name : Test\nflags\t\t: {flags}\n",
            f"MemTotal: {megabytes * 1024} kB",
        )

    def test_suggestions(self):
        self.assertEqual(self.suggest("sse4_2 avx avx2", 3800)[0], "full")
        self.assertEqual(self.suggest("sse4_2 avx avx2", 1900)[0], "lite")
        mode, reason = self.suggest("sse4_2", 3800)
        self.assertEqual(mode, "lite")
        self.assertIn("AVX or AVX2", reason)


if __name__ == "__main__":
    unittest.main()
