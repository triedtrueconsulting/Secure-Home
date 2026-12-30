import hashlib
import http.client
import json
import secrets
import socket
import ssl
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from secure_home import alerts, files, phones

WATCH = {
    "cameras": [
        {
            "name": "driveway",
            "time": 1700000000,
            "picture": "/clips/driveway/1700000000-1700000030.jpg",
            "large": "/clips/driveway/1700000000-1700000030.large.jpg",
            "can_go_live": True,
        },
        {
            "name": "gate",
            "time": None,
            "picture": "http://127.0.0.1:5000/api/gate/latest.jpg?t=5&height=240",
            "large": None,
            "current": True,
            "can_go_live": False,
        },
    ],
    "activity": [
        {
            "kind": "camera",
            "time": 1700000000,
            "what": "Movement",
            "place": "driveway",
            "picture": "/clips/driveway/1700000000-1700000030.jpg",
            "clip": "/clips/driveway/1700000000-1700000030.mp4",
        },
        {"kind": "wifi", "time": 1700000001, "count": 1, "place": "House"},
    ],
}


class FakeControl(BaseHTTPRequestHandler):
    asked: list[str] = []

    def do_GET(self):
        self.asked.append(self.path)
        body = json.dumps(WATCH).encode() if self.path == "/api/watch" else b"video"
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.asked.append((self.path, self.headers["Content-Type"], body))
        answer = b'{"error": "Silent mode is on"}'
        self.send_response(400)
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)

    def log_message(self, *_):
        pass


class PhonesTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        self.spool = base / "alerts"
        self.spool.mkdir()
        FakeControl.asked = []
        control = ThreadingHTTPServer(("127.0.0.1", 0), FakeControl)
        self.serve(control)
        self.silent = False
        for patch in (
            mock.patch.object(phones, "FOLDER", base),
            mock.patch.object(phones, "HERE", base / "here.json"),
            mock.patch.object(phones, "CODE", base / "code.json"),
            mock.patch.object(phones, "CONTROL", control.server_address),
            mock.patch.object(phones, "ROUNDS", 10),
            mock.patch.object(phones, "is_silent", lambda: self.silent),
            mock.patch.object(phones.overview, "camera_health", dict),
            mock.patch.object(alerts, "APP", self.spool),
            mock.patch.object(alerts, "SETTINGS", base / "none.json"),
            mock.patch("shutil.chown"),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        # The first match in FILES that leads to the control center
        places = [
            (pattern, control.server_address if place[1] == 8080 else place)
            for pattern, place in phones.FILES
        ]
        patch = mock.patch.object(phones, "FILES", places)
        patch.start()
        self.addCleanup(patch.stop)
        self.board = phones.AlertBoard(self.spool)
        self.server = phones.PhoneServer(("127.0.0.1", 0), self.board)
        self.serve(self.server)

    def serve(self, server):
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def connect(self):
        context = ssl._create_unverified_context()
        port = self.server.server_port
        link = http.client.HTTPSConnection(
            "127.0.0.1", port, timeout=5, context=context
        )
        self.addCleanup(link.close)
        return link

    def get(self, path, token=""):
        link = self.connect()
        link.request("GET", path, headers={"Authorization": f"Bearer {token}"})
        answer = link.getresponse()
        return answer.status, answer.read()

    def pair(self, code, fingerprint=None):
        """What the app does, with the certificate it sees."""
        link = self.connect()
        link.connect()
        seen = hashlib.sha256(link.sock.getpeercert(True)).hexdigest()
        self.assertEqual(seen, self.server.fingerprint)
        nonce = secrets.token_hex(16)
        key = phones._key(code, nonce)
        body = {
            "name": "Test phone",
            "nonce": nonce,
            "proof": phones.proof(key, "phone", nonce, fingerprint or seen),
        }
        link.request("POST", "/v1/pair", json.dumps(body))
        answer = link.getresponse()
        result = json.loads(answer.read())
        if answer.status == 200:
            self.assertEqual(result["proof"], phones.proof(key, "laptop", nonce, seen))
        return answer.status, result

    def paired(self):
        phones.make_code({})
        status, answer = self.pair(phones.view()["code"])
        self.assertEqual(status, 200)
        return answer["token"]

    def test_code_works_once_and_in_small_letters(self):
        phones.make_code({})
        code = phones.view()["code"]
        self.assertRegex(code, r"^[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}$")
        self.assertEqual(self.pair(code.lower().replace("-", " "))[0], 200)
        self.assertIsNone(phones.view()["code"])
        self.assertEqual(self.pair(code)[0], 403)
        self.assertEqual([p["name"] for p in phones.view()["phones"]], ["Test phone"])
        self.assertNotIn("token", phones.view()["phones"][0])

    def test_wrong_codes_use_up_the_right_one(self):
        phones.make_code({})
        for _ in range(phones.MAX_ATTEMPTS):
            self.assertEqual(self.pair("AAAA-AAAA-AAAA")[0], 403)
        status, answer = self.pair(phones.view()["code"])
        self.assertEqual(status, 403)
        self.assertIn("Too many", answer["error"])

    def test_refuses_an_old_code_and_no_code(self):
        self.assertEqual(self.pair("AAAA-AAAA-AAAA")[0], 403)
        phones.make_code({})
        code = phones.view()["code"]
        old = files.read_json(phones.CODE, {}) | {"expires": time.time() - 1}
        files.write_json(phones.CODE, old)
        self.assertEqual(self.pair(code)[0], 403)

    def test_refuses_somebody_in_between(self):
        """They show the phone their own certificate, so the proof doesn't match."""
        phones.make_code({})
        self.assertEqual(self.pair(phones.view()["code"], "00" * 32)[0], 403)

    def test_only_connected_phones_get_anything(self):
        token = self.paired()
        for path in ("/v1/home", "/v1/alerts?after=0", "/v1/live/driveway.mp4"):
            self.assertEqual(self.get(path)[0], 401)
            self.assertEqual(self.get(path, "wrong")[0], 401)
        self.assertEqual(self.get("/v1/home", token)[0], 200)
        phones.remove({"id": phones.view()["phones"][0]["id"]})
        self.assertEqual(self.get("/v1/home", token)[0], 401)

    def test_shows_which_phones_get_alerts_now(self):
        token = self.paired()
        here = lambda: phones.view()["phones"][0]["here"]
        self.assertIsNone(here())
        link = self.connect()
        ask = {"Authorization": f"Bearer {token}"}
        link.request("GET", "/v1/alerts?after=0", headers=ask)
        answer = link.getresponse()
        answer.readline()
        self.assertEqual(here(), "now")
        answer.close()
        link.close()
        for _ in range(100):  # it notices when it next says something
            alerts.send("Test alert", "")
            self.board.collect()
            if here() != "now":
                break
            time.sleep(0.1)
        self.assertAlmostEqual(here(), time.time(), delta=5)

    def test_passes_on_nothing_but_pictures_and_video(self):
        token = self.paired()
        for path in (
            "/api/status",
            "/v1/api/status",
            "/v1/api/phones",
            "/v1/clips/../../api/phones",
            "/v1/live/driveway.mp4?motion=1",
            "/v1/frigate/api/config",
            "/v1/frigate/api/events/../config/clip.mp4",
        ):
            self.assertEqual(self.get(path, token)[0], 404, path)
        self.assertEqual(FakeControl.asked, [])
        status, video = self.get("/v1/live/driveway.mp4", token)
        self.assertEqual((status, video), (200, b"video"))
        self.assertEqual(FakeControl.asked, ["/live/driveway.mp4"])

    def test_home_only_has_addresses_a_phone_can_open(self):
        token = self.paired()
        shown = json.loads(self.get("/v1/home", token)[1])
        driveway, gate = shown["cameras"]
        self.assertEqual(driveway["live"], "/v1/live/driveway.mp4")
        self.assertEqual(
            driveway["picture"], "/v1/clips/driveway/1700000000-1700000030.jpg"
        )
        self.assertIsNone(gate["live"])
        self.assertEqual(
            gate["picture"], "/v1/frigate/api/gate/latest.jpg?t=5&height=240"
        )
        self.assertEqual(len(shown["recordings"]), 1)
        self.assertNotIn("127.0.0.1", json.dumps(shown))

    def test_alert_reaches_a_waiting_phone_at_once(self):
        token = self.paired()
        link = self.connect()
        link.request(
            "GET", "/v1/alerts?after=0", headers={"Authorization": f"Bearer {token}"}
        )
        lines = link.getresponse()
        self.assertEqual(json.loads(lines.readline()), {"silent": False})
        alerts.send("Movement at Gate", "02:10", urgent=True, camera="gate")
        self.board.collect()
        started = time.monotonic()
        alert = json.loads(lines.readline())["alert"]
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(
            (alert["title"], alert["urgent"], alert["camera"]),
            ("Movement at Gate", True, "gate"),
        )
        self.assertEqual(list(self.spool.iterdir()), [])

    def test_missed_alerts_are_sent_later_and_survive_a_restart(self):
        for number in range(3):
            alerts.send(f"Alert {number}", "")
        self.board.collect()
        ids = [alert["id"] for alert in self.board.alerts]
        self.assertEqual(ids, sorted(set(ids)))
        again = phones.AlertBoard(self.spool)
        missed = again.after(ids[0], 0)
        self.assertEqual([a["title"] for a in missed], ["Alert 1", "Alert 2"])

    def test_clock_set_back_does_not_hide_alerts(self):
        alerts.send("Before", "")
        self.board.collect()
        newest = self.board.newest()
        with mock.patch("time.time", return_value=1_600_000_000.0):
            alerts.send("After", "")
        self.board.collect()
        self.assertEqual(self.board.after(newest, 0)[0]["title"], "After")

    def test_a_silent_stranger_does_not_keep_phones_out(self):
        for _ in range(phones.MAX_CONNECTIONS):
            silent = socket.create_connection(
                ("127.0.0.1", self.server.server_port),
                source_address=("127.0.0.2", 0),
            )
            self.addCleanup(silent.close)
        places = self.server.places
        for _ in range(100):
            if places._open["127.0.0.2"] == phones.MAX_PER_ADDRESS:
                break
            time.sleep(0.02)
        self.assertFalse(places.take("127.0.0.2"))
        self.assertTrue(places.take("10.42.0.60"))

    def test_strangers_leave_places_for_connected_phones(self):
        places = phones.Places()
        places.welcome("10.42.0.60")
        strangers = [f"10.42.0.{100 + n}" for n in range(phones.MAX_STRANGERS + 1)]
        taken = [places.take(address) for address in strangers]
        self.assertEqual(taken, [True] * phones.MAX_STRANGERS + [False])
        self.assertTrue(places.take("10.42.0.60"))
        places.leave(strangers[0])
        self.assertTrue(places.take(strangers[-1]))

    def test_a_program_on_this_computer_may_pass_on_many(self):
        places = phones.Places()
        taken = [places.take("127.0.0.1") for _ in range(phones.MAX_CONNECTIONS + 1)]
        self.assertEqual(taken, [True] * phones.MAX_CONNECTIONS + [False])

    def test_refuses_a_body_without_an_honest_length(self):
        for length in ("-1", "99999999", "4097", "x"):
            link = self.connect()
            link.putrequest("POST", "/v1/pair")
            link.putheader("Content-Length", length)
            link.endheaders()
            self.assertEqual(link.getresponse().status, 400, length)

    def test_sending_never_fails(self):
        with mock.patch.object(alerts, "APP", self.spool / "missing"):
            alerts.send("Title", "Text")

    def test_sounds_need_a_connected_phone(self):
        body = json.dumps({"sound": "siren", "place": "Here"})
        for token, expected in (("wrong", 401), (self.paired(), 400)):
            link = self.connect()
            headers = {"Authorization": f"Bearer {token}"}
            link.request("POST", "/v1/sounds/play", body, headers)
            answer = link.getresponse()
            self.assertEqual(answer.status, expected)
            said = json.loads(answer.read())["error"]
        self.assertEqual(said, "Silent mode is on")
        self.assertEqual(
            FakeControl.asked,
            [("/api/sounds/play", "application/json", json.loads(body))],
        )


if __name__ == "__main__":
    unittest.main()
