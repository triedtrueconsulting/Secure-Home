"""Run with: pip install ruamel.yaml && python3 -m unittest discover truenas/tests"""

import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from ruamel.yaml import YAML

sys.path.insert(0, str(Path(__file__).parents[1] / "app"))
import setup


class FakeBridge(BaseHTTPRequestHandler):
    names: tuple[str, ...] = ()

    def do_GET(self) -> None:
        body = json.dumps({name: {"battery": 80} for name in self.names}).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args) -> None:
        pass


class SetupTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.computer("fpu avx avx2", 16)

        server = HTTPServer(("127.0.0.1", 0), FakeBridge)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()

        self.config = self.folder / "config.yml"
        for name, value in {
            "CONFIG": self.config,
            "CPU_INFO": self.folder / "cpuinfo",
            "MEMORY_INFO": self.folder / "meminfo",
            "GPU_VENDORS": self.folder / "drm",
            "BRIDGE_PORT": server.server_port,
            "picture_size": lambda url: (1280, 720),
        }.items():
            patcher = patch.object(setup, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def computer(self, flags: str, memory_gb: int, cores: int = 4) -> None:
        threads = [
            f"physical id\t: 0\ncore id\t\t: {core}\nflags\t\t: {flags}\n"
            for core in [*range(cores), *range(cores)]
        ]
        (self.folder / "cpuinfo").write_text("\n".join(threads))
        (self.folder / "meminfo").write_text(f"MemTotal: {memory_gb * 1024**2} kB\n")

    def run_setup(self, cameras: tuple[str, ...] = (), **environment: str) -> dict:
        with (
            patch.object(FakeBridge, "names", cameras),
            patch.dict("os.environ", environment, clear=True),
        ):
            setup.main()
        return YAML(typ="safe").load(self.config.read_text())

    def test_first_start(self) -> None:
        config = self.run_setup()
        self.assertEqual(config["detectors"]["ov"]["device"], "CPU")
        self.assertTrue(config["lpr"]["enabled"])
        self.assertEqual(config["cameras"], {})

    def graphics(self, maker: str) -> None:
        vendor = self.folder / "drm" / "renderD128" / "device" / "vendor"
        vendor.parent.mkdir(parents=True)
        vendor.write_text(f"{maker}\n")

    def test_uses_intel_graphics(self) -> None:
        self.graphics(setup.INTEL)
        config = self.run_setup()
        self.assertEqual(config["detectors"]["ov"]["device"], "GPU")
        self.assertNotIn("ffmpeg", config)

    def test_small_amd_computer(self) -> None:
        self.computer("avx avx2", 11, cores=2)
        self.graphics(setup.AMD)
        with patch.object(setup, "amd_decodes_video", return_value=True) as check:
            config = self.run_setup()
        check.assert_called_once_with("/dev/dri/renderD128")
        self.assertEqual(config["detectors"]["ov"]["device"], "CPU")
        self.assertEqual(config["ffmpeg"]["hwaccel_args"], "preset-vaapi")
        self.assertFalse(config["lpr"]["enabled"])
        self.assertFalse(config["birdseye"]["enabled"])

    def test_amd_graphics_that_do_not_work_are_left_alone(self) -> None:
        self.graphics(setup.AMD)
        with patch.object(setup, "FFMPEG", "/missing"):
            self.assertNotIn("ffmpeg", self.run_setup())

    def test_little_memory_leaves_plates_off(self) -> None:
        self.computer("avx avx2", 4)
        self.assertFalse(self.run_setup()["lpr"]["enabled"])

    def test_few_cores_leave_plates_off(self) -> None:
        self.computer("avx avx2", 16, cores=2)
        self.assertFalse(self.run_setup()["lpr"]["enabled"])

    def test_old_processor_stops_with_a_reason(self) -> None:
        self.computer("fpu sse2", 16)
        with self.assertRaisesRegex(setup.SetupError, "AVX2"):
            self.run_setup()
        self.assertFalse(self.config.exists())

    def test_adds_netbook_cameras_once_and_keeps_changes(self) -> None:
        config = self.run_setup(("barn",), NETBOOK="127.0.0.1")
        self.assertIn("/barn.ts", config["go2rtc"]["streams"]["barn"])

        edited = self.config.read_text().replace("width: 1280", "width: 640")
        self.config.write_text(edited)
        config = self.run_setup(("barn", "gate"), NETBOOK="127.0.0.1")
        self.assertEqual(list(config["cameras"]), ["barn", "gate"])
        self.assertEqual(config["cameras"]["barn"]["detect"]["width"], 640)
        self.assertIn("# Made by Secure-Home", self.config.read_text())

    def test_nothing_new_leaves_the_file_alone(self) -> None:
        self.run_setup()
        self.config.write_text(self.config.read_text() + "# mine\n")
        before = self.config.read_text()
        self.run_setup(("barn",))
        self.assertEqual(self.config.read_text(), before)

    def test_ignores_unsafe_camera_names(self) -> None:
        config = self.run_setup(("../x", "ok"), NETBOOK="127.0.0.1")
        self.assertEqual(list(config["cameras"]), ["ok"])

    def test_netbook_that_is_off_does_not_stop_the_start(self) -> None:
        with patch.object(setup, "BRIDGE_PORT", 1), patch.object(setup.time, "sleep"):
            self.assertEqual(self.run_setup(NETBOOK="127.0.0.1")["cameras"], {})

    def test_wrong_netbook_address(self) -> None:
        with self.assertRaisesRegex(setup.SetupError, "NETBOOK"):
            self.run_setup(NETBOOK="http://192.168.1.30/")

    def test_tapo_bridge_on_the_nas(self) -> None:
        self.assertEqual(setup.bridges({"TAPO_PASSWORD": ""}), [])
        [bridge] = setup.bridges({"TAPO_PASSWORD": "x"})
        self.assertTrue(bridge.startswith("http://tapo-bridge:"))


if __name__ == "__main__":
    unittest.main()
