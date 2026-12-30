import json
import tempfile
import unittest
from pathlib import Path

from secure_home import files
from secure_home.wifi_frames import Announcement, Disconnect
from secure_home.wifi_protect import (
    ANNOUNCE_SECONDS,
    AWAY_SECONDS,
    ATTACK_MESSAGES,
    BASELINE_TURNS,
    MOVE_SECONDS,
    LEARN_SECONDS,
    MAX_NETWORKS,
    SETTLED_SECONDS,
    EventLog,
    Events,
    Protect,
)

ROUTER = "02:00:00:00:00:77"
FARM = "00:11:22:33:44:55"
CAMERA = "66:77:88:99:aa:bb"
STRANGER = "a2:b4:c6:d8:e0:f2"
EVERYONE = "ff:ff:ff:ff:ff:ff"


class ProtectTest(unittest.TestCase):
    def setUp(self):
        self.reports = []
        self.events = Events(lambda event, new: self.reports.append((dict(event), new)))
        self.now = 1_000_000.0
        self.protect = Protect(self.events, -75, self.now)
        self.protect.set_own({FARM}, {"Farm"}, 6, True)
        self.protect.cameras = {CAMERA: "barn"}

    def new(self):
        return [event["kind"] for event, new in self.reports if new]

    def pass_time(self, seconds):
        self.now += seconds
        self.protect.tidy(self.now)

    def announce(self, network, name, times=3, signal=-60, channel=6, clock=None):
        for _ in range(times):
            self.now += ANNOUNCE_SECONDS
            started = 0 if clock is None else clock
            frame = Announcement(
                network, signal, name, channel, int(self.now * 1e6) + started, True
            )
            self.protect.announcement(frame, self.now)

    def disconnect(self, times, every, repeated=False, protected=False, network=FARM):
        for _ in range(times):
            self.now += every
            frame = Disconnect((CAMERA, network, network), repeated, protected)
            self.protect.disconnect(frame, self.now)

    def turns(self, count, share):
        """Take turns on the camera network's channel, hearing this share of it."""
        asked = []
        for _ in range(count):
            for _ in range(round(share * 3 / ANNOUNCE_SECONDS)):
                self.announce(FARM, "Farm", times=1)
            self.now += 5 - (self.now % 5 or 5) + 5
            asked.append(self.protect.turn_ended(6, 3, self.now))
        return asked


class AttackTest(ProtectTest):
    def test_a_burst_of_disconnects_is_one_attack(self):
        self.disconnect(200, 0.05)
        self.assertEqual(self.new(), ["attack"])
        self.assertIn("barn", self.reports[-1][0]["detail"])
        ended = self.now
        self.pass_time(121)
        self.assertEqual(self.reports[-1][0]["end"], ended)
        # Starting again soon after is the same attack and does not alert twice.
        self.disconnect(200, 0.05)
        self.assertEqual(self.new(), ["attack"])
        self.assertIsNone(self.reports[-1][0]["end"])
        self.pass_time(2000)
        self.disconnect(200, 0.05)
        self.assertEqual(self.new(), ["attack", "attack"])

    def test_normal_disconnects_are_not_an_attack(self):
        self.disconnect(100, 5)  # a camera with an old password keeps trying
        self.disconnect(50, 0.01, repeated=True)
        self.disconnect(50, 0.01, protected=True)
        self.disconnect(50, 0.01, network=STRANGER)  # aimed at somebody else
        self.assertEqual(self.new(), [])

    def test_a_flood_of_networks_is_an_attack_and_not_many_hotspots(self):
        self.pass_time(LEARN_SECONDS)
        for number in range(2000):
            self.announce(f"flood-{number}", f"net{number}", times=1)
        self.assertEqual(self.new(), ["attack"])
        self.assertLessEqual(len(self.protect._networks), MAX_NETWORKS)


class CopyTest(ProtectTest):
    def test_another_transmitter_with_our_name(self):
        self.announce(FARM, "Farm", 50)
        self.assertEqual(self.new(), [])
        self.announce(STRANGER, "Farm", 50, signal=-50)
        self.assertEqual(self.new(), ["fake_network"])
        self.assertEqual(self.reports[-1][0]["distance"], "near")
        self.assertEqual(self.protect.unconfirmed()[0]["address"], STRANGER)
        self.assertNotIn(STRANGER, json.dumps(self.reports))

    def test_our_repeater_is_fine_once_marked(self):
        self.protect.set_own({FARM, STRANGER}, {"Farm"}, None, True)
        self.announce(STRANGER, "Farm", 50, clock=77_000_000)
        self.assertEqual(self.new(), [])

    def test_nothing_to_compare_with_yet(self):
        # This computer uses another network, or lists its own cards.
        self.protect.set_own({FARM}, {"Farm"}, None, False)
        self.announce(STRANGER, "Farm", 50)
        self.assertEqual(self.new(), [])
        self.assertEqual(len(self.protect.unconfirmed()), 1)

    def test_a_copied_address_is_given_away_by_its_clock(self):
        self.protect.set_own({FARM}, {"Farm"}, None, True)
        for _ in range(4):
            self.announce(FARM, "Farm", 3)
            self.announce(FARM, "Farm", 3, clock=-90_000_000)
        self.assertEqual(self.new(), ["fake_network"])

    def test_a_restarted_router_is_not_a_copy(self):
        self.protect.set_own({FARM}, {"Farm"}, None, True)
        for start in range(6):  # power that comes and goes
            self.announce(FARM, "Farm", 30, clock=start * 9_000_000)
        self.assertEqual(self.new(), [])

    def test_a_copied_address_on_another_channel(self):
        self.announce(FARM, "Farm", 5, channel=11)
        self.assertEqual(self.new(), [])  # this computer may have moved it just now
        self.now += MOVE_SECONDS
        self.announce(FARM, "Farm", 1, channel=11)
        self.assertEqual(self.new(), ["fake_network"])

    def test_the_camera_network_moved(self):
        self.announce(FARM, "Farm", 30, channel=11)
        self.protect.set_own({FARM}, {"Farm"}, 11, True)
        self.now += MOVE_SECONDS
        self.announce(FARM, "Farm", 30, channel=11)
        self.assertEqual(self.new(), [])

    def test_the_router_may_be_on_any_channel(self):
        self.protect.set_own({FARM, ROUTER}, {"Farm"}, 6, True, {ROUTER})
        self.announce(ROUTER, "Home", 200, channel=11)
        self.assertEqual(self.new(), [])
        self.disconnect(ATTACK_MESSAGES, 0.2, network=ROUTER)
        self.assertEqual(self.new(), ["attack"])


