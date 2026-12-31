"""Watching for wake-ups, down to the packets, and how it changes the checks."""

import binascii
import json
import logging
import socket
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from Crypto.PublicKey import RSA

from tapo_bridge import discovery
from tapo_bridge.alerts import send_motion_alert
from tapo_bridge.clips import ClipStore
from tapo_bridge.collector import Collector
from tapo_bridge.discovery import Status, ask
from tapo_bridge.watcher import MAX_MISSES, Watcher

ASLEEP, AWAKE = Status(True, 80), Status(False, 80)


class TestDiscovery(unittest.TestCase):
    def ask_fake_camera(self, answer: bytes | None, lost: int = 0):
        """Ask a UDP socket that checks the question and gives a fixed answer."""
        camera = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(camera.close)
        camera.bind(("127.0.0.1", 0))
        questions = []

        def respond():
            for _ in range(lost + 1):
                question, sender = camera.recvfrom(65535)
            questions.append(question)
            if answer is not None:
                camera.sendto(answer, sender)

        thread = threading.Thread(target=respond)
        thread.start()
        with patch.object(discovery, "PORT", camera.getsockname()[1]):
            status = ask("127.0.0.1", timeout=0.5)
        thread.join()
        return status, questions[0]

    def test_question_and_answer(self):
        answer = {"result": {"battery_info": {"battery_percent": 64}, "sleep": True}}
        status, question = self.ask_fake_camera(
            b"\0" * 16 + json.dumps(answer).encode()
        )
        self.assertEqual(status, Status(True, 64))
        self.assertEqual(question[:4], bytes([2, 0, 0, 1]))
        self.assertEqual(int.from_bytes(question[4:6]), len(question) - 16)
        unsigned = question[:12] + bytes.fromhex("5A6B7C8D") + question[16:]
        self.assertEqual(int.from_bytes(question[12:16]), binascii.crc32(unsigned))
        RSA.import_key(json.loads(question[16:])["params"]["rsa_key"])

    def test_a_lost_question_is_asked_again(self):
        answer = b"\0" * 16 + b'{"sleep": false}'
        self.assertEqual(self.ask_fake_camera(answer, 1)[0], Status(False, None))

    def test_awake_stands_when_the_second_answer_is_lost(self):
        for second, expected in ((None, AWAKE), (ASLEEP, ASLEEP), (AWAKE, AWAKE)):
            with (
                self.subTest(second),
                patch.object(discovery, "ask", side_effect=[AWAKE, second]),
                patch("time.sleep"),
            ):
                self.assertEqual(discovery.ask_twice("10.0.0.2"), expected)

    def test_useless_answers(self):
        for answer in (None, b"", b"\0" * 16 + b"{}", b"\0" * 16 + b"\xff\xfe"):
            with self.subTest(answer):
                self.assertIsNone(self.ask_fake_camera(answer)[0])


