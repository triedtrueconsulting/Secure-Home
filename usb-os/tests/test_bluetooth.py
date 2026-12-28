import hashlib
import hmac
import http.server
import json
import queue
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

from secure_home import (
    alerts,
    bluetooth,
    bluetooth_hci,
    bluetooth_phones,
    bluetooth_range,
    bluetooth_remote,
    bluetooth_store,
    bluetooth_view,
    silent,
)
from secure_home.bluetooth_hci import Report
from secure_home.bluetooth_tracker import Tracker, distance

NIGHT = time.mktime((2026, 12, 24, 23, 0, 0, 0, 0, -1))
DAY = time.mktime((2026, 12, 24, 12, 0, 0, 0, 0, -1))
TAG = "C0:00:00:00:00:01"
TV = "00:11:22:33:44:55"
HOME, GATE = "Netbook", "North gate"


def report_packet(address_type, address, rssi, data=b"\x02\x01\x06"):
    raw = bytes.fromhex(address.replace(":", ""))[::-1]
    body = bytes([0x02, 1, 0, address_type]) + raw + bytes([len(data)]) + data
    body += struct.pack("b", rssi)
    return bytes([0x04, 0x3E, len(body)]) + body


def extended_packet(address_type, address, rssi, data=b"\x02\x01\x06"):
    raw = bytes.fromhex(address.replace(":", ""))[::-1]
    body = bytes([0x0D, 1, 0x13, 0, address_type]) + raw + bytes([1, 0, 0xFF, 127])
    body += struct.pack("b", rssi) + bytes(9) + bytes([len(data)]) + data
    return bytes([0x04, 0x3E, len(body)]) + body


def fixed(address, rssi=-70):
    return Report(address, True, rssi)


def private(number, rssi=-70):
    return Report(f"40:00:00:00:00:{number:02X}", False, rssi)


