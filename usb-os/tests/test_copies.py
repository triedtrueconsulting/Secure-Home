"""The laptop's copying against the real receiver, over a real encrypted connection."""

import importlib.util
import os
import socket
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

from secure_home import clip_copies, copies, files

RECEIVER = Path(__file__).parents[2] / "truenas" / "copies" / "receiver.py"
_spec = importlib.util.spec_from_file_location("receiver", RECEIVER)
receiver = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(receiver)

START = 1_700_000_000


class CopiesTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.nas = self.base / "nas"
        self.state = self.base / "state"
        self.state.mkdir()
        self.sent = []
        self.silent = self.night = False
        self.log = StringIO()
        quiet = redirect_stdout(self.log)
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)
        for target, name, value in (
            (files, "CLIPS", self.base / "clips"),
            (copies, "CONNECTION", self.base / "copies.json"),
            (copies, "COPIED", self.base / "copied.json"),
            (copies, "REPORTS", self.base / "reports"),
            (copies, "NOW", self.base / "status.json"),
            (copies, "_service", mock.Mock()),
            (copies.shutil, "chown", mock.Mock()),
            (copies.silent, "get", lambda: self.silent),
            (copies.alerts, "night", lambda _: self.night),
            (copies.alerts, "send", lambda *text, **how: self.sent.append(text)),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.server = None
        self.port = 0
        self.start_nas()
        self.now = 0.0

    def start_nas(self, max_bytes=10**9):
        shelf = receiver.Shelf(self.nas, 90, max_bytes)
        address = ("127.0.0.1", self.port)
        for _ in range(50):
            try:
                self.server = receiver.Receiver(address, shelf, self.state)
                break
            except OSError:  # some systems free a port only a moment later
                time.sleep(0.1)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        # Without this, its thread goes on and holds on to the next test's sockets.
        self.addCleanup(self.server.shutdown)

    def stop_nas(self):
        self.server.shutdown()
        self.server.server_close()

    def connect(self, code=None):
        code = code or self.server.door.code
        copies.connect({"host": f"127.0.0.1:{self.port}", "code": code})
        self.restart_laptop()

    def restart_laptop(self):
        connection = files.read_json(copies.CONNECTION, None)
        self.copier = clip_copies.Copier(
            connection, copies.BridgeClips(), copies.COPIED, copies.report, copies.tell
        )

    def record(self, start=START, content=b"video", folder="played", camera="gate"):
        path = files.CLIPS / camera / folder / f"{start}-{start + 30}+2.mp4"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def look(self, seconds=3):
        self.now += seconds
        self.copier.step(self.now)

    def there(self):
        return sorted(p.read_bytes() for p in self.nas.glob("*/*/*.mp4"))

    def test_clips_are_copied_once(self):
        self.record(content=b"before")
        self.connect("-".join(("", self.server.door.code.lower())))
        self.look()
        self.record(START + 60, b"waiting to be played", "pending")
        self.look()
        self.assertEqual(self.there(), [b"before", b"waiting to be played"])
        os.replace(
            files.CLIPS / f"gate/pending/{START + 60}-{START + 90}+2.mp4",
            files.CLIPS / f"gate/played/{START + 60}-{START + 90}+2.mp4",
        )
        with mock.patch.object(self.copier, "_copy") as copy:
            self.look()
            self.restart_laptop()
        with mock.patch.object(self.copier, "_copy") as copy_later:
            self.look()
        copy.assert_not_called()
        copy_later.assert_not_called()
        shown = copies.view()
        self.assertEqual(shown["there"]["clips"], 2)
        self.assertEqual((shown["problem"], shown["waiting"]), (None, 0))

    def test_catches_up_after_an_outage_with_the_newest_first(self):
        self.connect()
        self.look()
        self.stop_nas()
        for number in range(3):
            self.record(START + 60 * number, b"%d" % number)
        self.look()
        self.assertEqual(copies.view()["waiting"], 3)
        self.assertIn("doesn't answer", copies.view()["problem"])
        self.start_nas()
        order = []
        add = self.server.shelf.add
        self.server.shelf.add = lambda clip, source: (
            order.append(clip.start - START),
            add(clip, source),
        )
        self.look(60)
        self.assertEqual(order, [120, 60, 0])
        self.assertEqual(self.there(), [b"0", b"1", b"2"])
        self.assertIsNone(copies.view()["problem"])

    def test_forgetting_what_was_copied_makes_no_second_copy(self):
        self.record()
        self.connect()
        self.look()
        copies.COPIED.unlink()
        self.restart_laptop()
        self.look()
        self.assertEqual(self.there(), [b"video"])

    def test_deleting_on_the_laptop_leaves_the_copy(self):
        path = self.record()
        self.connect()
        self.look()
        path.unlink()
        self.look()
        self.assertEqual(self.there(), [b"video"])
        self.assertEqual(copies.view()["missed"], 0)

    def report(self, version="a", content=b"report", start=START):
        name = f"{start}-{start + 9 * 3600}-12-{version * 12}.zip"
        copies.REPORTS.mkdir(exist_ok=True)
        (copies.REPORTS / name).write_bytes(content)
        return copies.REPORTS / name

    def reports_there(self):
        return sorted(self.nas.glob("Incident reports/*/*.zip"))

    def test_reports_are_copied_and_a_newer_one_replaces_nothing(self):
        first = self.report()
        self.connect()
        self.look()
        self.look()
        first.unlink()
        self.report("b", b"with a name")
        self.look()
        found = self.reports_there()
        self.assertEqual({p.read_bytes() for p in found}, {b"report", b"with a name"})
        self.assertTrue(all("incident-12" in p.name for p in found))
        shown = copies.view()
        self.assertEqual((shown["there"]["reports"], shown["there"]["clips"]), (2, 0))
        self.assertEqual((shown["reports"], shown["missed"]), (True, 0))
        self.assertIsNone(shown["problem"])
        # A restart of the app on the TrueNAS counts them again.
        self.stop_nas()
        self.start_nas()
        self.look(1000)
        self.assertEqual(copies.view()["there"]["reports"], 2)

    def test_a_replaced_report_does_not_count_as_lost(self):
        self.connect()
        self.look()
        self.stop_nas()
        path = self.report()
        self.look()
        self.assertEqual(copies.view()["waiting"], 1)
        path.unlink()
        self.look()
        self.assertEqual((copies.view()["waiting"], copies.view()["missed"]), (0, 0))

    def test_an_older_app_on_the_truenas_still_gets_the_clips(self):
        old = receiver.Shelf.summary

        def summary(shelf):
            return {k: v for k, v in old(shelf).items() if k != "reports"}

        with mock.patch.object(receiver.Shelf, "summary", summary):
            self.report()
            self.record()
            self.connect()
            self.look()
            self.look()
        self.assertEqual(self.there(), [b"video"])
        self.assertEqual(self.reports_there(), [])
        shown = copies.view()
        self.assertEqual((shown["reports"], shown["problem"]), (False, None))
        self.assertEqual((shown["waiting"], shown["refused"]), (0, 0))

    def test_the_laptops_key_can_only_add(self):
        self.record()
        self.connect()
        self.look()
        connection = files.read_json(copies.CONNECTION, {})
        name = next(self.nas.glob("*/*/*.mp4")).relative_to(self.nas)
        for method in ("GET", "DELETE", "PUT", "POST", "PATCH", "MOVE"):
            for path in ("/", f"/{name}".replace(" ", "%20"), "/v1/clips"):
                with self.subTest(method=method, path=path):
                    with clip_copies.Line("127.0.0.1", self.port) as line:
                        with self.assertRaises(clip_copies.CopyError):
                            line.ask(method, path, token=connection["token"])
        self.assertEqual(self.there(), [b"video"])

    def test_refuses_without_the_key(self):
        self.record()
        self.connect()
        with clip_copies.Line("127.0.0.1", self.port) as line:
            with self.assertRaisesRegex(clip_copies.CopyError, "no longer knows"):
                line.ask("GET", "/v1/status", token="guess")

    def test_the_key_is_not_sent_to_another_computer(self):
        self.connect()
        self.record()
        self.stop_nas()
        for path in self.state.iterdir():
            path.unlink()
        self.start_nas()
        with mock.patch.object(self.server.door, "knows") as knows:
            self.look()
        knows.assert_not_called()
        self.assertIn("Another computer", copies.view()["problem"])

    def test_a_silent_device_cannot_keep_others_out_for_long(self):
        self.connect()
        self.record()
        address = ("127.0.0.1", self.port)
        with mock.patch.object(receiver, "GREETING_SECONDS", 0.5):
            for _ in range(receiver.MAX_FROM_ONE):
                self.addCleanup(socket.create_connection(address).close)
            time.sleep(0.1)
            self.look()
            self.assertIsNotNone(copies.view()["problem"])
            time.sleep(1)
        self.look(60)
        self.assertEqual(self.there(), [b"video"])

    def test_a_wrong_code_is_explained(self):
        with self.assertRaisesRegex(ValueError, "not right"):
            self.connect("AAAA-AAAA-AAAA")
        with self.assertRaisesRegex(ValueError, "12 letters"):
            self.connect("AAAA")
        with self.assertRaisesRegex(ValueError, "should look like"):
            copies.connect({"host": "http://nas/", "code": "A" * 12})
        self.assertEqual(copies.view(), {"host": None})

    def test_a_full_nas_is_shown_and_warned_about(self):
        self.stop_nas()
        self.start_nas(max_bytes=8)
        self.connect()
        self.record()
        self.look()
        self.record(START + 60, b"video 2")
        self.look()
        self.assertIn("no room left", copies.view()["problem"])
        self.assertEqual(self.there(), [b"video"])

    def test_warns_after_an_hour_but_not_at_night_or_in_silent_mode(self):
        self.connect()
        self.stop_nas()
        self.record()
        self.look()
        self.look(3000)
        self.assertEqual(self.sent, [])
        self.night = True
        self.look(3000)
        self.night, self.silent = False, True
        self.look()
        self.assertEqual(self.sent, [])
        self.silent = False
        self.look()
        self.look(3000)
        self.assertEqual([t for t, _ in self.sent], ["Clips are not being copied"])
        self.assertIn("Clips waiting: 1", self.sent[0][1])
        self.start_nas()
        self.look(60)
        self.assertEqual(self.sent[1][0], "Clips are copied again")

    def test_one_unreadable_clip_does_not_stop_the_others(self):
        self.connect()
        self.record(START + 60, b"")
        self.record()
        self.look()
        self.look()
        self.assertEqual(self.there(), [b"video"])
        self.assertEqual(copies.view()["refused"], 1)
        self.assertIsNone(copies.view()["problem"])

    def test_counts_clips_deleted_before_they_were_copied(self):
        self.connect()
        self.stop_nas()
        path = self.record()
        self.look()
        path.unlink()
        self.look()
        self.assertEqual(copies.view()["missed"], 1)

    def test_says_when_copying_has_stopped(self):
        self.connect()
        self.look()
        self.assertIsNone(copies.view()["problem"])
        status = files.read_json(copies.NOW, {})
        files.write_json(copies.NOW, status | {"time": time.time() - 600})
        self.assertIn("has stopped", copies.view()["problem"])


if __name__ == "__main__":
    unittest.main()
