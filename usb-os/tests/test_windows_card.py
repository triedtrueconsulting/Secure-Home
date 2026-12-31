"""Choosing between the graphics card and the processor, without either."""

import contextlib
import io
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

from secure_home import cameras, files, windows, windows_card

ENGINE = Path(__file__).resolve().parents[2] / "windows/engine/rootfs"
IMAGE = "ghcr.io/blakeblackshear/frigate:0.18.4"
CARD = f"{IMAGE}-tensorrt"

# Keeps a list of images in a file, and writes down what it is asked.
DOCKER = r"""#!/bin/bash
echo "docker $*" >>"$BASE/calls"
case "$1 $2" in
  "image ls")
    if [ "$3" = -q ]; then grep -qxF "$4" "$BASE/images" && echo 1234; exit 0; fi
    cat "$BASE/images" ;;
  "pull "*) echo "${@: -1}" >>"$BASE/images"; touch "$BASE/pulled" ;;
  "rmi "*) grep -vxF "${@: -1}" "$BASE/images" >"$BASE/left"; mv "$BASE/left" "$BASE/images" ;;
  "compose "*) [ -z "$WAIT" ] || while [ ! -e "$BASE/pulled" ]; do sleep 0.05; done; sleep 0.3 ;;
esac
"""
# Answers for the parts that need a real PC
PYTHON = r"""#!/bin/bash
case "$*" in
  "-m secure_home.windows_card present") [ -n "$PRESENT" ] ;;
  "-m secure_home.windows_card room") [ -n "$ROOM" ] ;;
  "-m secure_home.windows_card works "*) echo "works $4" >>"$BASE/calls"; [ -n "$WORKS" ] ;;
  "-m secure_home.windows_card use "*) echo "use $4" >>"$BASE/calls" ;;
  "-m secure_home.windows_download "*) cat >/dev/null ;;
  *'windows.ai()'*) exit 1 ;;
  *'storage'*) echo "$BASE/recordings" ;;
esac
"""


