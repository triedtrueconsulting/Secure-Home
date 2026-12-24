import unittest
from unittest import mock

from secure_home import camera_watch
from secure_home.camera_watch import QUIET_SECONDS, CameraWatch
from secure_home.wifi_protect import Events

BARN = "66:77:88:99:aa:bb"

STATIONS = f"""\
Station {BARN.upper()} (on wlan0)
	inactive time:	4012 ms
	rx bytes:	12345
	signal:  	-61 [-63, -65] dBm
	signal avg:	-60 [-62, -64] dBm
Station 02:00:00:00:00:01 (on wlan0)
	inactive time:	10 ms
"""


class ReadingTest(unittest.TestCase):
    def test_reads_iw_and_ip(self):
        self.assertEqual(
            camera_watch.joined(STATIONS), {BARN: -61, "02:00:00:00:00:01": None}
        )
        self.assertEqual(camera_watch.joined(""), {})
        listing = (
            f"10.42.0.50 dev wlan0 lladdr {BARN} REACHABLE\n"
            "10.42.0.51 dev wlan0 FAILED\n"
        )
        self.assertEqual(camera_watch.neighbors(listing), {"10.42.0.50": BARN})


class CameraWatchTest(unittest.TestCase):
    def setUp(self):
        self.reports = []
        self.events = Events(lambda event, new: self.reports.append((dict(event), new)))
        self.now = 1_000_000.0
        self.watch = CameraWatch(self.events, self.now)
        self.levels = {}
        patch = mock.patch.object(camera_watch, "batteries", lambda: self.levels)
        patch.start()
        self.addCleanup(patch.stop)

    def minutes(self, count, signal=None, **others):
        """Check every minute. The camera is joined only if it has a signal."""
        joined = {} if signal is None else {BARN: signal}
        for _ in range(count):
            self.now += 60
            self.watch.check({"barn": BARN}, joined, self.now, **others)

    def test_a_joined_camera_that_sleeps_all_day_is_fine(self):
        self.minutes(24 * 60, -60)
        self.assertEqual(self.reports, [])
        self.assertEqual(self.watch.shown()[0]["state"], "ok")

    def test_silence_alone_is_logged_but_never_alerts(self):
        self.minutes(10, -60)
        self.minutes(29)
        self.assertEqual(self.reports, [])
        self.minutes(5)
        (event, new), *more = self.reports
        self.assertEqual((new, event["alert"], more), (True, False, []))
        self.assertEqual(self.watch.shown()[0]["state"], "quiet")
        self.minutes(1, -60)
        self.assertIsNotNone(self.reports[-1][0]["end"])

    def test_likeliest_reason(self):
        for signal, battery, words in (
            (-60, 8, "battery was at 8%"),
            (-85, 70, "signal was already weak"),
            (-60, 70, "gave no warning"),
        ):
            with self.subTest(words=words):
                self.setUp()
                self.levels = {"barn": battery}
                self.minutes(5, signal)
                self.minutes(40)
                self.assertIn(words, self.reports[0][0]["detail"])

    def test_quiet_during_an_attack_alerts_sooner(self):
        self.minutes(10, -60)
        self.events.start("attack", self.now, "attack", True, title="", detail="")
        self.minutes(12)
        event, _ = self.reports[-1]
        self.assertEqual((event["kind"], event["alert"]), ("camera", True))

    def test_an_unknown_device_counts_only_around_that_moment(self):
        self.minutes(10, -60)
        self.minutes(12, unknown_nearby=self.now)
        self.assertTrue(self.reports[-1][0]["alert"])
        self.setUp()
        self.minutes(10, -60)
        self.minutes(15)
        self.minutes(30, unknown_nearby=self.now)
        self.assertFalse(self.reports[-1][0]["alert"])

    def test_a_camera_that_is_often_silent_gets_more_time(self):
        for _ in range(3):  # heard only by the listening adapter
            self.watch.check({"barn": BARN}, None, self.now)
            self.watch.heard(BARN, -60, self.now)
            self.minutes(25)
        self.watch.heard(BARN, -60, self.now)
        self.minutes(45)
        self.assertEqual(self.reports, [])
        self.minutes(10)
        self.assertEqual(len(self.reports), 1)

    def test_a_network_that_is_off_says_nothing_about_cameras(self):
        self.minutes(10, -60)
        self.minutes(QUIET_SECONDS // 60 * 3, network_down=True)
        self.assertEqual(self.reports, [])
        self.assertEqual(self.watch.shown()[0]["state"], "network down")
        self.minutes(5)  # it is back on, and the camera has not joined yet
        self.assertEqual(self.reports, [])
        self.watch.check({}, None, self.now)
        self.assertEqual(self.watch.shown(), [])


if __name__ == "__main__":
    unittest.main()
