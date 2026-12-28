import csv
import hashlib
import io
import itertools
import json
import random
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.parse
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from secure_home import (
    files,
    incidents,
    incidents_export,
    incidents_sources,
    incidents_store,
    incidents_view,
)
from secure_home.incidents_score import Signal, most_at_once, score
from secure_home.incidents_store import Store

DAY = time.mktime((2026, 12, 23, 12, 0, 0, 0, 0, -1))
NIGHT = time.mktime((2026, 12, 24, 2, 0, 0, 0, 0, -1))
MINUTE = 60


def signal(key, kind="person", start=NIGHT, end=None, camera="pen", **more):
    end = start + 20 if end is None else end
    if kind in ("device", "radio"):
        camera = None
    return Signal(key, "camera", kind, start, end, camera=camera, **more)


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.patch(incidents_store, "FOLDER", self.base)
        self.patch(files, "SETTINGS", self.base / "settings.json")
        self.patch(files, "CLIPS", self.base / "clips")
        self.patch(files, "WIFI_LOG", self.base / "wifi-log.json")
        self.patch(files, "WAKE", self.base / "wake")
        self.patch(incidents_sources, "LOGIN", self.base / "login.json")
        self.patch(incidents_sources, "WIFI_EVENTS", self.base / "wifi-events.json")
        if incidents_sources.bluetooth_store:
            database = self.base / "bluetooth.db"
            self.patch(incidents_sources.bluetooth_store, "DATABASE", database)
        self.patch(incidents, "alerts", mock.Mock())
        self.patch(incidents, "silent", mock.Mock(**{"get.return_value": False}))
        self.settings(mode="lite")
        self.store = Store()
        self.addCleanup(self.store.database.close)

    def patch(self, owner, name, value):
        patch = mock.patch.object(owner, name, value)
        patch.start()
        self.addCleanup(patch.stop)

    def settings(self, mode="lite", guarded=("Loading pen",), **more):
        places = {name: {"guarded": True, "x": None, "y": None} for name in guarded}
        chosen = {"cameras": {"pen": {"place": "Loading pen"}}, "places": places}
        files.write_json(files.SETTINGS, {"mode": mode, "incidents": chosen | more})

    def rows(self):
        return self.store.database.execute(
            "SELECT * FROM incidents ORDER BY start"
        ).fetchall()

    def add_clip(self, camera, name, start, end, played, error=0, content=b"video"):
        folder = files.CLIPS / camera
        (folder / "played").mkdir(parents=True, exist_ok=True)
        (folder / "played" / name).write_bytes(content)
        entry = {"clip": name, "recorded_start": start, "recorded_end": end}
        entry |= {"played_start": played, "clock_error": error}
        with (folder / "playback.jsonl").open("a") as history:
            history.write(json.dumps(entry) + "\n")


