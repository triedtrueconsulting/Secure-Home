import subprocess
import time
import unittest
import zipfile
from contextlib import nullcontext
from datetime import date, timedelta
from unittest import mock

from secure_home import cases, incidents, incidents_export, incidents_view
from tests.test_incidents import Case, signal

HOUR = 3600


class CasesTest(Case):
    def setUp(self):
        super().setUp()
        self.patch(incidents_export, "drives", lambda: [])
        self.now = time.time()
        self.settings(mode="full")

    def truck(self, key, hours_ago, plate="KRT 4182", **more):
        start = self.now - hours_ago * HOUR
        data = {"plate": plate, "event": key, "color": "white", "type": "pickup"}
        self.store.add(
            [signal(key, "vehicle", start, camera="gate", data=data, **more)], self.now
        )

    def start(self, **more):
        cases.act("open", {"kind": "vehicle", "name": "White truck"} | more)
        return cases.view()["cases"][0]

    def test_an_unfamiliar_plate_that_comes_back_is_listed(self):
        self.truck("a", 50)
        self.truck("b", 49)  # still the same visit
        self.assertEqual(cases.view()["repeats"], [])
        self.truck("c", 2, plate="KRT4182")
        self.truck("d", 60, plate="FHD2207", known="Luis")
        self.truck("e", 1, plate="FHD2207", known="Luis")
        (found,) = cases.view()["repeats"]
        self.assertEqual((len(found["visits"]), found["looks"]), (2, "white pickup"))
        self.assertIsNone(found["case"])
        reasons = [row["reasons"] for row in self.rows()]
        self.assertIn("was here before", reasons[2])
        self.assertNotIn("was here before", reasons[0] + reasons[1])

    def test_a_plate_in_an_open_case_raises_an_urgent_alert(self):
        case = self.start(plate="krt-4182")
        self.assertEqual(case["plate"], "KRT-4182")
        self.truck("a", 0.1)
        joiner = incidents.Joiner(self.store)
        row = self.rows()[0]
        self.assertEqual(row["level"], "high")
        joiner.alert(row["id"], self.now)
        self.assertTrue(incidents.alerts.send.call_args.kwargs["urgent"])
        cases.act("close", {"id": case["id"], "closed": True})
        self.assertNotIn("in your case", self.rows()[0]["reasons"])

    def test_a_case_keeps_its_incidents_until_it_is_deleted(self):
        self.truck("a", 30)
        self.truck("b", 3)
        first, second = [row["id"] for row in self.rows()]
        incidents_view.act("save", {"id": first, "name": "Mine", "note": ""})
        case = self.start(incidents=[first, second])
        self.assertEqual([i["id"] for i in case["incidents"]], [second, first])
        other = self.start(name="Other")
        cases.act("link", {"id": other["id"], "incident": second})
        with self.assertRaises(ValueError):
            incidents_view.act("release", {"id": second})
        cases.act("delete", {"id": case["id"]})
        self.assertEqual([row["saved"] for row in self.rows()], [1, 1])
        cases.act("unlink", {"id": other["id"], "incident": second})
        # The owner kept the first one, and only the cases kept the second.
        self.assertEqual([row["saved"] for row in self.rows()], [1, 0])

    def test_entries_are_checked(self):
        for wrong in ({"name": " "}, {"kind": "x"}, {"look": "x" * 501}):
            with self.assertRaises(ValueError):
                self.start(**wrong)
        with self.assertRaises(ValueError):
            self.start(incidents=[99])
        self.assertEqual(cases.view()["cases"], [])  # nothing half made is left
        case = self.start()
        for day in ("", "2020-01-01"):
            with self.assertRaises(ValueError):
                cases.act("save", {"id": case["id"], "name": "A", "review": day})
        later = str(date.today() + timedelta(days=9))
        cases.act("save", {"id": case["id"], "name": "A", "review": later})
        self.assertFalse(cases.view()["cases"][0]["review_due"])
        self.store.database.execute("UPDATE cases SET review = 1")
        self.assertTrue(cases.view()["cases"][0]["review_due"])

    def test_the_police_copy_holds_every_incident_and_says_who_linked_them(self):
        self.truck("a", 30)
        case = self.start(note="<b>Came twice</b>", incidents=[self.rows()[0]["id"]])
        stick = self.base / "stick"
        stick.mkdir()
        done = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        drive = {"path": "/dev/sdx1", "kind": "vfat", "name": "Stick"}
        with (
            mock.patch.object(incidents_export, "drives", lambda: [drive]),
            mock.patch.object(incidents_export.subprocess, "run", return_value=done),
            mock.patch.object(
                incidents_export.tempfile,
                "TemporaryDirectory",
                lambda: nullcontext(str(stick)),
            ),
        ):
            cases.act("copy", {"id": case["id"], "drive": "/dev/sdx1"})
        (folder,) = stick.iterdir()
        page = (folder / "case.html").read_text()
        self.assertIn("&lt;b&gt;Came twice", page)
        self.assertIn("The owner of the land put these incidents together", page)
        self.assertEqual(len(list(folder.glob("*.zip"))), 1)

    def test_a_truenas_hands_the_police_copy_to_the_browser(self):
        self.truck("a", 30)
        incident = self.rows()[0]["id"]
        case = self.start(incidents=[incident])
        drives = mock.patch.object(incidents_export.files, "on_nas", lambda: True)
        drives.start()
        self.addCleanup(drives.stop)
        for kind, number, inside in (
            ("incident", incident, "report.html"),
            ("case", case["id"], "case.html"),
        ):
            with incidents_export.packed(self.store, kind, number, False) as path:
                with zipfile.ZipFile(path) as archive:
                    self.assertIn(inside, archive.namelist())
                    self.assertIsNone(archive.testzip())
            self.assertFalse(path.parent.exists())
        for kind in ("incident", "case"):
            with self.assertRaises(ValueError):
                with incidents_export.packed(self.store, kind, 999, False):
                    pass
        with self.assertRaises(ValueError):  # only the browser can take it
            cases.act("copy", {"id": case["id"], "drive": "download"})


if __name__ == "__main__":
    unittest.main()
