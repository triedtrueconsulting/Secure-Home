import hashlib
import http.client
import json
import os
import secrets
import ssl
import time
import unittest

from test_command import CLIP, NAME, CenterTest, FakeControl, alerts, center, phones

import phone_service

NONE = {"running": False, "address": None, "link": None}


class PhoneServiceTest(CenterTest):
    def setUp(self) -> None:
        super().setUp()
        self.patch(phone_service, "TUNNEL", self.state / "tunnel.json")
        self.service = phone_service.PhoneServer(("127.0.0.1", 0), self.center)
        self.serve(self.service)
        self.set_up()
        self.connected()

    def call(self, method, path, body=None, token=""):
        link = http.client.HTTPSConnection(
            "127.0.0.1",
            self.service.server_port,
            timeout=10,
            context=ssl._create_unverified_context(),
        )
        self.addCleanup(link.close)
        link.connect()
        self.seen = hashlib.sha256(link.sock.getpeercert(True)).hexdigest()
        body = body and json.dumps(body)
        link.request(method, path, body, {"Authorization": f"Bearer {token}"})
        return link.getresponse()

    def new_code(self) -> str:
        return self.post("/api/phones/code", {})[1]["code"]

    def pair(self, code, seen=None):
        """What the app does. See pair() in Laptop.java."""
        self.call("GET", "/")
        nonce = secrets.token_hex(16)
        plain = code.replace("-", "").encode()
        key = hashlib.pbkdf2_hmac("sha256", plain, nonce.encode(), phones.ROUNDS)
        given = phones.proof(key, "phone", nonce, seen or self.seen)
        body = {"name": "My phone", "nonce": nonce, "proof": given}
        answer = self.call("POST", "/v1/pair", body)
        data = json.loads(answer.read())
        if answer.status == 200:
            wanted = phones.proof(key, "laptop", nonce, self.seen)
            self.assertEqual(data["proof"], wanted)
        return answer.status, data

    def paired(self) -> str:
        return self.pair(self.new_code())[1]["token"]

    def line(self, stream, key):
        while True:
            data = json.loads(stream.readline())
            if key in data:
                return data

    def test_connects_only_with_a_fresh_code_and_the_right_certificate(self) -> None:
        self.assertEqual(self.pair("AAAA-AAAA-AAAA")[0], 403)  # none was made
        code = self.new_code()
        # Somebody in between shows the phone another certificate
        self.assertEqual(self.pair(code, seen="00" * 32)[0], 403)
        self.assertEqual(self.pair(code)[0], 200)
        self.assertEqual(self.pair(code)[0], 403)  # used
        code = self.new_code()
        self.center.phones._made -= phone_service.CODE_SECONDS
        self.assertEqual(self.pair(code)[0], 403)

    def test_guessing_a_code_is_limited(self) -> None:
        code = self.new_code()
        for _ in range(phone_service.MAX_CODE_TRIES):
            self.assertEqual(self.pair("AAAA-AAAA-AAAA")[0], 403)
        status, answer = self.pair(code)
        self.assertEqual(status, 403)
        self.assertIn("Too many", answer["error"])

    def test_page_needs_the_password_for_phones(self) -> None:
        self.paired()
        self.cookie = ""
        self.assertEqual(self.ask("GET", "/api/phones").status, 401)
        for path in ("/api/phones/code", "/api/phones/remove"):
            self.assertEqual(self.post(path, {})[0], 401)

    def test_nothing_without_being_connected(self) -> None:
        for path in ("/v1/home", "/v1/alerts?after=0", f"/v1{NAME}.mp4"):
            self.assertEqual(self.call("GET", path).status, 401, path)
            self.assertEqual(self.call("GET", path, token="x").status, 401, path)
        body = {"sound": "siren"}
        self.assertEqual(self.call("POST", "/v1/sounds/play", body).status, 401)
        # A browser's sign-in is not a phone's, and the other way round.
        token = self.paired()
        cookie = f"{center.COOKIE}={token}"
        self.assertEqual(self.ask("GET", "/api/phones", Cookie=cookie).status, 401)

    def test_alerts_arrive_at_once_with_the_address_for_away(self) -> None:
        status = {"BackendState": "Running", "TailscaleIPs": ["fd7a::1", "100.64.0.7"]}
        phone_service.TUNNEL.write_text(json.dumps(status))
        token = self.paired()
        stream = self.call("GET", "/v1/alerts?after=0", token=token)
        first = self.line(stream, "silent")
        self.assertEqual(first, {"silent": False, "away": "100.64.0.7"})
        alerts.send("Movement at Gate", "02:10", urgent=True, camera="gate")
        started = time.monotonic()
        self.board.collect()
        told = self.line(stream, "alert")
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(told["alert"]["title"], "Movement at Gate")
        self.assertEqual(told["alert"]["camera"], "gate")
        self.assertLess(told["age"], 5)
        with self.center.laptop.changed:
            self.center.laptop._heard = (time.monotonic() - 999, time.time())
        self.center.laptop.check_gone()
        told = self.line(stream, "alert")["alert"]
        self.assertEqual(
            (told["title"], told["urgent"]), ("The laptop stopped answering", True)
        )

    def test_first_page_clips_and_live_video(self) -> None:
        token = self.paired()
        home = json.loads(self.call("GET", "/v1/home", token=token).read())
        camera = home["cameras"][0]
        self.assertEqual(camera["large"], f"/v1{NAME}.large.jpg")
        self.assertEqual(camera["live"], "/v1/live/gate.mp4")
        clip = home["recordings"][0]["clip"]
        self.assertEqual(clip, f"/v1{NAME}.mp4")
        for path in (clip, camera["live"], camera["large"]):
            self.assertEqual(self.call("GET", path, token=token).read(), CLIP, path)
        for path in ("/v1/center.py", "/v1/phones", "/laptop/live/gate.mp4", NAME):
            self.assertEqual(self.call("GET", path, token=token).status, 404, path)
        FakeControl.live_error = "The camera is asleep"
        answer = self.call("GET", camera["live"], token=token)
        self.assertEqual(answer.status, 503)
        self.assertEqual(json.loads(answer.read())["error"], "The camera is asleep")

    def test_shows_what_it_knows_while_the_laptop_is_gone(self) -> None:
        token = self.paired()
        alerts.send("Movement", "")
        self.board.collect()
        self.until(lambda: self.titles() == ["Movement"])
        self.call("GET", "/v1/home", token=token).read()
        self.laptop.shutdown()
        self.laptop.server_close()
        phones.remove({"id": phones.view()["phones"][0]["id"]})  # ends the open one
        self.until(lambda: not self.center.laptop.view()["connected"])
        home = json.loads(self.call("GET", "/v1/home", token=token).read())
        self.assertEqual(home["alerts"][0]["title"], "Movement")
        self.assertIsNone(home["cameras"][0]["live"])

    def test_removing_a_phone_ends_its_connection(self) -> None:
        self.patch(phone_service, "PING_SECONDS", 0)
        token = self.paired()
        stream = self.call("GET", "/v1/alerts?after=0", token=token)
        self.line(stream, "silent")
        [phone] = self.post("/api/phones/code", {})[1]["phones"]
        self.assertEqual(phone["name"], "My phone")
        self.assertEqual(self.post("/api/phones/remove", {"id": phone["id"]})[0], 200)
        while stream.readline():
            pass
        self.assertEqual(self.call("GET", "/v1/home", token=token).status, 401)

    def test_phones_stay_connected_after_a_restart(self) -> None:
        token = self.paired()
        saved = (self.state / "phones.json").read_text()
        self.assertNotIn(token, saved)
        again = phone_service.Phones(self.state, "")
        self.assertTrue(again.knows(token))

    def test_tunnel_link_is_only_ever_a_website(self) -> None:
        self.assertEqual(phone_service.tunnel(), NONE)
        for link, shown in (
            (
                "https://login.tailscale.com/a/1b2c",
                "https://login.tailscale.com/a/1b2c",
            ),
            ("javascript:alert(1)", None),
            ('https://x/"><script>', None),
        ):
            status = {"BackendState": "NeedsLogin", "AuthURL": link}
            phone_service.TUNNEL.write_text(json.dumps(status))
            self.assertEqual(phone_service.tunnel()["link"], shown)
        status = {"BackendState": "Running", "TailscaleIPs": ["192.0.2.1"]}
        phone_service.TUNNEL.write_text(json.dumps(status))
        self.assertIsNone(phone_service.tunnel()["address"])
        long_ago = time.time() - phone_service.TUNNEL_SECONDS - 1
        os.utime(phone_service.TUNNEL, (long_ago, long_ago))
        self.assertEqual(phone_service.tunnel(), NONE)

    def test_sounds_are_passed_to_the_laptop(self) -> None:
        self.patch(phones.sounds, "view", lambda: {"groups": [], "places": []})
        token = self.paired()
        home = json.loads(self.call("GET", "/v1/home", token=token).read())
        self.assertEqual(home["sounds"], {"groups": [], "places": []})
        body = {"sound": "siren", "place": "gate"}
        answer = self.call("POST", "/v1/sounds/play", body, token)
        self.assertEqual((answer.status, FakeControl.asked[-1]), (200, body))

    def test_uses_the_numbers_of_the_app(self) -> None:
        for name in ("PORT", "LETTERS", "CODE_LENGTH", "PING_SECONDS"):
            self.assertEqual(getattr(phone_service, name), getattr(phones, name), name)


# The parent's tests run on their own.
for name in dir(CenterTest):
    if name.startswith("test_"):
        setattr(PhoneServiceTest, name, None)
del CenterTest

if __name__ == "__main__":
    unittest.main()
