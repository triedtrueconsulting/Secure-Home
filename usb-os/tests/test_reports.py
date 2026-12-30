import csv
import io
import zipfile

from secure_home import copies, files, incidents, incidents_view, reports

from test_incidents import NIGHT, Case, signal


class ReportsTest(Case):
    def setUp(self):
        super().setUp()
        self.patch(copies, "REPORTS", self.base / "reports")
        self.patch(copies, "CONNECTION", self.base / "copies.json")
        files.write_json(copies.CONNECTION, {"host": "nas", "since": 1})
        self.reporter = reports.Reporter(self.store)
        self.clock = 0.0

    def look(self, now=NIGHT + 7200):
        self.clock += reports.LOOK_SECONDS
        self.reporter.look(now, self.clock)
        return sorted(copies.REPORTS.glob("*"))

    def test_waits_for_the_end_and_writes_it_once(self):
        vehicle = {"plate": "KRT4182", "color": "red"}
        self.store.add(
            [signal("a"), signal("b", "vehicle", NIGHT + 60, data=vehicle)], NIGHT + 90
        )
        self.assertEqual(self.look(NIGHT + 120), [])
        made = self.look()
        self.assertEqual(len(made), 1)
        self.assertEqual(made[0].stat().st_mode & 0o777, 0o640)
        self.assertRegex(made[0].name, copies.REPORT_NAME)
        table = zipfile.ZipFile(made[0]).read("timeline.csv").decode("utf-8-sig")
        plates = [row["plate"] for row in csv.DictReader(io.StringIO(table))]
        self.assertEqual(plates, ["", "KRT4182"])
        before = made[0].stat().st_ino
        self.assertEqual(self.look()[0].stat().st_ino, before)

    def test_a_note_makes_a_new_version_and_the_old_one_goes(self):
        self.store.add([signal("a")], NIGHT + 90)
        first = self.look()
        incidents_view.act("save", {"id": 1, "name": "Fence cut", "note": "Two men"})
        second = self.look()
        self.assertEqual(len(second), 1)
        self.assertNotEqual(first, second)
        page = zipfile.ZipFile(second[0]).read("report.html").decode()
        self.assertIn("Two men", page)

    def test_nothing_for_movement_by_itself_or_known_people(self):
        noon = NIGHT - 12 * 3600
        self.store.add([signal("cow", "motion", noon)], noon + 90)
        self.store.add([signal("sam", start=noon + 7200, known="Sam")], noon + 7300)
        self.assertEqual(self.look(), [])

    def test_names_and_the_clips_themselves_are_left_out(self):
        self.add_clip("pen", "c.mp4", NIGHT, NIGHT + 30, None)
        joiner = incidents.Joiner(self.store)
        joiner.look(NIGHT + 60)
        self.store.add([signal("sam", start=NIGHT + 20, known="Sam")], NIGHT + 90)
        incidents_view.act("save", {"id": 1})
        incidents.Keeper(self.store, joiner.frigate).keep(NIGHT + 100)
        archive = zipfile.ZipFile(self.look()[0])
        page = archive.read("report.html").decode()
        self.assertIn("c.mp4 is not included: it is among the camera clips", page)
        self.assertNotIn("Sam", page)
        self.assertFalse([n for n in archive.namelist() if n.endswith(".mp4")])

    def test_deleted_incidents_and_no_truenas(self):
        self.store.add([signal("a")], NIGHT + 90)
        self.assertEqual(len(self.look()), 1)
        self.store.delete_old(NIGHT + 30 * 86400, 7)
        self.assertEqual(self.look(), [])
        copies.CONNECTION.unlink()
        self.store.add([signal("b", start=NIGHT + 90000)], NIGHT + 90090)
        self.assertEqual(self.look(NIGHT + 100000), [])

    def test_the_copier_understands_the_names(self):
        self.store.add([signal("a")], NIGHT + 90)
        self.look()
        source = copies.BridgeClips()
        [found] = source.ids()
        self.assertTrue(source.is_report(found))
        clip = source.find(found)
        self.assertEqual((clip.camera, clip.report), ("incident-1", True))
        self.assertEqual((clip.start, clip.end), (int(NIGHT), int(NIGHT + 20)))
