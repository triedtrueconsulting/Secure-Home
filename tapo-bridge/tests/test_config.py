import tempfile
import unittest
from pathlib import Path

from tapo_bridge.config import ConfigError, load_config


def load(text: str):
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "config.yml"
        path.write_text(text)
        return load_config(path)


class TestConfig(unittest.TestCase):
    def test_example_file_is_valid(self):
        config = load_config(Path(__file__).parent.parent / "config.example.yml")
        self.assertEqual(config.cameras, {"barn": "192.168.1.50"})
        self.assertEqual(config.poll_minutes, 10)
        self.assertEqual(config.clips_at_once, 1)
        self.assertEqual(config.min_battery, 5)
        self.assertEqual(config.max_bytes_per_camera, 4 * 10**9)

    def test_camera_settings(self):
        config = load(
            "cameras:\n"
            "  barn: {host: 10.0.0.2, settings: {privacy_mode: off}}\n"
            "  gate: {host: 10.0.0.3}\n"
        )
        self.assertEqual(config.settings, {"barn": {"privacy_mode": False}, "gate": {}})

    def test_show_at_once(self):
        camera = "cameras: {barn: {host: 10.0.0.2}}\n"
        self.assertFalse(load(camera).show_at_once)
        self.assertTrue(load(camera + "show_at_once: true").show_at_once)
        with self.assertRaisesRegex(ConfigError, "true or false"):
            load(camera + "show_at_once: 1")

    def test_quality(self):
        config = load(
            "cameras:\n  barn: {host: 10.0.0.2, quality: auto}\n  gate: {host: 10.0.0.3}\n"
        )
        self.assertEqual(config.quality, {"barn": "auto", "gate": "full"})

    def test_mistakes_are_reported(self):
        camera = "cameras: {barn: {host: 10.0.0.2}}\n"
        for text in (
            "",
            "cameras: {}",
            "cameras: {barn: {}}",
            "cameras: {'../barn': {host: 10.0.0.2}}",
            "cameras: {barn: {host: 10.0.0.2, password: secret}}",
            "cameras: {barn: {host: 10.0.0.2, settings: {zoom: 2}}}",
            camera + "settings: {barn: {privacy_mode: off}}",
            "cameras: {barn: {host: 10.0.0.2, quality: best}}",
            camera + "quality: low",
            camera + "poll_minutes: 1",
            camera + "poll_minutes: ten",
            camera + "width: 641",
            camera + "frigate_url: frigate",
            camera + "watch_seconds: 90",
            camera + "poll_minutes: 60",
            camera + "pol_minutes: 10",
        ):
            with self.subTest(text), self.assertRaises(ConfigError):
                load(text)


if __name__ == "__main__":
    unittest.main()