class Files(unittest.TestCase):
    """Points every path at a temporary folder and records alerts."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.sent = []
        self.wakes = []
        for target, name, value in (
            (silent, "PATH", self.folder / "silent.json"),
            (alerts, "SETTINGS", self.folder / "settings.json"),
            (bluetooth_store, "SETTINGS", self.folder / "settings.json"),
            (bluetooth_store, "DATABASE", self.folder / "bluetooth.db"),
            (bluetooth_store, "STATE", self.folder / "state.json"),
            (bluetooth_phones, "KEYS", self.folder / "keys.json"),
            (alerts, "send", lambda title, text: self.sent.append((title, text))),
            (alerts, "wake", lambda: self.wakes.append(1)),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.database = bluetooth_store.connect()
        self.addCleanup(self.database.close)


class Tracking(Files):
    def start(self, wall=NIGHT, zones=(HOME,), **settings):
        self.now, self.wall = 1000.0, wall
        self.settings = bluetooth_store.DEFAULTS | {"learn_hours": 0} | settings
        self.tracker = Tracker(self.database, self.settings, list(zones), self.now)

    def hear(self, *reports, windows=1, **zones):
        heard = {HOME: list(reports)} | zones.get("zones", {})
        for _ in range(windows):
            self.now += 5
            self.wall += 5
            self.tracker.window(heard, self.now, self.wall)

    def events(self, kind=None):
        rows = self.database.execute("SELECT * FROM events ORDER BY id")
        return [dict(r) for r in rows if kind in (None, r["kind"])]

    def enroll(self, address, kind="worker", name="Sam", zone=HOME, rssi=-60):
        other = bluetooth_store.connect()
        other.execute(
            "INSERT OR REPLACE INTO devices VALUES (?, ?, ?, ?, ?)",
            (address, kind, name, zone, rssi),
        )
        other.close()


class TrackerTest(Tracking):
    def test_unknown_device_at_night_raises_one_alert(self):
        self.start()
        self.hear(fixed(TAG, -80), windows=1)
        self.assertEqual(self.events(), [])
        self.hear(fixed(TAG, -60), windows=5)
        self.hear(windows=80)
        (event,) = self.events()
        self.assertEqual((event["kind"], event["outcome"]), ("unknown", "alert"))
        self.assertEqual((event["peak"], event["zone"]), (-60, HOME))
        self.assertAlmostEqual(event["ended"] - event["started"], 25, delta=1)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(len(self.wakes), 1)

    def test_log_never_holds_an_address(self):
        self.start()
        self.hear(fixed(TAG), private(1), windows=10)
        self.tracker.stop(self.now, self.wall)
        self.database.close()
        content = (self.folder / "bluetooth.db").read_bytes().upper()
        for address in (TAG, private(1).address):
            self.assertNotIn(address.encode(), content)
            self.assertNotIn(bytes.fromhex(address.replace(":", "")), content)
        self.database = bluetooth_store.connect()
        self.addCleanup(self.database.close)

    def test_silent_mode_logs_without_alerting(self):
        self.start()
        silent.set(True)
        self.hear(fixed(TAG), windows=5)
        self.assertEqual([e["outcome"] for e in self.events()], ["silent"])
        self.assertEqual((self.sent, self.wakes), ([], []))

    def test_day_is_only_logged_until_night_falls(self):
        self.start(wall=NIGHT - 3 * 3600 - 60)  # 19:59
        self.hear(fixed(TAG), windows=5)
        self.assertEqual([e["outcome"] for e in self.events()], ["log"])
        self.assertEqual(self.sent, [])
        self.hear(fixed(TAG), windows=20)
        self.assertEqual([e["outcome"] for e in self.events()], ["alert"])
        self.assertEqual(len(self.sent), 1)

    def test_enrolled_worker_is_named_and_never_alerts(self):
        self.start()
        self.enroll(TAG)
        self.hear(fixed(TAG), windows=5)
        self.assertEqual(
            [(e["kind"], e["name"]) for e in self.events()], [("known", "Sam")]
        )
        self.assertEqual(self.sent, [])

    def test_enrolling_while_present_closes_the_unknown_entry(self):
        self.start()
        self.hear(fixed(TAG), windows=5)
        self.enroll(TAG)
        self.hear(fixed(TAG), windows=2)
        unknown, known = self.events()
        self.assertIsNotNone(unknown["ended"])
        self.assertEqual((known["kind"], known["ended"]), ("known", None))

    def test_weak_signals_are_ignored(self):
        self.start()
        self.hear(fixed(TAG, -95), private(1, -95), windows=10)
        self.assertEqual(self.events(), [])

    def test_learning_keeps_only_what_stays_put(self):
        self.start(learn_hours=1)
        for window in range(720):
            reports = [fixed(TV, -60 + window % 3)]
            if window < 100:
                reports.append(fixed(TAG, -70))  # a visitor
            reports.append(fixed("00:00:00:00:00:09", -40 - 45 * (window % 2)))
            self.hear(*reports)
        self.assertFalse(self.tracker.learning)
        rows = self.database.execute("SELECT address, kind FROM devices").fetchall()
        self.assertEqual([tuple(r) for r in rows], [(TV, "equipment")])
        self.assertEqual(self.events(), [])
        left = self.database.execute("SELECT count(*) FROM learning").fetchone()[0]
        self.assertEqual(left, 0)
        self.hear(fixed(TV, -60), windows=10)
        self.assertEqual(self.events(), [])

    def test_learning_survives_a_restart_and_can_be_repeated(self):
        self.start(learn_hours=1)
        self.hear(fixed(TV), windows=360)
        self.tracker.stop(self.now, self.wall)
        self.start(learn_hours=1)
        self.hear(fixed(TV), windows=365)
        self.assertFalse(self.tracker.learning)
        self.assertIn(TV, self.tracker.equipment)
        bluetooth_view.act("learn", {})
        self.hear(fixed(TV))
        self.assertTrue(self.tracker.learning)
        self.assertEqual(self.tracker.equipment, {})

    def test_equipment_that_moves_or_vanishes(self):
        self.start()
        self.enroll(TV, "equipment", "Pump", rssi=-60)
        self.hear(fixed(TV, -60), windows=20)
        self.hear(fixed(TV, -82), windows=100)
        self.assertEqual([e["kind"] for e in self.events()], ["moved"])
        self.hear(fixed(TV, -60), windows=30)
        self.assertIsNotNone(self.events("moved")[0]["ended"])
        self.hear(windows=370)
        (missing,) = self.events("missing")
        self.assertEqual((missing["name"], missing["outcome"]), ("Pump", "alert"))
        self.hear(fixed(TV, -60))
        self.assertIsNotNone(self.events("missing")[0]["ended"])

    def test_removed_equipment_is_no_longer_missing(self):
        self.start()
        self.enroll(TV, "equipment", "Pump", rssi=-60)
        self.hear(windows=370)
        self.assertIsNone(self.events("missing")[0]["ended"])
        other = bluetooth_store.connect()
        other.execute("DELETE FROM devices")
        other.close()
        self.hear()
        (missing,) = self.events("missing")
        self.assertEqual((missing["ended"], missing["zone"]), (self.wall, HOME))

    def test_rotating_addresses_are_counted_not_followed(self):
        self.start(learn_hours=1)
        # The household phone changes address every 15 minutes.
        for window in range(1000):
            self.hear(private(window // 180))
        self.assertEqual(self.events(), [])
        self.hear(private(50), private(51), windows=6)
        self.hear(private(52), private(53), windows=6)
        self.hear(private(53), windows=80)
        (event,) = self.events()
        self.assertEqual((event["kind"], event["count"]), ("private", 1))
        self.assertIsNone(event["peak"])  # can't tell which one is new
        self.assertIsNotNone(event["ended"])

    def test_private_device_alone_gets_a_distance(self):
        self.start()
        self.hear(windows=100)
        self.hear(private(1, -60), windows=3)
        self.assertEqual(self.events()[0]["peak"], -60)
        self.assertIn("Rough distance: near", self.sent[0][1])

    def test_a_workers_tag_covers_their_phone(self):
        self.start()
        self.enroll(TAG)
        self.hear(windows=100)
        self.hear(fixed(TAG), private(1), private(2), windows=10)
        self.assertEqual(self.events("private"), [])

    def test_nearest_zone_is_named_once(self):
        self.start(
            zones=(HOME, GATE),
            sensors=[{"id": "gate", "zone": GATE, "key": "00" * 32}],
        )
        self.hear(fixed(TAG, -85), windows=4, zones={GATE: [fixed(TAG, -50)]})
        (event,) = self.events()
        self.assertEqual(event["zone"], GATE)
        self.assertIn(GATE, self.sent[0][0])

    def test_sensor_offline_is_reported_and_is_not_missing_equipment(self):
        self.start(
            zones=(HOME, GATE),
            sensors=[{"id": "gate", "zone": GATE, "key": "00" * 32}],
        )
        self.enroll(TV, "equipment", "Pump", zone=GATE)
        self.hear(zones={GATE: [fixed(TV, -60)]}, windows=5)
        self.hear(windows=500)
        self.assertEqual([e["kind"] for e in self.events()], ["offline"])
        self.hear(zones={GATE: [fixed(TV, -60)]})
        self.assertIsNotNone(self.events()[0]["ended"])


class ViewTest(Tracking):
    def publish(self):
        state = self.tracker.state(self.now) | {"updated": time.time()}
        bluetooth_store.write_state(state)

    def test_enrolling_through_the_page(self):
        self.start()
        self.hear(fixed(TAG), windows=3)
        self.publish()
        page = bluetooth_view.view()
        self.assertNotIn(TAG, json.dumps(page))
        self.assertEqual(page["alert"]["place"], HOME)
        self.assertEqual(page["alert"]["distance"], "medium")
        data = {"id": page["live"][0]["id"], "name": "Sam", "kind": "worker"}
        with self.assertRaisesRegex(ValueError, "agree"):
            bluetooth_view.act("enroll", data)
        bluetooth_view.act("enroll", data | {"agreed": True})
        self.hear(fixed(TAG))
        self.assertEqual(self.events()[-1]["kind"], "known")
        bluetooth_view.act("seen", {})
        self.assertIsNone(bluetooth_view.view()["alert"])

    def test_old_entries_are_deleted_unless_saved(self):
        self.start()
        self.hear(fixed(TAG), windows=3)
        self.hear(windows=80)
        self.hear(fixed(TAG), windows=3)
        self.hear(windows=80)
        first = self.events()[0]["id"]
        with self.assertRaises(ValueError):
            bluetooth_view.act("save", {"id": first, "incident": " "})
        bluetooth_view.act("save", {"id": first, "incident": "Report 12"})
        bluetooth_store.purge(self.database, self.wall + 8 * 86400, 7)
        self.assertEqual([e["id"] for e in self.events()], [first])

    def test_what_is_still_going_on_is_not_deleted(self):
        self.start()
        self.enroll(TV, "equipment", "Pump", rssi=-60)
        self.hear(windows=370)
        bluetooth_store.purge(self.database, self.wall + 8 * 86400, 7)
        self.assertEqual(len(self.events("missing")), 1)

    def test_the_number_of_a_deleted_entry_is_not_used_again(self):
        self.start()
        self.enroll(TAG)
        self.hear(fixed(TAG), windows=3)
        (device,) = bluetooth_view.view()["devices"]
        bluetooth_view.act("remove", {"id": device["id"]})
        stranger = fixed("C0:00:00:00:00:77")
        self.hear(stranger, windows=2)
        self.hear(stranger, fixed(TAG), windows=100)
        self.assertEqual([e["ended"] for e in self.events()], [None, None])
        self.assertGreater(self.events()[0]["id"], 1)

    def test_turning_silent_mode_on_is_told_to_phones_once(self):
        for wanted in (True, True, False):
            bluetooth_view.act("silent", {"silent": wanted})
        self.assertEqual([t for t, _ in self.sent], ["Silent mode was turned on"])

    def test_bad_requests(self):
        for action, data in (
            ("nope", {}),
            ("silent", {"silent": "yes"}),
            ("silent", []),
        ):
            with self.assertRaises(ValueError):
                bluetooth_view.act(action, data)


def private_address(key: bytes, number: int) -> str:
    """The changing address a phone with this key could use."""
    prand = bytes([0x40, 0, number])
    block = bytes(13) + prand
    tail = bluetooth_phones.encrypt_block(bluetooth_phones.expand_key(key), block)[-3:]
    return (prand + tail).hex(":").upper()


class PhoneTest(Tracking):
    KEY = bytes.fromhex("ec0234a357c8ad05341010a60a397d9b")

    def test_aes_and_address_examples_from_the_standards(self):
        keys = bluetooth_phones.expand_key(bytes(range(16)))
        block = bytes.fromhex("00112233445566778899aabbccddeeff")
        self.assertEqual(
            bluetooth_phones.encrypt_block(keys, block).hex(),
            "69c4e0d86a7b0430d8cdb78070b4c55a",
        )
        # The sample data for the address hash in the Bluetooth Core Specification.
        keys = bluetooth_phones.expand_key(self.KEY)
        self.assertTrue(bluetooth_phones.matches(keys, "70:81:94:0D:FB:AA"))
        self.assertFalse(bluetooth_phones.matches(keys, "70:81:94:0D:FB:AB"))

    def test_enrolled_phone_is_known_through_address_changes(self):
        self.start()
        self.hear(windows=100)
        bluetooth_phones.add("Sam", self.KEY)
        for number in range(1, 20):
            address = private_address(self.KEY, number)
            self.hear(Report(address, False, -70), windows=20)
        self.assertEqual(
            [(e["kind"], e["name"]) for e in self.events()], [("known", "Sam")]
        )
        self.assertEqual(self.sent, [])
        self.assertLessEqual(len(self.tracker.phones.checked), 1)

    def test_strangers_phone_beside_an_enrolled_one_still_alerts(self):
        self.start(private_per_worker=1)
        self.hear(windows=100)
        bluetooth_phones.add("Sam", self.KEY)
        known = Report(private_address(self.KEY, 1), False, -70)
        self.hear(known, private(9), windows=5)
        self.assertEqual(len(self.events("private")), 1)

    def test_removing_a_worker_deletes_the_key_and_their_log(self):
        self.start()
        bluetooth_phones.add("Sam", self.KEY)
        self.assertEqual(bluetooth_phones.KEYS.stat().st_mode & 0o777, 0o600)
        phone = Report(private_address(self.KEY, 1), False, -70)
        self.hear(phone, windows=3)
        (device,) = bluetooth_view.view()["devices"]
        self.assertNotIn(self.KEY.hex(), json.dumps(bluetooth_view.view()))
        bluetooth_view.act("remove", {"id": device["id"]})
        self.assertNotIn(self.KEY.hex(), bluetooth_phones.KEYS.read_text())
        self.assertEqual(self.events("known"), [])
        self.hear(phone, windows=3)
        self.assertEqual(self.events("known"), [])
        self.assertEqual(self.tracker.devices, {})

    def test_removing_a_tag_deletes_its_log_too(self):
        self.start()
        self.enroll(TAG)
        self.hear(fixed(TAG), windows=3)
        (device,) = bluetooth_view.view()["devices"]
        bluetooth_view.act("remove", {"id": device["id"]})
        self.assertEqual(
            (self.events("known"), bluetooth_view.view()["devices"]), ([], [])
        )


class WalkTest(Tracking):
    def walk(self, feet, rssi, windows=20):
        bluetooth_view.act("walk", {"id": 1, "zone": HOME, "feet": feet})
        row = bluetooth_store.get_meta(self.database, "walk", None)
        self.wall = row["start"] - 30
        reports = [fixed(TAG, rssi)] if rssi else []
        self.hear(*reports, windows=windows)

    def begin(self):
        self.start(day_alerts=True)
        self.enroll(TAG)
        self.hear(fixed(TAG))
        state = self.tracker.state(self.now) | {"updated": time.time()}
        bluetooth_store.write_state(state)

    def test_three_distances_give_a_range_in_feet(self):
        self.begin()
        for feet, rssi in ((10, -60), (30, -72), (90, -84)):
            self.walk(feet, rssi)
            self.assertTrue(bluetooth_view.view()["walk_result"]["worked"])
        self.assertTrue(bluetooth_view.view()["zones"][0]["measured"])
        self.hear(windows=80)
        self.hear(fixed("C0:00:00:00:00:77", -72), windows=3)
        (event,) = (
            e for e in bluetooth_view.view()["events"] if e["kind"] == "unknown"
        )
        self.assertEqual(event["distance"], "medium")
        low, high = (int(word) for word in event["feet"].split() if word.isdecimal())
        self.assertTrue(low < 30 < high, event["feet"])
        self.assertIn(event["feet"], self.sent[-1][1])
        bluetooth_view.act("walk_clear", {"zone": HOME})
        self.assertTrue(all(e["feet"] is None for e in bluetooth_view.view()["events"]))

    def test_out_of_range_is_not_recorded(self):
        self.begin()
        self.walk(200, None)
        self.assertFalse(bluetooth_view.view()["walk_result"]["worked"])
        self.assertEqual(self.database.execute("SELECT * FROM ranges").fetchall(), [])

    def test_starting_again_forgets_the_walk_before(self):
        self.begin()
        self.walk(10, -50, windows=10)
        self.walk(90, -84, windows=1)
        self.assertEqual(self.tracker.walk_signals, [])

    def test_bad_requests(self):
        self.begin()
        good = {"id": 1, "zone": HOME, "feet": 10}
        for wrong in (
            {"feet": 1},
            {"feet": True},
            {"zone": "x"},
            {"id": 9},
            {"id": "phone:x"},
        ):
            with self.assertRaises(ValueError):
                bluetooth_view.act("walk", good | wrong)

    def test_fits_that_make_no_sense_are_refused(self):
        self.assertIsNone(bluetooth_range.fit([(10, -60), (30, -70)]))
        self.assertIsNone(bluetooth_range.fit([(10, -60), (11, -70), (12, -80)]))
        self.assertIsNone(bluetooth_range.fit([(10, -80), (30, -70), (90, -60)]))
        fitted = bluetooth_range.fit([(10, -60), (30, -72), (90, -84)])
        self.assertTrue(bluetooth_range.feet_text(-120, fitted).startswith("over"))
        self.assertTrue(bluetooth_range.feet_text(-30, fitted).startswith("up to"))


class CameraTest(Files):
    def test_nearest_event_is_linked(self):
        self.database.execute(
            "INSERT INTO events (kind, started, ended, outcome)"
            " VALUES ('unknown', 1000, 1010, 'alert')"
        )
        answer = [
            {"id": "far", "camera": "barn", "start_time": 900},
            {"id": "near", "camera": "gate", "start_time": 1004},
        ]
        with mock.patch("urllib.request.urlopen") as urlopen:
            urlopen.return_value.__enter__.return_value.read.return_value = json.dumps(
                answer
            ).encode()
            bluetooth.link_cameras(self.database, "http://frigate", 1100)
        row = self.database.execute("SELECT * FROM events").fetchone()
        self.assertEqual((row["camera"], row["camera_event"]), ("gate", "near"))

    def test_frigate_being_down_is_retried_then_dropped(self):
        self.database.execute(
            "INSERT INTO events (kind, started, ended, outcome)"
            " VALUES ('unknown', 1000, 1010, 'alert')"
        )
        for now, checked in ((1100, 0), (3000, 1)):
            with mock.patch("urllib.request.urlopen", side_effect=OSError):
                bluetooth.link_cameras(self.database, "http://frigate", now)
            row = self.database.execute("SELECT * FROM events").fetchone()
            self.assertEqual(row["camera_checked"], checked)


class HciTest(unittest.TestCase):
    def test_address_kinds(self):
        self.assertTrue(bluetooth_hci.is_fixed(0, "00:11:22:33:44:55"))
        self.assertTrue(bluetooth_hci.is_fixed(1, TAG))
        self.assertFalse(bluetooth_hci.is_fixed(1, "40:00:00:00:00:01"))
        self.assertFalse(bluetooth_hci.is_fixed(1, "00:00:00:00:00:01"))

    def test_damaged_packets_are_ignored(self):
        packet = report_packet(1, TAG, -70)
        self.assertEqual(bluetooth_hci.parse_reports(packet), [fixed(TAG)])
        for length in range(len(packet)):
            self.assertEqual(bluetooth_hci.parse_reports(packet[:length]), [])

    def test_bluetooth_5_reports(self):
        packet = extended_packet(1, TAG, -70)
        self.assertEqual(bluetooth_hci.parse_reports(packet), [fixed(TAG)])
        for length in range(len(packet)):
            self.assertEqual(bluetooth_hci.parse_reports(packet[:length]), [])
        self.assertEqual(
            bluetooth_hci.parse_reports(extended_packet(0xFF, TAG, -70)), []
        )

    def test_listener_only_ever_scans_passively(self):
        old = (0, report_packet, {0x2003, 0x200B, 0x200C}, 4)
        new = (1 << 12, extended_packet, {0x2003, 0x2041, 0x2042}, 7)
        for features, report, expected, kind_at in (old, new):
            with self.subTest(features=features):
                opcodes, setup = self.listen(features, report)
                self.assertEqual(opcodes, expected)
                self.assertEqual(setup[kind_at], 0)  # passive

    def listen(self, features, report):
        ours, adapter = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        commands = []

        def controller():
            while command := adapter.recv(256):
                commands.append(command)
                opcode = struct.unpack_from("<H", command, 1)[0]
                switch = opcode in (0x200C, 0x2042)
                enabling = switch and command[4] == 1
                answer = bytes([0x0C if switch and not enabling else 0])
                if opcode == 0x2003:
                    answer += features.to_bytes(8, "little")
                if enabling:  # a report can arrive before the answer
                    adapter.send(report(1, TAG, -80))
                header = struct.pack("<BBBBH", 4, 0x0E, 3 + len(answer), 1, opcode)
                adapter.send(header + answer)
                if enabling:
                    adapter.send(report(1, TAG, -60))
                    adapter.send(report(0, TV, 127))

        thread = threading.Thread(target=controller, daemon=True)
        thread.start()
        listener = bluetooth_hci.Listener(ours)
        for _ in range(2):
            self.assertEqual(listener.listen(0.1), [fixed(TAG, -60)])
        ours.close()
        thread.join(2)
        adapter.close()
        opcodes = {struct.unpack_from("<H", c, 1)[0] for c in commands}
        setup = next(c for c in commands if c[1:3] in (b"\x0b\x20", b"\x41\x20"))
        return opcodes, setup


class RemoteTest(unittest.TestCase):
    KEY = "11" * 32

    def packet(self, counter, records=b"", key=KEY, sensor=b"gate"):
        body = b"SHB1" + bytes([len(sensor)]) + sensor
        body += struct.pack(">QB", counter, len(records) // 8) + records
        return body + hmac.new(bytes.fromhex(key), body, hashlib.sha256).digest()

    def setUp(self):
        sensors = [{"id": "gate", "zone": GATE, "key": self.KEY}]
        self.remote = bluetooth_remote.RemoteSensors(sensors, port=0)
        self.addCleanup(self.remote.close)
        self.port = self.remote.sock.getsockname()[1]

    def send(self, *packets):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            for packet in packets:
                sock.sendto(packet, ("127.0.0.1", self.port))
        time.sleep(0.05)
        return self.remote.read()

    def test_signed_packet_is_read(self):
        record = b"\x01" + bytes.fromhex("C00000000001")[::-1] + struct.pack("b", -70)
        self.assertEqual(self.send(self.packet(1, record)), {GATE: [fixed(TAG)]})

    def test_quiet_sensor_still_counts_as_listening(self):
        self.assertEqual(self.send(self.packet(1)), {GATE: []})
        self.assertEqual(self.remote.read(), {})

    def test_forged_replayed_and_damaged_packets_are_ignored(self):
        good = self.packet(5)
        self.send(good)
        self.assertEqual(self.send(good, self.packet(4)), {})
        self.assertEqual(self.send(self.packet(6, key="22" * 32)), {})
        self.assertEqual(self.send(self.packet(7, sensor=b"other")), {})
        self.assertEqual(self.send(*(good[:n] for n in range(len(good)))), {})


class PhoneAlertTest(unittest.TestCase):
    def test_priority_is_set_only_when_urgent(self):
        requests = queue.Queue()

        class Ntfy(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                requests.put((self.headers["Priority"], body.decode()))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *_):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Ntfy)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        section = {"ntfy_url": f"http://127.0.0.1:{server.server_port}/farm"}
        with mock.patch.object(alerts, "_section", return_value=section):
            alerts.send("Gate", "Check the cameras.")
            self.assertEqual(
                requests.get(timeout=5), (None, "Gate\nCheck the cameras.")
            )
            alerts.send("Gate", "Check the cameras.", urgent=True)
            self.assertEqual(requests.get(timeout=5)[0], "urgent")


class SettingsTest(Files):
    def test_night_hours_cross_midnight(self):
        self.assertTrue(alerts.night(NIGHT))
        self.assertFalse(alerts.night(DAY))
        settings = {"night": {"from": "11:00", "to": "13:00"}}
        alerts.SETTINGS.write_text(json.dumps(settings))
        self.assertTrue(alerts.night(DAY))
        self.assertFalse(alerts.night(NIGHT))

    def test_distance_bands(self):
        bands = [distance(rssi) for rssi in (-50, -70, -85, None)]
        self.assertEqual(bands, ["near", "medium", "far", None])

    def test_service_keeps_running_without_an_adapter(self):
        def stop_later(*_):
            if len(states) >= 3:
                raise bluetooth.Stop

        states = []
        real = bluetooth_store.write_state

        def record(state):
            states.append(state)
            real(state)
            stop_later()

        error = bluetooth_hci.AdapterError("no_le", "too old")
        with (
            mock.patch.object(bluetooth, "open_adapter", side_effect=error),
            mock.patch.object(bluetooth.time, "sleep"),
            mock.patch.object(bluetooth.store, "write_state", record),
        ):
            settings = bluetooth_store.settings()
            with self.assertRaises(bluetooth.Stop):
                bluetooth.watch(
                    self.database, settings, bluetooth.Radio(settings), None
                )
        self.assertEqual(states[-1]["problem"], "no_le")
        self.assertEqual(bluetooth_view.view()["problem"], "no_le")


if __name__ == "__main__":
    unittest.main()
