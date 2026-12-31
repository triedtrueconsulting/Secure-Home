"""The parts that bring the laptop's program to the TrueNAS and keep it running."""

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).parents[2]
sys.path[:0] = [str(ROOT / "truenas/command"), str(ROOT / "usb-os")]
sys.path[:0] = [str(ROOT / "truenas/station")]
import make_package
import supervise

import station


class PackageTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        for name in ("CODE", "SHARED"):
            patch = mock.patch.object(station, name, self.folder)
            patch.start()
            self.addCleanup(patch.stop)

    def test_the_same_program_always_makes_the_same_package(self) -> None:
        package = make_package.package()
        self.assertEqual(package, make_package.package())
        sha256, address = make_package.name_and_address(package)
        self.assertEqual(sha256, hashlib.sha256(package).hexdigest())
        self.assertIn(sha256[:16], address)

    def test_installs_only_the_package_that_belongs_to_the_text(self) -> None:
        package = make_package.package()
        good = hashlib.sha256(package).hexdigest()
        address = (self.folder / "package").as_uri()
        (self.folder / "package").write_bytes(package + b"more")
        with (
            mock.patch.object(station.subprocess, "run") as pip,
            mock.patch("builtins.print"),
        ):
            with self.assertRaises(ValueError):
                station.install(address, good)
            pip.assert_not_called()
            (self.folder / "package").write_bytes(package)
            folder = station.install(address, good)
            self.assertIn("--require-hashes", pip.call_args.args[0])
        for part in ("supervise.py", "secure_home/control.py", "tapo_bridge/clips.py"):
            self.assertTrue((folder / part).exists(), part)
        self.assertEqual(station.newest_here(), folder)

    def test_package_holds_no_tests_and_no_keys(self) -> None:
        address = (self.folder / "package").as_uri()
        package = make_package.package()
        (self.folder / "package").write_bytes(package)
        with (
            mock.patch.object(station.subprocess, "run"),
            mock.patch("builtins.print"),
        ):
            folder = station.install(address, hashlib.sha256(package).hexdigest())
        names = [path.name for path in folder.rglob("*")]
        self.assertFalse([n for n in names if n.startswith("test_") or n == "tests"])
        for path in folder.rglob("*.pem"):
            self.assertNotIn("PRIVATE", path.read_text())


class SuperviseTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.etc = Path(folder.name)
        services = {
            "control": supervise.Service("control"),
            "clips": supervise.Service(
                "clips", ways=("lite",), needs=self.etc / "tapo.yml"
            ),
            "bridge": supervise.Service("bridge", ways=("helped",)),
        }
        self.started: list[str] = []

        def start(service) -> None:
            self.started.append(service.module)
            service.program = mock.Mock(**{"poll.return_value": None})

        for name, value in (
            ("ETC", self.etc),
            ("SERVICES", services),
            ("start", start),
        ):
            patch = mock.patch.object(supervise, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_only_one_program_ever_talks_to_the_cameras(self) -> None:
        supervise.look_after(1)
        self.assertEqual(self.started, ["control"])  # no camera yet
        (self.etc / "tapo.yml").touch()
        supervise.look_after(2)
        self.assertEqual(self.started, ["control", "clips"])
        (self.etc / "settings.json").write_text(json.dumps({"server": "nas"}))
        supervise.look_after(3)
        self.assertFalse(supervise.running(supervise.SERVICES["clips"]))
        self.assertTrue(supervise.running(supervise.SERVICES["bridge"]))

    def test_starts_again_what_ended_and_says_so(self) -> None:
        supervise.look_after(1)
        control = supervise.SERVICES["control"]
        control.program = mock.Mock(returncode=1, **{"poll.return_value": 1})
        with mock.patch("builtins.print"):
            supervise.look_after(10)
        self.assertTrue(control.failed)
        self.assertEqual(len(self.started), 1)
        supervise.look_after(10 + supervise.AGAIN_SECONDS)
        self.assertEqual(len(self.started), 2)

    def test_orders_like_systemctl(self) -> None:
        supervise.look_after(1)
        self.assertEqual(
            supervise.order(["is-active", "secure-home-control"]), "active"
        )
        supervise.order(["stop", "secure-home-control"])
        supervise.look_after(2)
        self.assertEqual(
            supervise.order(["is-active", "secure-home-control.service"]), "inactive"
        )
        supervise.order(["--no-block", "restart", "secure-home-control", "other"])
        supervise.look_after(3)
        self.assertEqual(self.started, ["control", "control"])

    def test_reads_the_password_like_systemd(self) -> None:
        (self.etc / "tapo.env").write_text('TAPO_PASSWORD="a\\"b\\\\c\\$"\n')
        self.assertEqual(supervise.tapo_password(), {"TAPO_PASSWORD": 'a"b\\c$'})


if __name__ == "__main__":
    unittest.main()
