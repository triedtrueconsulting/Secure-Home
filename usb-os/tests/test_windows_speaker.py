import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from secure_home import windows_speaker
from secure_home.windows_speaker import WindowsSpeaker

BOING = Path("sounds/boing.ogg")
SIREN = Path("sounds/siren.ogg")


class WindowsSpeakerTest(unittest.TestCase):
    def setUp(self):
        for name, value in (("START_SECONDS", 0.5), ("WAIT_SECONDS", 2)):
            patch = mock.patch.object(windows_speaker, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.speaker = WindowsSpeaker()
        self.pool = ThreadPoolExecutor()
        self.addCleanup(self.pool.shutdown)

    def test_answers_when_the_sound_has_ended(self):
        playing = self.pool.submit(self.speaker.play, BOING)
        order = self.speaker.next(0)
        self.assertEqual(order["sound"], "boing")
        self.assertFalse(playing.done())
        self.speaker.done({"id": order["id"] - 1})  # an older one
        self.assertFalse(playing.done())
        self.speaker.done({"id": order["id"], "problem": None})
        self.assertIsNone(playing.result(2))

    def test_says_when_the_speaker_does_not_work(self):
        playing = self.pool.submit(self.speaker.play, BOING)
        order = self.speaker.next(0)
        self.speaker.done({"id": order["id"], "problem": "NotSupportedError"})
        with self.assertRaisesRegex(ValueError, "did not play"):
            playing.result(2)

    def test_does_not_play_later_when_the_app_is_not_there(self):
        with self.assertRaisesRegex(ValueError, "did not play"):
            self.speaker.play(BOING)
        self.assertIsNone(self.speaker.next(0)["sound"])

    def test_a_newer_sound_or_stop_ends_the_first(self):
        first = self.pool.submit(self.speaker.play, BOING)
        order = self.speaker.next(0)
        second = self.pool.submit(self.speaker.play, SIREN)
        self.assertIsNone(first.result(2))
        newer = self.speaker.next(order["id"])
        self.assertEqual(newer["sound"], "siren")
        threading.Timer(0.1, self.speaker.stop).start()
        self.assertIsNone(self.speaker.next(newer["id"])["sound"])
        self.assertIsNone(second.result(2))


if __name__ == "__main__":
    unittest.main()