class BlockedTest(ProtectTest):
    def test_silence_restarts_the_adapter_and_then_alerts(self):
        self.turns(BASELINE_TURNS, 0.9)
        self.assertEqual(self.protect.state, "watching")
        asked = self.turns(12, 0)
        self.assertEqual(asked.count(True), 1)
        self.assertEqual(self.new(), [])
        self.turns(6, 0)
        self.assertEqual(self.new(), ["blocked"])
        self.assertIn("No Wi-Fi is heard at all", self.reports[-1][0]["detail"])
        self.turns(1, 0.9)
        self.assertIsNotNone(self.reports[-1][0]["end"])

    def test_an_adapter_that_only_hung_does_not_alert(self):
        self.turns(BASELINE_TURNS, 0.9)
        self.turns(8, 0)
        self.turns(5, 0.9)
        self.turns(8, 0)
        self.assertEqual(self.new(), [])

    def test_a_busy_channel_or_a_faint_network_does_not_alert(self):
        self.turns(BASELINE_TURNS, 0.9)
        self.turns(100, 0.4)
        self.protect.set_own({FARM}, {"Farm"}, 1, True)
        self.protect.set_own({FARM}, {"Farm"}, 6, True)
        self.turns(BASELINE_TURNS, 0.1)
        self.assertEqual(self.protect.state, "weak")
        self.turns(100, 0)
        self.assertEqual(self.new(), [])

    def test_switching_our_own_network_off_does_not_alert(self):
        self.turns(BASELINE_TURNS, 0.9)
        self.protect.set_own(set(), {"Farm"}, None, False)
        self.turns(100, 0)
        self.assertEqual(self.new(), [])


class HotspotTest(ProtectTest):
    def test_a_new_hotspot_is_logged_without_name_or_address(self):
        self.pass_time(LEARN_SECONDS)
        self.announce(STRANGER, "Kim's truck", 600, signal=-65)
        self.assertEqual(self.new(), ["hotspot"])
        event = self.reports[-1][0]
        self.assertEqual((event["alert"], event["distance"]), (False, "medium"))
        for secret in (STRANGER, "Kim"):
            self.assertNotIn(secret, repr(self.reports))
        self.pass_time(301)
        self.assertIsNotNone(self.reports[-1][0]["end"])
        self.assertEqual(self.protect._networks, {})

    def test_neighbors_far_signals_and_passing_cars_are_not_logged(self):
        self.announce("neighbor", "Neighbor", 10)
        self.pass_time(LEARN_SECONDS + 3600)
        self.announce("neighbor", "Neighbor", 600)
        self.announce("far", "Far", 600, signal=-85)
        self.announce("passing", "Car", 100)
        self.assertEqual(self.new(), [])

    def test_a_new_router_becomes_part_of_the_area(self):
        self.pass_time(LEARN_SECONDS)
        for _ in range(SETTLED_SECONDS // 60 + 10):
            self.announce("new", "New", 1)
            self.pass_time(60)
        self.assertEqual(self.new(), ["hotspot"])
        self.assertEqual(self.events.open, {})


class ArrivalTest(ProtectTest):
    def test_an_arrival_is_logged_once(self):
        self.protect.person("Alex", self.now)  # already here at the start
        self.pass_time(LEARN_SECONDS)
        self.protect.person("Alex", self.now)
        for _ in range(10):
            self.protect.person("Sam", self.now)
            self.pass_time(1800)
        self.assertEqual(self.new(), ["arrival"])
        self.assertEqual(self.reports[0][0]["name"], "Sam")
        self.pass_time(AWAY_SECONDS)
        self.protect.person("Sam", self.now)
        self.assertEqual(self.new(), ["arrival", "arrival"])


class EventLogTest(unittest.TestCase):
    def test_updates_closes_and_expires(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "events.json"
            log = EventLog(path, keep_days=14)
            log.save({"id": 1, "start": 100.0, "end": None})
            log.save({"id": 2, "start": 200.0, "end": 210.0})
            log.save({"id": 1, "start": 100.0, "end": None, "title": "x"})
            self.assertEqual([e["id"] for e in files.read_json(path, [])], [1, 2])
            log.close_left_open()
            stopped = files.read_json(path, [])[0]["end"]
            self.assertGreater(stopped, 200.0)
            log.delete_old(210.0 + 14 * 86400 + 1)
            self.assertEqual([e["id"] for e in files.read_json(path, [])], [1])


if __name__ == "__main__":
    unittest.main()