class ScoreTest(unittest.TestCase):
    def rate(self, *signals, guarded=("Loading pen",)):
        night = lambda moment: moment >= NIGHT - 6 * 3600
        return score(list(signals), night, set(guarded), NIGHT + 3600)

    def test_the_situation_decides(self):
        pen = {"place": "Loading pen"}
        cow = signal("cow", "animal", DAY, **pen)
        self.assertEqual(self.rate(cow).points, 0)
        self.assertEqual(self.rate(signal("a", start=DAY, place="Yard")).level, "low")
        self.assertEqual(self.rate(signal("a", place="Yard")).level, "check")
        worst = self.rate(
            signal("a", **pen),
            signal("b", "device", NIGHT + MINUTE),
            signal(
                "c", "vehicle", data={"plate": "KRT4182", "trailer": "livestock"}, **pen
            ),
        )
        self.assertEqual((worst.level, worst.points), ("high", 100))
        self.assertEqual(
            [reason.points for reason in worst.reasons], [25, 15, 15, 10, 25, 20, 20]
        )

    def test_the_points_add_up_to_the_score(self):
        found = self.rate(signal("a", place="Yard"), signal("b", "device"))
        self.assertEqual(sum(r.points for r in found.reasons), found.points)
        for reason in found.reasons:
            self.assertTrue(reason.signals)

    def test_cattle_moving_at_night_stays_low(self):
        moving = [
            signal(str(n), "motion", NIGHT + n * 60, place="Loading pen")
            for n in range(9)
        ]
        self.assertEqual(self.rate(*moving).level, "low")
        # In Lite mode nothing recognizes people, so a phone beside it has to count.
        phone = signal("phone", "device")
        self.assertEqual(self.rate(*moving, phone).level, "high")

    def test_known_people_lower_it_but_cannot_hide_a_night_visit(self):
        sam = signal("tag", "device", DAY, known="Sam")
        stranger = signal("a", start=DAY, place="Yard")
        self.assertEqual(self.rate(stranger, sam).points, 10)
        sam.start, sam.end = NIGHT, None
        at_pen = signal("a", place="Loading pen")
        with_sam, alone = self.rate(at_pen, sam), self.rate(at_pen)
        self.assertEqual(with_sam.points, alone.points)
        self.assertIn("No points off", with_sam.reasons[-1].text)

    def test_unrelated_moments_do_not_add_up(self):
        apart = [
            signal("a", start=NIGHT, place="Yard"),
            signal("b", "device", NIGHT + 40 * MINUTE),
        ]
        self.assertEqual(self.rate(*apart).points, 50)

    def test_one_person_lost_and_found_is_not_a_group(self):
        again = [
            signal(str(n), start=NIGHT + n * 30, end=NIGHT + n * 30 + 20)
            for n in range(9)
        ]
        self.assertEqual(most_at_once(again, NIGHT), 1)
        together = [signal(str(n), start=NIGHT + n, end=NIGHT + 60) for n in range(10)]
        self.assertEqual(most_at_once(together, NIGHT), 10)


class StoreTest(Case):
    def test_order_of_arrival_does_not_matter(self):
        visit = [
            signal("phone", "device", NIGHT),
            signal("person", start=NIGHT + 8 * MINUTE),
            signal("truck", "vehicle", NIGHT + 16 * MINUTE),
            signal("later", start=NIGHT + 60 * MINUTE),
        ]
        results = set()
        for order in itertools.permutations(visit):
            with Store(":memory:") as store:
                for one in order:
                    store.add([one], NIGHT + 7200)
                rows = store.database.execute(
                    "SELECT start, end, score, title FROM incidents ORDER BY start"
                )
                results.add(tuple(tuple(row) for row in rows))
        self.assertEqual(len(results), 1)
        self.assertEqual(len(results.pop()), 2)

    def test_a_late_clip_joins_two_incidents(self):
        self.store.add([signal("a")], NIGHT + 60)
        self.store.add([signal("b", start=NIGHT + 18 * MINUTE)], NIGHT + 1200)
        self.assertEqual(len(self.rows()), 2)
        late = signal("c", "motion", NIGHT + 9 * MINUTE)
        self.assertEqual(self.store.add([late], NIGHT + 3600), {1})
        self.assertEqual(len(self.rows()), 1)

    def test_nothing_changes_when_asked_again(self):
        first = signal("a")
        self.assertTrue(self.store.add([first], NIGHT + 60))
        self.assertFalse(self.store.add([first], NIGHT + 120))

    def test_a_plate_read_later_can_clear_an_incident(self):
        self.store.add([signal("car", "vehicle")], NIGHT + 60)
        self.assertEqual(len(self.rows()), 1)
        self.store.add([signal("car", "vehicle", known="Farm truck")], NIGHT + 90)
        self.assertEqual(self.rows(), [])

    def test_a_parked_truck_does_not_join_the_whole_day(self):
        parked = signal("truck", "vehicle", DAY)
        parked.end = None
        self.store.add([parked, signal("a", start=DAY + 5 * 3600)], DAY + 6 * 3600)
        self.assertEqual(len(self.rows()), 2)

    def test_a_busy_day_is_split(self):
        busy = [signal(str(n), start=DAY + n * 300) for n in range(100)]
        random.Random(1).shuffle(busy)
        self.store.add(busy, DAY + 40000)
        for row in self.rows():
            self.assertLessEqual(row["end"] - row["start"], 4 * 3600)

    def test_old_incidents_go_and_saved_ones_stay(self):
        cow = signal("cow", "animal", DAY + 60)
        self.store.add([signal("a", start=DAY), cow, signal("b")], NIGHT)
        self.store.database.execute("UPDATE incidents SET saved = 1 WHERE id = 1")
        self.store.delete_old(NIGHT + 30 * 86400, 7)
        self.assertEqual([row["id"] for row in self.rows()], [1])
        kept = [s.key for s in self.store.signals(1, NIGHT)]
        self.assertEqual(kept, ["a", "cow"])

    def test_copies_are_kept_no_longer_than_the_shortest_log(self):
        files.write_json(files.SETTINGS, {"wifi": {"keep_days": 2}})
        self.assertEqual(incidents_store.settings()["kept_days"], 2)