class TestWatching(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.status = ASLEEP
        self.alerts = []
        self.watcher = Watcher(
            "barn", lambda: self.status, lambda: self.alerts.append("motion")
        )
        self.collector = Collector(
            "barn",
            None,
            ClipStore(Path(folder.name)),
            10,
            30,
            20,
            14,
            threading.Event(),
            self.watcher,
            10,
        )
        self.collector._last_check = 0

    def look(self, now, status, last_used=None):
        self.status = status
        self.watcher.look(now, last_used)

    def minutes_to_check(self, now):
        return self.collector.next_check(now) / 60

    def test_one_alert_per_wake_up(self):
        self.look(30, ASLEEP)
        self.look(40, AWAKE)
        self.look(50, AWAKE)
        self.look(60, ASLEEP)
        self.assertEqual(self.alerts, ["motion"])
        self.look(70, AWAKE)
        self.assertEqual(self.alerts, ["motion", "motion"])

    def test_a_camera_that_does_not_answer_in_its_sleep(self):
        self.look(3, AWAKE)
        for now in range(6, 60, 3):
            self.look(now, None)
        self.look(60, AWAKE)
        self.look(63, AWAKE)
        self.assertEqual(self.alerts, ["motion"])
        for now in range(66, 90, 3):
            self.look(now, None)
        self.look(90, AWAKE, last_used=88)
        self.assertEqual(self.alerts, ["motion"])
        for now in range(93, 120, 3):
            self.look(now, None)
        self.look(120, AWAKE, last_used=88)
        self.assertEqual(self.alerts, ["motion"] * 2)

    def test_a_lost_answer_is_not_motion(self):
        self.look(30, AWAKE)
        self.look(33, None)
        self.look(36, AWAKE)
        self.assertEqual(self.alerts, [])

    def test_a_wake_up_between_two_questions(self):
        at = 1_800_000_000
        self.look(30, Status(True, 80, at))
        self.look(33, Status(True, 80, at))
        self.assertEqual(self.alerts, [])
        self.look(36, Status(True, 80, at + 60))
        self.look(39, Status(True, 80, at + 60))
        self.assertEqual(self.alerts, ["motion"])

    def test_our_own_checks_are_not_motion(self):
        self.look(5, ASLEEP)
        self.look(10, AWAKE, last_used=8)
        self.assertEqual(self.alerts, [])

    def test_camera_that_never_sleeps_is_not_motion(self):
        self.look(30, AWAKE)
        self.assertEqual(self.alerts, [])
        self.assertEqual(self.minutes_to_check(30), 10)

    def test_checks_follow_motion(self):
        self.assertEqual(self.minutes_to_check(0), 10)
        self.look(30, ASLEEP)
        self.assertEqual(self.minutes_to_check(30), 60)
        self.look(1200, AWAKE)
        self.look(1230, ASLEEP)
        self.assertEqual(self.collector.next_check(1230), 1230 + 75)

    def test_checks_get_rarer_while_nothing_is_missed(self):
        self.look(30, ASLEEP)
        for quiet_checks, minutes in ((0, 60), (1, 120), (2, 240), (9, 240)):
            self.collector._quiet_checks = quiet_checks
            self.assertEqual(self.minutes_to_check(30), minutes)

    def test_motion_does_not_cause_checks_closer_than_the_minimum(self):
        self.look(30, ASLEEP)
        self.look(40, AWAKE)
        self.look(60, ASLEEP)
        self.assertEqual(self.minutes_to_check(60), 10)

    def test_silent_camera_goes_back_to_regular_checks(self):
        self.look(30, ASLEEP)
        self.look(400, None)
        self.assertEqual(self.minutes_to_check(400), 10)

    def test_motion_just_before_a_check_is_checked_again(self):
        self.look(30, ASLEEP)
        self.look(40, AWAKE)
        self.look(60, ASLEEP)
        self.watcher.checked(started=90, found_clips=False, settle=75)
        self.assertEqual(self.watcher.motion_ended, 60)
        self.watcher.checked(started=700, found_clips=True, settle=75)
        self.assertIsNone(self.watcher.motion_ended)

    def test_unfinished_downloads_are_retried_soon(self):
        self.look(30, ASLEEP)
        self.collector._unfinished = True
        self.assertEqual(self.minutes_to_check(30), 10)

    def test_missed_wake_ups_end_the_trust(self):
        self.look(30, ASLEEP)
        for _ in range(MAX_MISSES):
            self.assertTrue(self.watcher.works(40))
            self.watcher.checked(started=40, found_clips=True, settle=75)
        self.assertFalse(self.watcher.works(40))


class TestSilentInItsSleep(unittest.TestCase):
    """A camera that only answers while it is awake."""

    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.status, self.told = None, []
        self.watcher = Watcher(
            "barn", lambda: self.status, lambda: self.told.append(self.now)
        )
        self.used = None

    def go(self, start, end):
        for self.now in range(start, end, 2):
            told = len(self.told)
            self.watcher.look(self.now, self.used)
            if len(self.told) > told:
                self.used = self.now + 15  # what a recording takes

    def test_long_motion_is_recorded_again(self):
        self.go(0, 20)
        self.assertEqual(self.told, [])
        self.status = AWAKE
        self.go(20, 80)
        self.assertEqual(self.told[0], 20)
        self.assertGreaterEqual(len(self.told), 2)
        self.status = None
        self.go(80, 100)
        self.assertFalse(self.watcher.in_motion)
        self.assertIsNotNone(self.watcher.motion_ended)

    def test_one_that_never_sleeps_does_not_record_for_ever(self):
        self.go(0, 20)
        self.status = AWAKE
        self.go(20, 700)
        told = len(self.told)
        self.go(700, 3000)
        self.assertEqual(len(self.told), told)


class TestOnline(unittest.TestCase):
    """Whether the camera is there, found out without waking one that answers."""

    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.now = 1000.0
        self.status = ASLEEP
        self.there = True
        self.knocks = []
        self.watcher = Watcher("barn", lambda: self.status, lambda: None)
        clock = patch(
            "tapo_bridge.collector.time", SimpleNamespace(monotonic=lambda: self.now)
        )
        knock = patch("tapo_bridge.collector.knock", self.knock)
        for one in (clock, knock):
            one.start()
            self.addCleanup(one.stop)
        self.collector = Collector(
            *("barn", None, None, 10, 30, 20, 14, threading.Event(), self.watcher, 3),
            host="10.0.0.2",
        )
        self.collector._last_check = self.now

    def knock(self, host, tries):
        self.knocks.append(self.now)
        if not self.there:
            raise OSError("no route")

    def go(self, minutes):
        until = self.now + minutes * 60
        while self.now < until:
            self.now += 3
            self.collector._look(self.watcher, self.now)
            self.collector._check_online()

    def test_one_that_answers_is_never_woken(self):
        self.assertIsNone(self.collector.online)
        self.go(300)
        self.assertEqual(self.knocks, [])
        self.assertTrue(self.collector.online)

    def test_offline_and_back(self):
        self.go(1)
        self.status, self.there = None, False
        self.go(2.5)
        self.assertTrue(self.collector.online)
        self.go(6)
        self.assertFalse(self.collector.online)
        self.go(240)
        self.assertLess(len(self.knocks), 13)
        self.status = ASLEEP
        self.go(1)
        self.assertTrue(self.collector.online)
        self.assertIsNone(self.collector._last_check)  # it is looked after at once

    def test_no_sign_in_while_it_is_offline(self):
        for knocks, polls in ((0, 1), (2, 0)):
            with self.subTest(knocks):
                self.collector._knocks, self.collector._last_check = knocks, None
                self.status, self.there = None, False
                stopping = self.collector._stopping
                stopping.clear()
                store = SimpleNamespace(cursor=1)
                self.collector._store = store
                with (
                    patch.object(self.collector, "poll") as poll,
                    patch.object(self.collector, "_last_used", return_value=1),
                    patch.object(stopping, "wait", lambda _: stopping.set()),
                ):
                    self.collector.run()
                self.assertEqual(poll.call_count, polls)

    def test_one_that_is_silent_in_its_sleep_is_rarely_woken(self):
        self.status = None
        self.go(240)
        self.assertTrue(self.collector.online)
        self.assertLessEqual(len(self.knocks), 5)


class TestAlert(unittest.TestCase):
    def test_alert_reaches_frigate(self):
        received = []

        class Frigate(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                received.append((self.path, json.loads(body)))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *_):
                pass

        server = HTTPServer(("127.0.0.1", 0), Frigate)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.handle_request)
        thread.start()
        send_motion_alert(f"http://127.0.0.1:{server.server_port}", "barn")
        thread.join()
        self.assertEqual(
            received, [("/api/events/barn/motion/create", {"duration": 30})]
        )

    def test_frigate_being_off_is_not_fatal(self):
        with self.assertLogs("tapo_bridge.alerts", "WARNING"):
            send_motion_alert("http://127.0.0.1:1", "barn")


if __name__ == "__main__":
    unittest.main()
