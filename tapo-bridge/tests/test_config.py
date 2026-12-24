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

    def test_mistakes_are_reported(self):
        camera = "cameras: {barn: {host: 10.0.0.2}}\n"
        for text in (
            "",
            "cameras: {}",
            "cameras: {barn: {}}",
            "cameras: {'../barn': {host: 10.0.0.2}}",
            "cameras: {barn: {host: 10.0.0.2, password: secret}}",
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
