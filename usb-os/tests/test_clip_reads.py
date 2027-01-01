"""What the reader on a TrueNAS left behind, and what becomes of it."""

import json
import time
import urllib.error
from unittest import mock

from secure_home import clip_reads, files, incidents, incidents_sources, plates, reader
from secure_home.incidents import Joiner
from tests.test_incidents import Case

CLIP = "1700000000-1700000030+0.mp4"
NUMBER = "1700000005.000000-abc123"


def event(**more):
    data = {"type": "object", "clip": CLIP} | more.pop("data", {})
    return {
        "id": NUMBER,
        "label": "car",
        "sub_label": None,
        "start_time": 1700000005.0,
        "end_time": 1700000012.0,
        "has_snapshot": True,
        "data": data,
    } | more


PLATE = {"recognized_license_plate": "KRT4182", "recognized_license_plate_score": 0.97}


class ClipReadsTest(Case):
    def setUp(self):
        super().setUp()
        reads = self.base / "reads"
        (reads / "done/gate").mkdir(parents=True)
        (reads / "pictures").mkdir()
        self.patch(files, "READS", reads)
        self.patch(files, "NAS", self.base / "nas.json")
        self.patch(files, "NAS_RUNS", self.base / "nas-runs")
        files.NAS.write_text("{}")
        self.tell()

    def tell(self, **more):
        told = {"state": "reading", "at": time.time(), "waiting": 0} | more
        (files.READS / "state.json").write_text(json.dumps(told))

    def leave(self, *events, name=CLIP):
        path = files.READS / "done/gate" / name.replace(".mp4", ".json")
        path.write_text(json.dumps({"events": events}))

    def events(self, **query):
        return clip_reads.ClipReads().events(1699990000, **query)

    def test_a_plate_gets_into_the_log_and_an_incident(self):
        self.leave(event(data=PLATE))
        self.add_clip("gate", CLIP, 1700000000, 1700000030, None)
        joiner = Joiner(self.store)
        self.assertIsInstance(joiner.frigate, clip_reads.ClipReads)
        joiner.look(1700000060.0)
        self.assertEqual(self.store.get("frigate"), "running")
        row = self.store.database.execute("SELECT * FROM sightings").fetchone()
        self.assertEqual((row["reading"], row["clip"]), ("KRT4182", CLIP))
        # The clip was never played to Frigate, and the time is right as it is.
        self.assertEqual(row["start"], 1700000005.0)
        self.assertIsNone(row["correction"])
        self.assertEqual(len(self.rows()), 1)
        (files.READS / "pictures" / f"{NUMBER}.jpg").write_bytes(b"car")
        (files.READS / "pictures" / f"{NUMBER}-plate.jpg").write_bytes(b"plate")
        plates.keep_photos(self.store, joiner.frigate, 1700000060.0)
        kept = {path.name for path in plates.photo_folder().iterdir()}
        self.assertEqual(kept, {f"{NUMBER}.jpg", f"{NUMBER}-plate.jpg"})

    def test_a_computer_without_a_reader_does_not_wait_for_one(self):
        (files.READS / "state.json").unlink()
        self.leave(event())
        Joiner(self.store).look(1700000060.0)
        self.assertEqual(self.store.get("frigate"), "not used")
        self.assertFalse(files.reads_plates(files.load_settings()))

    def test_only_uses_what_fits(self):
        for wrong in (
            event(id="../../etc/passwd"),
            event(label="<script>"),
            event(start_time="soon"),
            event(data={"clip": "../x.mp4"}),
            event(end_time=5),
            {"id": NUMBER},
            "text",
            None,
        ):
            with self.subTest(wrong):
                self.leave(wrong, event())
                self.assertEqual(len(self.events()), 1)
        self.leave(event(data=PLATE | {"recognized_license_plate": "<b>"}))
        self.assertNotIn("recognized_license_plate", self.events()[0]["data"])
        for text in ("", "[]", "{", '{"events": 5}'):
            with self.subTest(text):
                (files.READS / "done/gate/1700000000-1700000030+0.json").write_text(
                    text
                )
                self.assertEqual(self.events(), [])

    def test_lists_by_time_and_label(self):
        old = "1600000000-1600000030+0.mp4"
        self.leave(event(), name=old)
        self.assertEqual(self.events(), [])
        self.leave(event(), event(label="cow"))
        self.assertEqual(len(self.events()), 2)
        self.assertEqual([e["label"] for e in self.events(labels="cow,dog")], ["cow"])

    def test_gives_out_pictures_and_nothing_else(self):
        (files.READS / "pictures" / f"{NUMBER}-face.webp").write_bytes(b"face")
        found, kind = reader.picture(f"/frigate/api/events/{NUMBER}/face.webp")
        with found:
            self.assertEqual((found.read(), kind), (b"face", "image/webp"))
        self.assertIsNone(
            reader.picture(f"/frigate/api/events/{NUMBER}/thumbnail.webp")
        )
        for path in ("events/../state.json", "state.json", f"events/{NUMBER}/x.jpg"):
            with self.subTest(path), self.assertRaises(urllib.error.HTTPError):
                clip_reads.ClipReads().open(path)

    def test_says_how_the_reader_is_doing(self):
        self.tell(waiting=3)
        self.assertEqual(clip_reads.state(), {"state": "reading", "waiting": 3})
        self.tell(at=time.time() - 7200)
        self.assertEqual(clip_reads.state()["state"], "stopped")
        self.tell(at="x")
        self.assertIsNone(clip_reads.state())

    def test_with_frigate_on_another_computer_that_one_is_asked(self):
        files.write_json(files.SETTINGS, {"mode": "lite", "server": "192.168.1.9:8971"})
        joiner = Joiner(self.store)
        self.assertIs(type(joiner.frigate), incidents_sources.Frigate)
        with mock.patch.object(incidents.sources.Frigate, "events", return_value=[]):
            joiner.look(1700000060.0)
        self.assertEqual(self.store.get("frigate"), "running")
