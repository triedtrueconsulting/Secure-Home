import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from tapo_bridge import permit
from tapo_bridge.__main__ import connect
from tapo_bridge.camera import CameraBusyError, TapoCamera


class TestPermit(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.needed = Path(folder.name) / "needed"
        self.permit = Path(folder.name) / "permit"
        for name, path in (("NEEDED", self.needed), ("PERMIT", self.permit)):
            patcher = patch.object(permit, name, path)
            patcher.start()
            self.addCleanup(patcher.stop)

    def give(self, seconds=5.0, **changes):
        told = {
            "until": time.monotonic() + seconds,
            "boot": permit.BOOT.read_text().strip(),
            "ahead": permit.ahead(),
        }
        self.permit.write_text(json.dumps(told | changes))

    def test_only_matters_with_a_second_computer(self):
        self.assertTrue(permit.is_given())
        self.needed.touch()
        self.assertFalse(permit.is_given())
        self.give()
        self.assertTrue(permit.is_given())

    def test_old_damaged_and_foreign_ones_do_not_count(self):
        self.needed.touch()
        for changes in (
            {"seconds": -1},
            {"boot": "another start"},
            {"ahead": permit.ahead() - 60},  # the PC slept
            {"until": None},
        ):
            self.give(**changes)
            self.assertFalse(permit.is_given(), changes)
        self.permit.write_text('{"until"')
        self.assertFalse(permit.is_given())

    def test_never_connects_without_one(self):
        self.needed.touch()
        with patch.object(TapoCamera, "reach") as reach:
            with self.assertRaises(CameraBusyError):
                connect("10.0.0.2", "secret")
            reach.assert_not_called()
            self.give()
            connect("10.0.0.2", "secret")
            reach.assert_called_once()

    def test_program_ends_at_once_when_it_runs_out(self):
        self.needed.touch()
        self.give(1.5)
        code = (
            "import sys, time; from pathlib import Path; from tapo_bridge import permit;"
            "permit.NEEDED, permit.PERMIT = map(Path, sys.argv[1:]);"
            "permit.end_when_changed(permit.is_given()); time.sleep(20)"
        )
        started = time.monotonic()
        subprocess.run(
            [sys.executable, "-c", code, self.needed, self.permit], check=True
        )
        self.assertLess(time.monotonic() - started, 5)


if __name__ == "__main__":
    unittest.main()
