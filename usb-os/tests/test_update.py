import contextlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from secure_home import phones, update
from secure_home.signed import UpdateError

PASSWD = "kiosk:x:1000:1000::\nsecure-home:x:999:990::\nowner:x:1001:1001::\n"


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def make_system(folder, build, password):
    write(folder / update.VERSION, json.dumps({"version": f"v{build}", "build": build}))
    write(folder / "etc/passwd", PASSWD)
    write(folder / "etc/shadow", f"root:*:\nowner:{password}:\n")
    write(folder / "etc/hostname", f"host-of-{build}")
    write(folder / "boot/grub/grub.cfg", f"menu of {build}")
    write(folder / "boot/grub/i386-pc/loadenv.mod", "module")
    (folder / "etc/secure-home").mkdir(parents=True)
    (folder / "var/lib/secure-home").mkdir(parents=True)


class UpdateTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        self.disk, self.source, self.image = base / "disk", base / "s", base / "image"
        make_system(self.disk, 1, "secret-hash")
        write(self.disk / "etc/secure-home/settings.json", "mine")
        write(self.disk / "etc/NetworkManager/system-connections/cam", "wifi")
        write(self.disk / "var/lib/secure-home-copies/list", "copies")
        write(self.disk / "srv/secure-home/clips/a.mp4", "clip")
        self.menu = update.StartMenu(self.disk)
        self.real_whole_disk = update.whole_disk

        @contextlib.contextmanager
        def mounted(device, name, *options):
            yield self.image

        for target, value in (
            ("mounted", mounted),
            ("SPARE_BYTES", 0),
            ("CHECK_SECONDS", 0),
            ("running_system", lambda: self.running),
            ("whole_disk", lambda: self.disk),
        ):
            patch = mock.patch.object(update, target, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.running = ""

    def install(self, build, **files_changed):
        subprocess.run(["rm", "-rf", self.source, self.image], check=True)
        make_system(self.image, build, "!")
        write(self.image / "etc/secure-home/settings.json", "default")
        listed = {}
        for name in update.FILES:
            write(self.source / name, name)
            digest = subprocess.check_output(["sha256sum", self.source / name])
            listed[name] = {"size": len(name), "sha256": digest.split()[0].decode()}
        for name, text in files_changed.items():
            write(self.source / {"kernel": "vmlinuz"}[name], text)
        manifest = {
            **{"build": build, "version": f"v{build}", "kernel": "6.8.0-1"},
            **{"unpacked": 1, "files": listed},
        }
        update.install(
            self.source,
            manifest,
            self.disk,
            ["screen"],
            lambda percent, doing: None,
            contextlib.nullcontext,
        )

    def start_trial(self, works=True):
        """What the start menu does, followed by the check after the start."""
        self.running, _ = self.menu.trial()
        problem = None if works else "the dashboard did not open"
        with (
            mock.patch.object(update, "problem", return_value=problem),
            mock.patch.object(update, "GIVE_UP_SECONDS", 60 if works else 0),
            mock.patch("subprocess.run") as run,
        ):
            update.check()
        return run

    def note(self):
        return json.loads((self.disk / "systems/update.json").read_text())

    def test_keeps_settings_and_uses_everything_else_from_the_update(self):
        self.install(2)
        new = self.disk / "systems/2"
        self.assertEqual((new / "etc/secure-home/settings.json").read_text(), "mine")
        self.assertEqual(
            (new / "var/lib/secure-home-copies/list").read_text(), "copies"
        )
        self.assertTrue((new / "etc/NetworkManager/system-connections/cam").exists())
        self.assertIn("owner:secret-hash:", (new / "etc/shadow").read_text())
        self.assertEqual((new / "etc/hostname").read_text(), "host-of-2")
        self.assertEqual((new / "boot/vmlinuz-6.8.0-1").read_text(), "vmlinuz")
        # The old one is untouched and still the one that is known to work.
        self.assertEqual((self.disk / "etc/hostname").read_text(), "host-of-1")
        self.assertEqual(self.menu.current(), "")
        self.assertEqual(self.menu.trial(), ("/systems/2", False))
        self.assertEqual((self.disk / "boot/grub/grubenv").stat().st_size, 1024)
        self.assertFalse((self.disk / "systems/system.squashfs").exists())

    def test_keeps_a_new_version_that_works(self):
        self.install(2)
        self.start_trial()
        self.assertEqual(self.menu.current(), "/systems/2")
        self.assertEqual(self.menu.previous(), "")
        self.assertEqual(self.menu.trial()[0], "")
        self.assertEqual(self.note()["state"], "done")

    def test_goes_back_when_a_new_version_does_not_work(self):
        self.install(2)
        run = self.start_trial(works=False)
        run.assert_called_with(["systemctl", "reboot"], check=True)
        self.assertEqual(self.menu.current(), "")
        self.running = ""
        update.check()
        self.assertEqual(self.note()["state"], "failed")
        self.assertEqual(self.note()["reason"], "the dashboard did not open")
        self.assertEqual(self.menu.trial()[0], "")
        self.assertFalse((self.disk / "systems/2").exists())
        self.assertTrue((self.disk / "etc/hostname").exists())

    def test_notices_a_new_version_that_never_started(self):
        self.install(2)
        update.check()
        self.assertEqual(self.note()["reason"], "it did not finish starting")

    def test_damaged_files_change_nothing(self):
        with self.assertRaisesRegex(UpdateError, "damaged"):
            self.install(2, kernel="changed")
        self.assertEqual(list((self.disk / "systems").iterdir()), [])
        self.assertEqual(self.menu.trial(), ("", False))
        self.assertEqual((self.disk / "boot/grub/grub.cfg").read_text(), "menu of 1")

    def test_cleans_up_after_a_power_cut(self):
        write(self.disk / "systems/new/etc/half", "")
        write(self.disk / "systems/system.squashfs", "half")
        update.check()
        self.assertEqual(list((self.disk / "systems").iterdir()), [])

    def test_uses_the_whole_drive_in_a_system_from_an_update(self):
        whole_disk = self.real_whole_disk
        self.assertEqual(whole_disk(), Path("/"))
        self.running = "/systems/2"
        self.assertEqual(whole_disk(), update.DISK)

    def test_a_removed_phone_is_gone_from_every_version(self):
        phone = Path("/var/lib/secure-home-phones/phone-0123456789abcdef.json")
        copies = [
            self.disk / folder / phone.relative_to("/") for folder in ("", "systems/2")
        ]
        for copy in copies:
            write(copy, "{}")
        write(self.disk / "systems/update.json", "{}")
        phones.remove({"id": "0123456789abcdef"})
        self.assertFalse(any(copy.exists() for copy in copies))

    def test_a_half_finished_installation_is_not_offered_an_update(self):
        (self.disk / "usr/lib/secure-home/secure_home").mkdir(parents=True)
        self.assertIsNone(update.installed(self.disk))
        write(self.disk / "var/lib/secure-home/grown", "")
        self.assertEqual(update.installed(self.disk), "v1")

    def test_refuses_the_same_version(self):
        with self.assertRaisesRegex(UpdateError, "already installed"):
            self.install(1)

    def test_refuses_when_the_drive_is_full(self):
        with mock.patch.object(update, "SPARE_BYTES", 10**18):
            with self.assertRaisesRegex(UpdateError, "too full"):
                self.install(2)

    def test_refuses_other_user_numbers(self):
        write(self.disk / "etc/passwd", PASSWD.replace("999:990", "998:990"))
        with self.assertRaisesRegex(UpdateError, "doesn't fit"):
            self.install(2)
        self.assertEqual(self.menu.trial(), ("", False))

    def test_keeps_two_versions_and_always_the_clips(self):
        self.install(2)
        self.start_trial()
        self.install(3)
        # The first system makes room. What the systems share stays.
        self.assertFalse((self.disk / "etc").exists())
        self.assertTrue((self.disk / "srv/secure-home/clips/a.mp4").exists())
        self.assertTrue((self.disk / "boot/grub/grub.cfg").exists())
        self.assertTrue((self.disk / "systems/2/etc").exists())
        self.assertIsNone(self.menu.previous())
        self.start_trial()
        self.assertEqual(self.menu.previous(), "/systems/2")
        settings = self.disk / "systems/3/etc/secure-home/settings.json"
        self.assertEqual(settings.read_text(), "mine")

    def test_the_page_shows_why_nothing_was_found(self):
        updater = update.Updater()
        with (
            mock.patch.object(update, "sticks", return_value=[]),
            mock.patch.object(update.threading, "Thread") as thread,
        ):
            updater.look({})
            with self.assertRaisesRegex(UpdateError, "already being worked on"):
                updater.install({})
            thread.call_args.kwargs["target"](*thread.call_args.kwargs["args"])
        self.assertEqual(updater.view()["step"], "idle")
        self.assertIn("No Secure-Home version", updater.view()["problem"])


class StickTest(unittest.TestCase):
    def test_only_looks_at_unused_removable_drives(self):
        def item(path, tran, removable, mounted=None, parts=()):
            return {
                **{"path": path, "type": "disk", "tran": tran, "rm": removable},
                **{"mountpoints": [mounted], "children": list(parts)},
            }

        part = {"path": "/dev/sdb1", "mountpoints": [None]}
        used = {"path": "/dev/sdc1", "mountpoints": ["/"]}
        listed = [
            item("/dev/sda", "sata", False),
            item("/dev/sdb", "usb", True, parts=[part]),
            item("/dev/sdc", "usb", False, parts=[used]),
        ]
        answer = mock.Mock(stdout=json.dumps({"blockdevices": listed}))
        with mock.patch("subprocess.run", return_value=answer) as run:
            self.assertEqual(update.sticks(), [Path("/dev/sdb1"), Path("/dev/sdb")])
        # Without the name, lsblk doesn't say which drive a partition is on.
        self.assertIn("NAME", run.call_args.args[0][-1].split(","))


if __name__ == "__main__":
    unittest.main()
