import io
import time
import urllib.error
import urllib.parse
from email.message import Message
from unittest import mock

from secure_home import cases, incidents, incidents_view, plates, plates_view
from secure_home.incidents_store import Store
from tests.test_incidents import Case, signal

HOUR = 3600
DAY = 24 * HOUR


class Answer(io.BytesIO):
    def __init__(self, data, kind="image/jpeg"):
        super().__init__(data)
        self.headers = Message()
        self.headers["Content-Type"] = kind


class PlatesTest(Case):
    def setUp(self):
        super().setUp()
        self.now = time.time()
        self.settings(mode="full")
        self.number = 0

    def seen(self, plate, hours_ago=1.0, **more):
        """One vehicle, handled the way the service does it."""
        self.number += 1
        event = f"{1700000000 + self.number}.5-abc{self.number}"
        known = more.pop("known", None)
        data = {"plate": plate, "event": event, "color": "white", "video": True}
        start = self.now - hours_ago * HOUR
        found = signal(
            f"frigate:{event}",
            "vehicle",
            start,
            camera="gate",
            known=known,
            data=data | more,
        )
        self.arrive(found)
        return event

    def arrive(self, *found):
        plates.remember(self.store, found)
        self.store.add(plates.Names(self.store).apply(found), self.now)

    def page(self, plate):
        return plates_view.detail(plate)

    def pages(self):
        return {one["plate"]: one for one in plates_view.view()["plates"]}

    def test_a_page_gathers_the_visits_of_one_plate(self):
        self.seen("KRT 4182", 60)
        self.seen("KRT-4182", 59)  # the same visit
        self.seen("KRT4182", 2, color="silver")
        self.seen("FHD2207", 1)
        page = self.page("KRT4182")
        self.assertEqual((page["visits"], page["seen"]), (2, 3))
        self.assertEqual(page["looks"]["color"], "white")
        self.assertEqual(len(page["incidents"]), 3)
        self.assertEqual(set(self.pages()), {"KRT4182", "FHD2207"})
        self.assertIsNone(self.page("NOBODY1"))

    def test_a_known_vehicle_no_longer_raises_incidents(self):
        self.seen("KRT4182", 30)
        with self.assertRaises(ValueError):
            plates_view.act("save", {"plate": "KRT4182", "known": True})
        plates_view.act(
            "save", {"plate": "krt 4182", "name": "Feed delivery", "known": True}
        )
        self.assertEqual(self.rows(), [])
        self.assertTrue(self.pages()["KRT4182"]["known"])
        self.seen("KRT4182", 1)
        self.assertEqual(self.rows(), [])
        self.assertEqual({s.known for s in self.store.vehicles()}, {"Feed delivery"})
        plates_view.act("save", {"plate": "KRT4182", "name": "Feed delivery"})
        self.assertEqual(len(self.rows()), 2)
        self.assertEqual({s.known for s in self.store.vehicles()}, {None})

    def test_a_name_from_frigate_stays_when_the_page_is_cleared(self):
        self.seen("KRT4182", known="Luis")
        plates_view.act(
            "save", {"plate": "KRT4182", "name": "Luis Work", "known": True}
        )
        self.assertEqual(self.store.vehicles()[0].known, "Luis Work")
        plates_view.act("save", {"plate": "KRT4182"})
        self.assertEqual(self.store.vehicles()[0].known, "Luis")
        self.assertEqual(self.pages()["KRT4182"]["name"], "Luis")

    def test_misread_plates_are_offered_joined_and_separated(self):
        self.seen("KRT4182", 60)
        self.seen("KRT4I82", 3)
        self.seen("FHD2207", 2)
        self.assertEqual(
            [one["plate"] for one in self.page("KRT4182")["alike"]], ["KRT4I82"]
        )
        plates_view.act(
            "save", {"plate": "KRT4I82", "name": "White truck", "note": "Dent"}
        )
        plates_view.act("join", {"plate": "KRT4I82", "into": "KRT4182"})
        page = self.page("KRT4I82")  # the old address leads to the page
        self.assertEqual((page["plate"], page["visits"]), ("KRT4182", 2))
        self.assertEqual((page["name"], page["note"]), ("White truck", "Dent"))
        self.assertEqual(page["joined"], ["KRT4I82"])
        self.assertEqual(page["alike"], [])
        # A later reading with the same mistake goes to the right page by itself.
        self.seen("KRT 4I82", 0.5)
        self.assertEqual(self.page("KRT4182")["seen"], 3)
        self.assertEqual(self.store.vehicles()[-1].data["plate"], "KRT4182")
        plates_view.act("separate", {"reading": "KRT4I82"})
        self.assertEqual(self.page("KRT4182")["seen"], 1)
        self.assertEqual(self.page("KRT4I82")["seen"], 2)
        plates_view.act("apart", {"plate": "KRT4182", "other": "KRT4I82"})
        self.assertEqual(self.page("KRT4182")["alike"], [])

    def test_joining_twice_and_back_again_never_goes_in_circles(self):
        for plate in ("AAA1111", "BBB2222", "CCC3333"):
            self.seen(plate)
        plates_view.act("join", {"plate": "AAA1111", "into": "BBB2222"})
        plates_view.act("join", {"plate": "BBB2222", "into": "CCC3333"})
        self.assertEqual(self.page("AAA1111")["seen"], 3)
        with self.assertRaises(ValueError):
            plates_view.act("join", {"plate": "CCC3333", "into": "AAA1111"})
        plates_view.act("separate", {"reading": "BBB2222"})
        self.assertEqual(self.page("BBB2222")["seen"], 1)

    def test_one_visit_can_be_corrected_and_put_back(self):
        event = self.seen("KRT4I82", 3)
        plates_view.act("correct", {"event": event, "corrected": "KRT 4182"})
        self.assertEqual(set(self.pages()), {"KRT4182"})
        (found,) = self.store.vehicles()
        self.assertEqual(
            (found.data["plate"], found.data["read"]), ("KRT4182", "KRT4I82")
        )
        plates_view.act("correct", {"event": event, "corrected": ""})
        self.assertEqual(set(self.pages()), {"KRT4I82"})
        self.assertNotIn("read", self.store.vehicles()[0].data)
        with self.assertRaises(ValueError):
            plates_view.act("correct", {"event": "gone", "corrected": "KRT4182"})

    def test_a_joined_reading_counts_for_an_open_case(self):
        cases.act("open", {"kind": "vehicle", "name": "Truck", "plate": "KRT4182"})
        plates_view.act("save", {"plate": "KRT4182", "name": "Truck"})
        plates_view.act("join", {"plate": "KRT4I82", "into": "KRT4182"})
        self.seen("KRT4I82", 0.1)
        self.assertEqual(self.rows()[0]["level"], "high")
        (case,) = self.page("KRT4182")["cases"]
        self.assertTrue(case["watched"])
        self.assertEqual(self.pages()["KRT4182"]["case"], case["id"])

    def test_visits_expire_except_in_a_kept_incident(self):
        old, kept = self.seen("KRT4182", 24 * 100), self.seen("FHD2207", 24 * 101)
        new = self.seen("KRT4182", 24)
        row = self.store.database.execute(
            "SELECT incident FROM signals WHERE key = ?", (f"frigate:{kept}",)
        ).fetchone()
        incidents_view.act("save", {"id": row["incident"], "name": "", "note": ""})
        folder = plates.photo_folder()
        folder.mkdir()
        for event in (old, kept, new):
            (folder / f"{event}.jpg").write_bytes(b"x")
            (folder / f"{event}-plate.jpg").write_bytes(b"x")
        plates.tidy(self.store, self.now, incidents.stores.settings())
        left = {
            row["event"]
            for row in self.store.database.execute("SELECT * FROM sightings")
        }
        self.assertEqual(left, {kept, new})
        self.assertEqual(len(list(folder.iterdir())), 4)

    def test_the_owner_chooses_how_long_visits_stay(self):
        for wrong in (0, 731, 30.5, "30", True):
            with self.assertRaises(ValueError):
                plates_view.act("settings", {"keep_days": wrong})
        with mock.patch("secure_home.files.shutil.chown"):
            plates_view.act("settings", {"keep_days": 30})
            incidents_view.act("settings", {"keep_days": 5})
        self.assertEqual(plates_view.view()["keep_days"], 30)

    def test_a_deleted_page_does_not_come_back(self):
        event = self.seen("KRT4182", 3)
        found = self.store.vehicles()
        plates_view.act("save", {"plate": "KRT4182", "name": "Truck", "note": "x"})
        plates_view.act("delete", {"plate": "KRT4182"})
        self.arrive(*found)  # Frigate still has it
        self.assertEqual(self.pages(), {})
        self.assertIsNone(self.page("KRT4182"))
        with self.assertRaises(ValueError):
            plates_view.act("correct", {"event": event, "corrected": "KRT4182"})
        self.assertEqual(len(self.rows()), 1)  # the incident keeps its own record

    def frigate(self, events=(), images=()):
        def opened(path, **query):
            self.asked.append((path, query))
            if path == "events":
                return Answer(incidents.json.dumps(list(events)).encode())
            for part, data in dict(images).items():
                if path.endswith(part):
                    return Answer(data)
            raise urllib.error.HTTPError(path, 404, "Not found", Message(), None)

        self.asked = []
        frigate = incidents.sources.Frigate()
        frigate.open = opened
        return frigate

    def test_visits_from_before_are_read_once(self):
        start = self.now - 40 * DAY
        event = {
            "id": f"{start}-old1",
            "camera": "gate",
            "label": "car",
            "start_time": start,
            "end_time": start + 9,
            "has_clip": True,
            "has_snapshot": True,
            "data": {
                "recognized_license_plate": "KRT 4182",
                "recognized_license_plate_score": 0.97,
                "vehicle": {"color": "white", "make": "unknown"},
            },
        }
        chosen = incidents.stores.settings()
        frigate = self.frigate([event])
        plates.read_past(self.store, frigate, chosen, self.now)
        page = self.page("KRT4182")
        self.assertEqual(page["sightings"][0]["score"], 0.97)
        self.assertEqual(page["looks"]["color"], "white")
        self.assertIsNone(page["looks"]["make"])
        self.assertEqual(self.rows(), [])  # too old for an incident
        self.assertIn("car", self.asked[0][1]["labels"])
        plates.read_past(self.store, frigate, chosen, self.now)
        self.assertEqual(len(self.asked), 1)

    def test_a_failed_first_reading_is_tried_again(self):
        frigate = self.frigate()
        frigate.open = mock.Mock(side_effect=OSError("no answer"))
        with self.assertRaises(OSError):
            plates.read_past(self.store, frigate, incidents.stores.settings(), self.now)
        self.assertIsNone(self.store.get("plates_read"))

    def test_photos_are_kept_and_shown(self):
        event = self.seen("KRT4182", 3)
        images = {"snapshot.jpg": b"car", "plate.jpg": b"close"}
        plates.keep_photos(self.store, self.frigate(images=images), self.now)
        (visit,) = self.page("KRT4182")["sightings"]
        self.assertEqual(visit["picture"], f"/plates/{event}.jpg")
        self.assertEqual(plates_view.file(visit["close"]).read_bytes(), b"close")
        self.assertIsNone(plates_view.file("/plates/../incidents.db"))
        frigate = self.frigate(images=images)
        plates.keep_photos(self.store, frigate, self.now)
        self.assertEqual(self.asked, [])

    def test_a_missing_photo_is_not_asked_for_forever(self):
        self.seen("KRT4182", 3)
        frigate = self.frigate()
        for days in range(20):
            plates.keep_photos(self.store, frigate, self.now + days * DAY)
        pictures = [path for path, _ in self.asked if path.endswith("snapshot.jpg")]
        self.assertEqual(len(pictures), plates.MAX_PHOTO_TRIES)

    def test_an_older_database_gets_the_new_tables(self):
        self.store.database.executescript(
            "DROP TABLE sightings; DROP TABLE plates; DROP TABLE plate_readings;"
        )
        with Store():
            self.assertEqual(plates_view.view()["plates"], [])

    def test_which_readings_look_alike(self):
        for one, other in (("KRT4182", "KRT4I82"), ("AB0123", "ABO123")):
            self.assertTrue(plates_view.nearly(one, other))
        self.assertTrue(plates_view.nearly("KRT4182", "RT4182"))
        self.assertTrue(plates_view.nearly("KRT4182", "KRT4187"))
        for one, other in (("KRT4182", "FHD2207"), ("KRT4182", "KRT4977")):
            self.assertFalse(plates_view.nearly(one, other))
        self.assertFalse(plates_view.nearly("AB1", "AB2"))