class StartTest(unittest.TestCase):
    """The real start script with a pretend Docker."""

    def start(self, images, wait=False, **answers):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        for name, text in (
            ("docker", DOCKER),
            ("python3", PYTHON),
            ("systemctl", '#!/bin/sh\necho "systemctl $*" >>"$BASE/calls"\n'),
        ):
            (base / name).write_text(text)
            (base / name).chmod(0o755)
        (base / "images").write_text("".join(f"{one}\n" for one in images))
        (base / "run").mkdir()
        shutil.copytree(ENGINE / "opt/secure-home", base / "opt")
        script = (ENGINE / "usr/local/sbin/secure-home-frigate").read_text()
        script = script.replace("/run/secure-home", f"{base}/run")
        script = script.replace("cd /opt/secure-home", f"cd {base}/opt")
        done = subprocess.run(
            ["bash", "-c", script],
            env=os.environ
            | {"PATH": f"{base}:{os.environ['PATH']}", "BASE": str(base)}
            | {"WAIT": "yes" if wait else ""}
            | {name.upper(): "yes" if on else "" for name, on in answers.items()},
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.calls = (base / "calls").read_text().splitlines()
        self.images = (base / "images").read_text().split()
        [self.up] = [one for one in self.calls if " up " in one]

    def pulled(self):
        return [one.split()[-1] for one in self.calls if one.startswith("docker pull")]

    def test_without_a_card_nothing_changes(self):
        self.start([IMAGE], present=False)
        self.assertEqual(self.pulled(), [])
        self.assertIn("use processor", self.calls)
        self.assertNotIn("compose.card.yml", self.up)
        self.assertNotIn("compose.image.yml", self.up)
        self.start([], present=False)
        self.assertEqual(self.pulled(), [IMAGE])

    def test_a_new_pc_downloads_only_the_one_for_the_card(self):
        self.start([], present=True, room=True, works=True)
        self.assertEqual(self.pulled(), [CARD])
        self.assertIn("use card", self.calls)
        self.assertIn("compose.card.yml", self.up)

    def test_an_update_records_while_it_downloads(self):
        self.start([IMAGE], wait=True, present=True, room=True, works=True)
        self.assertEqual(self.pulled(), [CARD])
        self.assertIn("use processor", self.calls)
        self.assertNotIn("compose.card.yml", self.up)
        self.assertIn(IMAGE, self.images)
        restart = "systemctl --no-block restart secure-home-frigate"
        self.assertIn(restart, self.calls)

    def test_after_the_download_only_one_is_left(self):
        old = "ghcr.io/blakeblackshear/frigate:0.18.3"
        self.start([old, IMAGE, CARD], present=True, room=True, works=True)
        self.assertEqual(self.pulled(), [])
        self.assertIn("compose.card.yml", self.up)
        self.assertEqual(self.images, [CARD])

    def test_a_card_that_fails_or_is_gone(self):
        for present in (True, False):
            with self.subTest(present=present):
                self.start([CARD], present=present, room=True, works=False)
                self.assertEqual(self.pulled(), [])
                self.assertIn("use processor", self.calls)
                self.assertIn("compose.image.yml", self.up)
                self.assertNotIn("compose.card.yml", self.up)
                self.assertEqual(self.images, [CARD])

    def test_a_full_drive(self):
        self.start([IMAGE], present=True, room=False)
        self.assertEqual(self.pulled(), [])
        self.start([], present=True, room=False)
        self.assertEqual(self.pulled(), [IMAGE])


class SettingsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patch = mock.patch.object(files, "FRIGATE_CONFIG", Path(folder.name) / "c.yml")
        patch.start()
        self.addCleanup(patch.stop)
        files.FRIGATE_CONFIG.write_text(windows.FRIGATE_CONFIG)

    def saved(self):
        return yaml.safe_load(files.FRIGATE_CONFIG.read_text())

    def test_to_the_card_and_back(self):
        windows_card.use(True)
        self.assertEqual(self.saved()["detectors"], windows_card.ON_CARD)
        self.assertEqual(self.saved()["face_recognition"]["device"], "CPU")
        self.assertIn("# Made by Secure-Home", files.FRIGATE_CONFIG.read_text())
        windows_card.use(False)
        self.assertEqual(self.saved()["detectors"], windows_card.ON_PROCESSOR)
        written = files.FRIGATE_CONFIG.stat().st_mtime_ns
        windows_card.use(False)
        self.assertEqual(files.FRIGATE_CONFIG.stat().st_mtime_ns, written)

    def test_what_the_owner_chose_stays(self):
        config = self.saved()
        config["detectors"] = {"coral": {"type": "edgetpu"}}
        config["lpr"]["device"] = "GPU"
        files.FRIGATE_CONFIG.write_text(yaml.safe_dump(config))
        windows_card.use(True)
        self.assertEqual(self.saved()["detectors"], config["detectors"])
        self.assertEqual(self.saved()["lpr"]["device"], "GPU")

    def test_older_cameras_get_the_clock_covered_once(self):
        made = {"recorded_time": {"coordinates": "0.6,0.94,1,0.94,1,1,0.6,1"}}
        own = made | {"road": {"coordinates": "0,0,1,0,1,0.2"}}
        config = {
            "cameras": {
                "gate": {"motion": {"mask": made}},
                "yard": {"motion": {"mask": own}},
                "other": {},
            },
            "review": {},
        }
        self.assertTrue(windows.bring_up_to_date(config))
        found = config["cameras"]["gate"]["motion"]["mask"]
        self.assertEqual(list(found), ["recorded_time", "camera_clock"])
        self.assertNotIn("camera_clock", own)
        self.assertFalse(windows.bring_up_to_date(config))

    def test_a_new_camera_has_it(self):
        config = {}
        cameras._add_to_frigate(config, "gate")
        mask = config["cameras"]["gate"]["motion"]["mask"]
        self.assertEqual(mask["camera_clock"], windows.CLOCK_MASK)


class CardTest(unittest.TestCase):
    def test_room(self):
        self.enterContext(
            mock.patch.object(
                windows, "host", return_value={"storage": "/mnt/g/Secure-Home"}
            )
        )
        for free, enough in ((20e9, False), (130e9, True)):
            with mock.patch.object(windows_card.shutil, "disk_usage") as disk:
                disk.return_value.free = free
                self.assertIs(windows_card.has_room(), enough)
                disk.assert_called_with("/mnt/g")

    def test_a_card_that_hangs_or_crashes_is_not_used(self):
        crashed = subprocess.CompletedProcess([], 139, "", "Segmentation fault")
        good = subprocess.CompletedProcess([], 0, "The graphics card works: 9 ms\n", "")
        hangs = subprocess.TimeoutExpired("docker", 120)
        for answer, usable in ((crashed, False), (good, True), (hangs, False)):

            def run(command, answer=answer, **_):
                if command[1] == "rm":
                    return None
                if isinstance(answer, Exception):
                    raise answer
                return answer

            with (
                self.subTest(answer),
                mock.patch.object(subprocess, "run", run),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertIs(windows_card.works(CARD), usable)


if __name__ == "__main__":
    unittest.main()