class SourcesTest(Case):
    def event(self, start, **more):
        return {
            "id": f"{start}-abc",
            "camera": "pen",
            "label": "person",
            "start_time": start,
            "end_time": start + 6,
            "has_snapshot": True,
            "has_clip": True,
            "data": {"type": "object"},
        } | more

    def signals(self, *events, now=None):
        chosen = incidents_store.settings()
        clips = incidents_sources.all_clips(0)
        now = now or NIGHT + 3600
        return incidents_sources.event_signals(list(events), clips, chosen, now)

    def test_a_replayed_clip_goes_back_to_its_real_time(self):
        played = NIGHT + 20 * MINUTE
        self.add_clip("pen", "c.mp4", NIGHT, NIGHT + 30, played, error=95)
        [found] = self.signals(self.event(played + 4))
        self.assertEqual(found.start, NIGHT + 4)
        self.assertEqual(found.end, NIGHT + 10)
        self.assertEqual(found.reported_start, played + 4)
        self.assertIn("20 minutes later", found.correction)
        self.assertIn("95 seconds behind", found.correction)

    def test_clips_played_one_after_the_other(self):
        # The next clip's first picture shows for a while before its time is noted.
        played = NIGHT + 20 * MINUTE
        self.add_clip("pen", "a.mp4", NIGHT, NIGHT + 30, played)
        self.add_clip("pen", "b.mp4", NIGHT + 300, NIGHT + 330, played + 39)
        last, first = self.signals(self.event(played + 28), self.event(played + 37))
        self.assertEqual((last.data["clip"], last.start), ("a.mp4", NIGHT + 28))
        self.assertEqual((first.data["clip"], first.start), ("b.mp4", NIGHT + 300))

    def test_waits_for_the_bridge_to_note_the_clip(self):
        self.add_clip("pen", "c.mp4", NIGHT, NIGHT + 30, None)
        event = self.event(NIGHT + 1200)
        self.assertEqual(self.signals(event, now=NIGHT + 1230), [])
        [found] = self.signals(event, now=NIGHT + 1200 + 601)
        self.assertEqual(found.start, NIGHT + 1200)
        self.assertIn("could not be matched", found.correction)

    def test_live_alerts_and_other_cameras_are_not_moved(self):
        self.add_clip("pen", "c.mp4", NIGHT, NIGHT + 30, NIGHT + 600)
        by_hand = self.event(NIGHT + 602, label="motion", data={"type": "api"})
        other = self.event(NIGHT + 603, camera="gate")
        for found in self.signals(by_hand, other):
            self.assertIsNone(found.correction)

    def test_camera_clock(self):
        self.add_clip("pen", "c.mp4", NIGHT, NIGHT + 30, None, error=-300)
        clips = incidents_sources.all_clips(0)
        [found] = incidents_sources.clip_signals(clips, incidents_store.settings())
        self.assertEqual(found.reported_start, NIGHT + 300)
        self.assertIn("5 minutes ahead", found.correction)

    def test_a_herd_is_one_line_for_each_clip(self):
        for minute in (0, 5):
            start = NIGHT + minute * MINUTE
            self.add_clip("pen", f"{minute}.mp4", start, start + 30, start + 3)
        herd = [
            self.event(NIGHT + minute * MINUTE + second, id=f"{minute}-{second}")
            | {"label": label}
            for minute in (0, 5)
            for second in range(5, 25)
            for label in ("cow", "horse")
        ]
        found = [s for s in self.signals(*herd) if s.kind == "animal"]
        self.assertEqual(len(found), 4)
        self.assertEqual(found[0].start, NIGHT + 2)

    def test_names_and_logos(self):
        car = {"label": "car"}
        known, van = self.signals(
            self.event(NIGHT, sub_label="Farm truck", **car),
            self.event(NIGHT + 1, sub_label="fedex", **car),
        )
        self.assertEqual((known.known, known.opens), ("Farm truck", False))
        self.assertEqual((van.known, van.opens), (None, True))

    def test_a_left_out_camera_is_left_out(self):
        self.settings(cameras={"pen": {"place": "Road", "ignore": True}})
        self.add_clip("pen", "c.mp4", NIGHT, NIGHT + 30, None)
        self.assertEqual(self.signals(self.event(NIGHT)), [])
        clips = incidents_sources.all_clips(0)
        chosen = incidents_store.settings()
        self.assertEqual(incidents_sources.clip_signals(clips, chosen), [])

    def test_wifi_protection(self):
        base = {"start": NIGHT, "end": NIGHT + 60, "place": "House", "title": "T"}
        events = [
            base | {"id": 1, "kind": "attack"},
            base | {"id": 2, "kind": "arrival", "name": "Sam"},
            base | {"id": 3, "kind": "camera", "camera": "pen"},
            base | {"id": 4, "kind": "something new"},
        ]
        files.write_json(incidents_sources.WIFI_EVENTS, events)
        found = incidents_sources.protection_signals(0)
        self.assertEqual([s.opens for s in found], [True, False, False])
        self.assertEqual(found[1].known, "Sam")

    @unittest.skipIf(incidents_sources.bluetooth_store is None, "needs the sensor")
    def test_bluetooth(self):
        self.assertEqual(incidents_sources.bluetooth_signals(0), [])
        database = incidents_sources.bluetooth_store.connect()
        self.addCleanup(database.close)
        insert = (
            "INSERT INTO events (kind, name, started, ended, peak, zone, count, outcome)"
            " VALUES (?, ?, ?, ?, ?, 'Gate', 2, 'log')"
        )
        database.execute(insert, ("private", None, NIGHT, None, -50))
        database.execute(insert, ("known", "Sam", NIGHT, NIGHT + 9, -60))
        database.execute(insert, ("missing", "Pump", NIGHT, NIGHT + 9, None))
        found = incidents_sources.bluetooth_signals(0)
        self.assertEqual([s.opens for s in found], [True, False, True])
        self.assertIsNone(found[0].end)
        self.assertIsNotNone(found[0].data["distance"])


