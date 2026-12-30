import json
import time
import unittest
import urllib.error
from unittest import mock

from secure_home import cases, incidents, incidents_export, incidents_view
from secure_home.incidents_profile import rows, suggestion
from tests.test_incidents import MINUTE, NIGHT, Case, signal

NOW = NIGHT + 3600


def told(*signals, names=True):
    return {row["what"]: row["text"] for row in rows(list(signals), names, NOW)}


class RowsTest(unittest.TestCase):
    def test_every_sensor_comes_together(self):
        found = told(
            signal("a", place="Gate"),
            signal("b", start=NIGHT + 5 * MINUTE, camera="yard", place="Yard"),
            signal(
                "c",
                "vehicle",
                place="Gate",
                data={"plate": "KRT 4182", "color": "white", "trailer": "livestock"},
            ),
            signal(
                "d",
                "device",
                NIGHT - MINUTE,
                NIGHT + MINUTE,
                data={"distance": "near", "count": 3, "notes": ["Came closer"]},
            ),
            signal("e", known="Sam"),
            signal("f", "device", known="Sam"),
        )
        self.assertIn("Unknown person at Gate and Yard", found["People"])
        self.assertIn("one person or different people", found["People"])
        self.assertEqual(
            found["Vehicles"],
            "White with a livestock trailer, plate KRT 4182, at Gate.",
        )
        devices = found["Phones and devices"]
        for part in ("close by", "Up to 3 signals", "doesn't prove", "Came closer."):
            self.assertIn(part, devices)
        self.assertEqual(
            found["Known to you"],
            "Sam: face or name on camera and phone or tag nearby.",
        )
        self.assertEqual(found["Order of places"], "Gate, then Yard.")

    def test_names_are_left_out_when_asked(self):
        heard = signal("a", "device", data={"enrolled": ["Luis"]})
        found = told(signal("b", known="Sam"), heard, names=False)
        self.assertEqual(found["Known to you"], "2 known to the owner were there too.")
        self.assertNotIn("Luis", json.dumps(found))

    def test_little_is_claimed_when_little_was_noticed(self):
        self.assertEqual(told(), {})
        self.assertEqual(
            told(signal("a", "motion", place="Gate")),
            {"Other signs": "Movement at Gate, nobody recognized in it."},
        )
        apart = signal("d", "device", NIGHT + 20 * MINUTE)
        found = told(signal("a"), apart)
        self.assertNotIn("Heard while", found["Phones and devices"])

    def test_a_case_starts_with_the_plate(self):
        seen = signal("c", "vehicle", data={"plate": "KRT4182", "color": "red"})
        self.assertEqual(
            suggestion([signal("a"), seen]),
            {"kind": "vehicle", "plate": "KRT4182", "look": "Red"},
        )
        self.assertEqual(suggestion([signal("a")])["kind"], "person")


class CaseFileTest(Case):
    def setUp(self):
        super().setUp()
        self.patch(incidents_export, "drives", lambda: [])
        self.settings(mode="full")
        self.now = time.time()

    def visit(self, key, hours_ago, plate="KRT 4182"):
        start = self.now - hours_ago * 3600
        data = {"event": key, "snapshot": True}
        heard = signal(f"d{key}", "device", start, data={"distance": "near"})
        heard.source = "bluetooth"
        self.store.add(
            [
                signal(f"p{key}", start=start, data=data),
                signal(
                    f"v{key}",
                    "vehicle",
                    start,
                    data={"plate": plate, "event": f"9{key}"},
                ),
                heard,
            ],
            self.now,
        )

    def test_a_plate_suggests_a_case_and_only_the_owner_adds_it(self):
        self.visit("1", 50)
        self.visit("2", 5, plate="KRT4182")
        self.visit("3", 1, plate="FHD2207")
        first, second, third = [row["id"] for row in self.rows()]
        self.assertEqual(
            [one["matches"] for one in cases.view()["visits"]], [[], [], []]
        )
        cases.act("open", {"kind": "person", "name": "Gate", "incidents": [first]})
        page = cases.view()
        (case,) = page["cases"]
        self.assertEqual(case["suggested"], {second: "KRT4182"})
        self.assertEqual([one["id"] for one in case["incidents"]], [first])
        self.assertIn(
            "Vehicles", [row["what"] for row in case["incidents"][0]["profile"]]
        )
        self.assertEqual([one["id"] for one in page["visits"]], [third, second])
        self.assertEqual(page["visits"][0]["matches"], [])
        self.assertEqual(page["visits"][1]["matches"][0]["id"], case["id"])
        cases.act("close", {"id": case["id"], "closed": True})
        self.assertEqual(cases.view()["visits"][1]["matches"], [])
        cases.act("link", {"id": case["id"], "incident": second})
        self.assertEqual(cases.view()["cases"][0]["suggested"], {})

    def test_the_face_of_an_unknown_person_stays_with_the_visit(self):
        self.visit("1", 5)
        incident = self.rows()[0]["id"]
        page = incidents_view.detail(incident)
        self.assertTrue(page["pictures"][0]["picture"].endswith("/events/1/face.webp"))
        self.assertEqual(page["start"], self.rows()[0]["start"])
        incidents_view.act("save", {"id": incident, "name": "", "note": ""})

        def answer(origin):
            if "face" in origin or "91" in origin:
                raise urllib.error.HTTPError(origin, 404, "Not found", None, None)
            return mock.mock_open(read_data=b"picture")()

        frigate = mock.Mock(open=answer)
        keeper = incidents.Keeper(self.store, frigate)
        keeper.keep(self.now)
        # Nobody showed a face, which is normal and not a missing file.
        self.assertEqual(incidents_view.detail(incident)["files"]["missing"], 0)
        self.assertEqual(incidents_view.detail(incident)["files"]["waiting"], 0)

        self.store.database.execute("UPDATE evidence SET tries = 0, problem = NULL")
        frigate.open = lambda origin: mock.mock_open(read_data=b"picture")()
        keeper.keep(self.now)
        face = incidents.folder_of(incident) / "pen-1-face.webp"
        self.assertTrue(face.exists())
        found = incidents_view.detail(incident)["pictures"][0]["picture"]
        self.assertEqual(incidents_view.file(found), face)
        incidents_view.act("release", {"id": incident})
        keeper.keep(self.now)
        self.assertFalse(face.exists())

    def test_the_face_of_a_known_person_is_not_kept(self):
        known = signal("a", known="Sam", data={"event": "1", "snapshot": True})
        self.assertEqual(incidents.wanted_files([known]), {})


if __name__ == "__main__":
    unittest.main()
