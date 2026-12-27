import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from secure_home import files, watch


class WatchTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        places = {
            "DATA": base,
            "SETTINGS": base / "settings.json",
            "TAPO_CONFIG": base / "tapo.yml",
            "CLIPS": base / "clips",
            "WIFI_LOG": base / "log.json",
            "WIFI_NOW": base / "wifi.json",
            "WIFI_EVENTS": base / "events.json",
        }
        for name, path in places.items():
            self.patch(mock.patch.object(files, name, path))
        self.patch(mock.patch.object(watch, "bluetooth_view", None))

    def patch(self, patch):
        self.addCleanup(patch.stop)
        return patch.start()

    def frigate(self, answers):
        return self.patch(
            mock.patch.object(
                watch,
                "ask_frigate",
                side_effect=lambda path, *_, **__: answers.get(path),
            )
        )

    def add_clip(self, camera, start):
        folder = files.CLIPS / camera / "played"
        folder.mkdir(parents=True, exist_ok=True)
        clip = folder / f"{start}-{start + 10}.mp4"
        clip.write_bytes(b"video")
        return clip

    def test_animals_do_not_count_as_visits(self):
        tracked = {"objects": {"track": ["person", "cow", "car", "horse"]}}
        ask = self.frigate({"events": []})
        watch.visits({"cameras": {"barn": tracked, "pen": {}}}, 0, 30)
        self.assertEqual(
            ask.call_args.kwargs["labels"], "car,motion,person,unknown_device"
        )
        watch.visits({}, 0, 30)
        self.assertEqual(ask.call_args.kwargs["labels"], "all")

    def test_lite_mode_mixes_clips_and_wifi_visits(self):
        now = int(time.time())
        files.TAPO_CONFIG.write_text("cameras: {barn: {host: x}, pen: {host: y}}")
        self.add_clip("barn", now - 100)
        self.add_clip("barn", now - 3 * 86400)
        visit = {"start": now - 50, "end": now, "signals": 2, "distance": "near"}
        files.write_json(files.WIFI_LOG, [visit])
        files.write_json(files.WIFI_NOW, {"visit": visit})  # still open, already logged
        shown = watch.summary()
        self.assertEqual([i["kind"] for i in shown["activity"]], ["wifi", "camera"])
        barn, pen = shown["cameras"]
        self.assertEqual(barn["time"], now - 100)
        self.assertIsNone(pen["picture"])

    def test_only_night_alerts_from_frigate_are_shown_and_dismissed(self):
        day = time.mktime((2026, 1, 5, 12, 0, 0, 0, 0, -1))
        night = time.mktime((2026, 1, 5, 2, 0, 0, 0, 0, -1))
        reviews = [
            {"id": "d", "camera": "gate", "start_time": day, "data": {}},
            {
                "id": "n",
                "camera": "gate",
                "start_time": night,
                "data": {"objects": ["person", "car-verified"], "detections": ["e"]},
            },
        ]
        ask = self.frigate({"review": reviews, "reviews/viewed": {"success": True}})
        files.write_json(files.SETTINGS, {"mode": "full"})
        alert = watch.camera_alert(files.load_settings())
        self.assertEqual((alert["id"], alert["objects"]), ("n", ["car", "person"]))
        watch.dismiss_camera_alerts({})
        ask.assert_called_with("reviews/viewed", {"ids": ["n"], "reviewed": True})
        self.assertIsNone(watch.camera_alert({"mode": "lite"}))

        always = {"mode": "full", "alert_hours": {"when": "always"}}
        files.write_json(files.SETTINGS, always)
        alert = watch.camera_alert(files.load_settings())
        self.assertEqual((alert["id"], alert["night"]), ("d", False))
        watch.dismiss_camera_alerts({})
        ask.assert_called_with("reviews/viewed", {"ids": ["d", "n"], "reviewed": True})

    def test_full_mode_shows_when_a_tapo_picture_was_really_taken(self):
        now = int(time.time())
        files.write_json(files.SETTINGS, {"mode": "full"})
        files.TAPO_CONFIG.write_text("cameras: {barn: {host: x}}")
        self.add_clip("barn", now - 7200)
        self.frigate({"events": [], "config": {"cameras": {"barn": {}, "gate": {}}}})
        barn, gate = watch.summary()["cameras"]
        self.assertEqual(barn["time"], now - 7200)
        self.assertTrue(barn["large"].startswith("/clips/barn/"))
        self.assertTrue(barn["can_go_live"])
        self.assertTrue(gate["current"])
        self.assertFalse(gate["can_go_live"])

    def test_a_silent_frigate_is_not_an_error(self):
        self.frigate({})
        files.write_json(files.SETTINGS, {"mode": "full"})
        self.assertIsNone(watch.camera_alert(files.load_settings()))
        self.assertEqual(watch.summary(), {"cameras": [], "activity": []})
        self.assertFalse(watch.vehicles()["available"])
        with self.assertRaises(ValueError):
            watch.dismiss_camera_alerts({})

    def test_tapo_clips_are_shown_while_frigate_is_down(self):
        self.frigate({})
        files.write_json(files.SETTINGS, {"mode": "full"})
        files.TAPO_CONFIG.write_text("cameras: {barn: {host: x}}")
        self.add_clip("barn", int(time.time()) - 60)
        shown = watch.summary()
        self.assertTrue(shown["cameras"][0]["can_go_live"])
        self.assertEqual(len(shown["activity"]), 1)

    def test_pictures_are_made_once_and_removed_with_their_clip(self):
        done = subprocess.CompletedProcess([], 0, stdout=b"jpeg")
        run = self.patch(mock.patch.object(watch.subprocess, "run", return_value=done))
        old, new = self.add_clip("barn", 100), self.add_clip("barn", 200)
        self.assertEqual(watch.picture(old), b"jpeg")
        self.assertEqual(watch.picture(old), b"jpeg")
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.kwargs["user"], "secure-home")
        old.unlink()
        watch.picture(new)
        kept = [path.name for path in (files.DATA / "pictures" / "barn").iterdir()]
        self.assertEqual(kept, ["200-210.jpg"])
        self.assertIsNone(watch.picture(old))


if __name__ == "__main__":
    unittest.main()