class FakeFrigate(BaseHTTPRequestHandler):
    events: list = []
    logins: list = []
    protected = True

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        if self.protected and self.headers.get("Cookie") != "frigate_token=good":
            return self.answer(401)
        if url.path == "/api/events":
            query = urllib.parse.parse_qs(url.query)
            after, offset = float(query["after"][0]), int(query["offset"][0])
            found = [e for e in self.events if e["start_time"] > after]
            return self.answer(200, json.dumps(found[offset : offset + 200]).encode())
        if url.path == "/api/stats":
            return self.answer(200, b'{"service": {"last_updated": 0}}')
        if url.path.endswith(("snapshot-clean.webp", "clip.mp4")):
            return self.answer(200, url.path.encode())
        return self.answer(404)

    def do_POST(self):
        login = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.logins.append(login)
        if login["password"] == "right":
            return self.answer(200, cookie="frigate_token=good; HttpOnly; Path=/")
        return self.answer(401)

    def answer(self, code, body=b"", cookie=None):
        self.send_response(code)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


class WholeTest(Case):
    """The service from the sensors' files to the police copy."""

    def setUp(self):
        super().setUp()
        FakeFrigate.events, FakeFrigate.logins = [], []
        server = ThreadingHTTPServer(("127.0.0.1", 0), FakeFrigate)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        address = f"http://127.0.0.1:{server.server_port}"
        self.patch(incidents_sources, "FRIGATE", address)
        self.joiner = incidents.Joiner(self.store)
        self.keeper = incidents.Keeper(self.store, self.joiner.frigate)

    def wifi(self, *starts, **more):
        visit = {"distance": "near", "signals": 2, "place": "House", "night": True}
        visits = [visit | {"start": s, "end": s + 60} | more for s in starts]
        files.write_json(files.WIFI_LOG, visits)

    def test_signs_in_once_and_never_repeats_a_wrong_password(self):
        self.settings(mode="screen")
        self.joiner.look(NIGHT)
        self.assertEqual(self.store.get("frigate"), "needs sign-in")
        incidents_view.act("sign-in", {"user": "netbook", "password": "wrong"})
        for _ in range(3):
            self.joiner.look(NIGHT)
        self.assertEqual(self.store.get("frigate"), "sign-in refused")
        self.assertEqual(len(FakeFrigate.logins), 1)
        incidents_view.act("sign-in", {"user": "netbook", "password": "right"})
        self.joiner.look(NIGHT)
        self.assertEqual(self.store.get("frigate"), "running")
        self.assertEqual(incidents_sources.LOGIN.stat().st_mode & 0o777, 0o600)

    def test_one_alert_then_a_louder_one(self):
        self.wifi(NIGHT)
        self.joiner.look(NIGHT + 90)
        send = incidents.alerts.send
        send.assert_not_called()  # the Wi-Fi watch has sent its own
        self.assertIsNotNone(incidents_view.alert())
        self.add_clip("pen", "c.mp4", NIGHT, NIGHT + 30, None)
        for _ in range(2):
            self.joiner.look(NIGHT + 20 * MINUTE)
        send.assert_called_once()
        heading, text = send.call_args.args
        self.assertTrue(send.call_args.kwargs["urgent"])
        self.assertIn("HIGH", heading)
        self.assertIn("arrived late", text)
        incidents_view.act("seen", {})
        self.assertIsNone(incidents_view.alert())

    def test_a_person_by_day_alerts_only_in_the_alert_hours(self):
        self.store.add([signal("p", start=DAY)], DAY + 30)
        number = self.rows()[0]["id"]
        self.assertEqual(self.rows()[0]["level"], "check")
        self.joiner.alert(number, DAY + 30)
        incidents.alerts.send.assert_not_called()
        settings = files.load_settings() | {"alert_hours": {"when": "always"}}
        files.write_json(files.SETTINGS, settings)
        self.joiner.alert(number, DAY + 30)
        incidents.alerts.send.assert_called_once()

    def always(self):
        files.write_json(
            files.SETTINGS, files.load_settings() | {"alert_hours": {"when": "always"}}
        )

    def test_a_person_alone_by_day_alerts_and_movement_does_not(self):
        send = incidents.alerts.send
        self.store.add(
            [signal("m", "motion", DAY, camera="yard", place="Yard")], DAY + 30
        )
        number = self.rows()[0]["id"]
        self.always()
        self.joiner.alert(number, DAY + 30)
        send.assert_not_called()
        self.store.add(
            [signal("p", start=DAY + 60, camera="barn", place="Barn")], DAY + 90
        )
        self.assertEqual(self.rows()[0]["level"], "low")
        for _ in range(2):
            self.joiner.alert(number, DAY + 90)
        send.assert_called_once()
        heading, text = send.call_args.args
        self.assertEqual(heading, "Unknown person at Barn")
        self.assertNotIn("police", text)
        self.assertIn("Seen at 12:01", text)
        self.assertFalse(send.call_args.kwargs["urgent"])

    def test_a_known_person_by_day_does_not_alert(self):
        self.store.add(
            [signal("m", "motion", DAY, camera="barn", place="Barn")], DAY + 30
        )
        self.store.add([signal("p", start=DAY, camera="barn", known="Sam")], DAY + 30)
        self.always()
        self.joiner.alert(self.rows()[0]["id"], DAY + 30)
        incidents.alerts.send.assert_not_called()

    def test_somebody_new_much_later_in_a_long_incident_alerts_again(self):
        send = incidents.alerts.send
        self.always()
        counts = []
        for minute in range(0, 64, 8):
            now = DAY + minute * MINUTE
            kind = "person" if minute in (0, 8, 40) else "motion"
            self.store.add([signal(str(minute), kind, now, camera="barn")], now + 30)
            [row] = self.rows()
            self.joiner.alert(row["id"], now + 30)
            counts.append(send.call_count)
        self.assertEqual(counts, [1, 1, 1, 1, 1, 2, 2, 2])

    def test_animals_are_told_once_without_a_sound(self):
        self.always()
        cow = signal(
            "a", "animal", DAY, camera="barn", place="Barn", data={"label": "cow"}
        )
        self.store.add(
            [cow, signal("m", "motion", DAY, camera="barn", place="Barn")], DAY + 30
        )
        for _ in range(2):
            self.joiner.alert(self.rows()[0]["id"], DAY + 40)
        incidents.alerts.send.assert_called_once()
        heading, text = incidents.alerts.send.call_args.args
        self.assertEqual(heading, "Only animals at Barn")
        self.assertIn("cow", text)
        self.assertTrue(incidents.alerts.send.call_args.kwargs["quiet"])
        self.assertFalse(files.WAKE.exists())
        self.store.add(
            [signal("p", start=DAY + 60, camera="barn", place="Barn")], DAY + 90
        )
        self.joiner.alert(self.rows()[0]["id"], DAY + 90)
        self.assertEqual(incidents.alerts.send.call_count, 2)

    def test_what_goes_on_for_longer_than_a_week_does_not_come_back(self):
        attack = {"id": 1, "kind": "blocked", "start": NIGHT, "end": None}
        attack |= {"place": "House", "title": "T"}
        files.write_json(incidents_sources.WIFI_EVENTS, [attack])
        self.joiner.look(NIGHT + 60)
        self.assertEqual(len(self.rows()), 1)
        self.joiner._last_long_look = -float(incidents.LONG_LOOK_SECONDS)
        self.joiner.look(NIGHT + 8 * 86400)
        self.joiner.look(NIGHT + 8 * 86400 + 15)
        self.assertEqual(self.rows(), [])

    def test_silent_mode_and_old_news_send_nothing(self):
        self.wifi(NIGHT, enrolled_nearby=["Sam"])
        self.add_clip("pen", "c.mp4", NIGHT, NIGHT + 30, None)
        incidents.silent.get.return_value = True
        self.joiner.look(NIGHT + 90)
        incidents.silent.get.return_value = False
        self.joiner.look(NIGHT + 120)
        self.wifi(NIGHT, NIGHT - 86400)
        self.add_clip("pen", "d.mp4", NIGHT - 86400, NIGHT - 86370, None)
        self.joiner.look(NIGHT + 150)
        self.assertEqual(len(self.rows()), 2)
        incidents.alerts.send.assert_not_called()
        self.assertFalse(files.WAKE.exists())

    def test_settings_change_the_score(self):
        self.add_clip("pen", "c.mp4", NIGHT, NIGHT + 30, None)
        self.wifi(NIGHT)
        self.joiner.look(NIGHT + 90)
        before = self.rows()[0]["score"]
        self.patch(files.shutil, "chown", mock.Mock())
        time.sleep(0.02)
        settings = {"keep_days": 7, "cameras": [{"camera": "pen", "place": "Yard"}]}
        incidents_view.act("settings", settings | {"places": []})
        self.joiner.look(NIGHT + 120)
        self.assertEqual(self.rows()[0]["score"], before - 20)
        self.assertEqual(
            incidents_view.view()["incidents"][0]["places"], ["Yard", "House"]
        )

    def visit(self):
        self.settings(mode="full")
        incidents_view.act("sign-in", {"user": "netbook", "password": "right"})
        event = {"id": "1.5-gate", "camera": "gate", "label": "car", "sub_label": None}
        event |= {"start_time": NIGHT + 60, "end_time": NIGHT + 80}
        event |= {"has_snapshot": True, "has_clip": True}
        plate = {"type": "object", "recognized_license_plate": "=KRT<4182"}
        known = {"id": "2.5-gate", "sub_label": "Sam's truck", "data": {}}
        FakeFrigate.events = [event | {"data": plate}, event | known]
        self.add_clip("pen", "100-130+95.mp4", NIGHT, NIGHT + 30, None, 95, b"original")
        self.joiner.look(NIGHT + 120)
        incidents_view.act("save", {"id": 1, "name": "Report <7>", "note": "a\nb"})
        self.keeper.keep(NIGHT + 130)

    def test_saved_files_survive_and_are_exact(self):
        self.visit()
        (files.CLIPS / "pen" / "played" / "100-130+95.mp4").unlink()
        detail = incidents_view.detail(1)
        self.assertEqual(
            detail["files"] | {"bytes": 0},
            {"copied": 3, "waiting": 0, "missing": 0, "bytes": 0},
        )
        clip = next(line for line in detail["timeline"] if line["source"] == "tapo")
        self.assertEqual(incidents_view.file(clip["video"]).read_bytes(), b"original")
        self.assertIsNone(incidents_view.file("/incidents/1/../../settings.json"))
        incidents_view.act("release", {"id": 1})
        self.keeper.keep(NIGHT + 200)
        self.assertFalse(incidents.folder_of(1).exists())

    def test_a_missing_file_is_tried_again_and_reported(self):
        self.add_clip("pen", "c.mp4", NIGHT, NIGHT + 30, None)
        (files.CLIPS / "pen" / "played" / "c.mp4").unlink()
        self.joiner.look(NIGHT + 60)
        incidents_view.act("save", {"id": 1})
        moment = NIGHT
        for _ in range(20):
            self.keeper.keep(moment)
            moment += 20000
        self.assertEqual(incidents_view.detail(1)["files"]["missing"], 1)
        target = self.base / "out.zip"
        incidents_export.write(self.store, self.rows()[0], target, False)
        report = zipfile.ZipFile(target).read("report.html").decode()
        self.assertIn("c.mp4 is not included", report)

    def test_police_copy(self):
        self.visit()
        target = self.base / "out.zip"
        incidents_export.write(self.store, self.rows()[0], target, names=False)
        archive = zipfile.ZipFile(target)
        self.assertIsNone(archive.testzip())
        for line in archive.read("checksums-sha256.txt").decode().splitlines():
            digest, name = line.split("  ", 1)
            content = archive.read(name)
            self.assertEqual(hashlib.sha256(content).hexdigest(), digest)
        self.assertEqual(archive.read("files/pen-100-130+95.mp4"), b"original")

        report = archive.read("report.html").decode()
        self.assertIn("Report &lt;7&gt;", report)
        self.assertIn("95 seconds behind", report)
        self.assertIn("Clock problem", report)
        for word in ("Sam", "Score", "score", "thief", "KRT<"):
            self.assertNotIn(word, report)
        table = archive.read("timeline.csv").decode("utf-8-sig")
        rows = list(csv.DictReader(io.StringIO(table)))
        self.assertEqual(len(rows), 3)
        self.assertEqual({r["plate"] for r in rows}, {"", "'=KRT<4182"})
        self.assertTrue(rows[0]["time first given"])

        named = self.base / "named.zip"
        incidents_export.write(self.store, self.rows()[0], named, names=True)
        self.assertIn("Sam", zipfile.ZipFile(named).read("report.html").decode())

    def test_only_other_usb_sticks_are_offered(self):
        def disk(path, tran, mounts, **more):
            part = {"path": f"{path}1", "tran": None, "fstype": "vfat", "label": "A"}
            part |= {"size": "8G", "ro": False, "mountpoints": mounts} | more
            whole = {"path": path, "tran": tran, "mountpoints": [None]}
            return whole | {"children": [part]}

        found = [
            disk("/dev/sda", "sata", [None]),
            disk("/dev/sdb", "usb", ["/"]),
            disk("/dev/sdc", "usb", [None]),
            disk("/dev/sdd", "usb", [None], fstype="crypto_LUKS"),
        ]
        answer = mock.Mock(stdout=json.dumps({"blockdevices": found}))
        with mock.patch.object(subprocess, "run", return_value=answer):
            offered = incidents_export.drives()
            self.assertEqual([d["path"] for d in offered], ["/dev/sdc1"])
            with self.assertRaises(ValueError):
                incidents_export.copy_to_drive(self.store, 1, "/dev/sdb1", False)


class DamageTest(Case):
    """Power cuts and full drives must not stop the incidents for good."""

    def test_a_failed_change_is_undone_and_the_next_one_works(self):
        self.store.add([signal("a")], NIGHT)
        for change in (
            lambda: self.store.rate_all(NIGHT),
            lambda: self.store.add([signal("b", start=NIGHT + 60)], NIGHT + 60),
        ):
            full = sqlite3.OperationalError("database or disk is full")
            with mock.patch.object(Store, "_rate", side_effect=full):
                with self.assertRaises(sqlite3.OperationalError):
                    change()
            self.assertFalse(self.store.database.in_transaction)
        self.store.delete_old(NIGHT, 7)
        self.store.add([signal("b", start=NIGHT + 60)], NIGHT + 60)
        self.assertEqual(len(self.rows()), 1)

    def test_sqlite_may_have_undone_it_already(self):
        with self.assertRaisesRegex(sqlite3.OperationalError, "full"):
            with self.store.changing():
                self.store.database.execute("ROLLBACK")
                raise sqlite3.OperationalError("database or disk is full")

    def test_spoiled_lines_in_the_list_of_clips_are_skipped(self):
        good = {"clip": "1-2+0.mp4", "recorded_end": 5}
        lines = [b"null", b"\0\0\xff", b"{}", json.dumps(good).encode(), b'{"cl']
        (self.base / "playback.jsonl").write_bytes(b"\n".join(lines))
        self.assertEqual(incidents_sources.read_clips(self.base, 0), [good])

    def test_a_damaged_file_counts_as_missing(self):
        for content in (b"", b"\0" * 20, b"\xff\xfe"):
            path = self.base / "damaged.json"
            path.write_bytes(content)
            with self.assertLogs(files.logger, "WARNING"):
                self.assertEqual(files.read_json(path, []), [])


if __name__ == "__main__":
    unittest.main()
