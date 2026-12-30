"""Update Secure-Home from a USB stick, keeping the clips and settings.

The .iso that installs Secure-Home also updates it. An update is a complete new
system next to the old one on the same drive:

  /                    the system that was first installed
  /systems/<build>/    a system that came with an update
  /srv/                the clips, which all of them share
  /boot/grub/          the start menu, and which system it starts

The new system is started once, on trial. If it doesn't report that everything works,
the next start uses the old one again, whatever went wrong. Nothing of the old system
is changed by an update.
"""

import contextlib
import http.client
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from . import files, signed
from .signed import UpdateError, check_newer, copy_checked

logger = logging.getLogger(__name__)

PRODUCT = "secure-home-laptop"
# The drive as a whole, in a system that came with an update.
DISK = Path("/disk")
MOUNTS = files.RUN / "update"

VERSION = "usr/lib/secure-home/version.json"
FILES = ("system.squashfs", "vmlinuz", "initrd.img")
SYSTEM_NAME = re.compile(r"/systems/\d{1,12}")
SPARE_BYTES = 500 * 1000**2

# What belongs to the owner and not to a version. Clips are not copied: see above.
KEPT = (
    "etc/secure-home",
    "etc/NetworkManager/system-connections",
    "etc/netplan",
    "etc/localtime",
    "etc/timezone",
    "etc/machine-id",
    "var/lib/secure-home",
    "var/lib/secure-home-*",
    "var/lib/NetworkManager",
    "home/kiosk/.local",
)
USERS = ("kiosk", "secure-home", "owner")
# Everything of the first system. What the systems share is not in this list.
FIRST_SYSTEM = (
    *("bin", "sbin", "lib", "lib32", "lib64", "usr", "etc", "var", "home", "opt"),
    *("root", "media", "mnt", "tmp", "run", "proc", "sys", "dev"),
    *("bin.usr-is-merged", "lib.usr-is-merged", "sbin.usr-is-merged"),
)

# If one of these ran before the update, it has to run after it too.
IMPORTANT = tuple(
    f"secure-home-{name}.service"
    for name in ("control", "camera-net", "router", "phones")
    + ("clips", "bridge", "incidents")
)
CHECK_SECONDS = 5
GOOD_CHECKS = 12  # in a row, so that something that keeps crashing doesn't pass
GIVE_UP_SECONDS = 900

Progress = Callable[[int, str], None]


# The start menu


class StartMenu:
    """Which system starts. GRUB reads both files, and marks a trial as tried."""

    def __init__(self, disk: Path) -> None:
        self._folder = disk / "boot" / "grub"
        self._choice = self._folder / "system.cfg"
        self._trial = self._folder / "grubenv"

    def current(self) -> str:
        """The system that is known to work: "/systems/<build>", or "" for the first."""
        return self._read_choice().get("system", "")

    def previous(self) -> str | None:
        choice = self._read_choice()
        return choice.get("previous", "") if choice.get("has_previous") else None

    def choose(self, system: str, previous: str | None) -> None:
        lines = [f'set system="{system}"']
        if previous is not None:
            lines += [f'set previous="{previous}"', 'set has_previous="1"']
        files.write_text(self._choice, "\n".join(lines) + "\n", 0o644)

    def trial(self) -> tuple[str, bool]:
        """The system on trial, or "", and whether it was started."""
        try:
            text = self._trial.read_text()
        except FileNotFoundError:
            return "", False
        found = dict(re.findall(r"^(trial|tried)=(.*)$", text, re.MULTILINE))
        return found.get("trial", ""), found.get("tried") == "1"

    def set_trial(self, system: str) -> None:
        text = f"# GRUB Environment Block\ntrial={system}\ntried=0\n"
        # GRUB writes into this file itself, and needs it to be exactly this long.
        files.write_text(self._trial, text.ljust(1024, "#"), 0o644)

    def replace(self, new_system: Path) -> None:
        """Take the start menu that belongs to the new version. It starts the old too."""
        source = new_system / "boot" / "grub"
        for module in source.glob("i386-*/*.mod"):
            target = self._folder / module.parent.name / module.name
            target.parent.mkdir(exist_ok=True)
            if not target.exists():
                partial = target.with_suffix(".tmp")
                shutil.copyfile(module, partial)
                os.sync()
                partial.rename(target)
        os.sync()
        files.write_text(
            self._folder / "grub.cfg", (source / "grub.cfg").read_text(), 0o644
        )

    def _read_choice(self) -> dict[str, str]:
        try:
            text = self._choice.read_text()
        except FileNotFoundError:
            return {}
        return dict(re.findall(r'^set (\w+)="(.*)"$', text, re.MULTILINE))


def running_system() -> str:
    try:
        options = Path("/proc/cmdline").read_text()
    except FileNotFoundError:  # not on Linux, where nothing is updated this way
        return ""
    found = re.search(r"(?:^| )secure_home\.system=(\S+)", options)
    return found[1] if found else ""


def whole_disk() -> Path:
    return DISK if running_system() else Path("/")


def folder(disk: Path, system: str) -> Path:
    return disk / system.lstrip("/")


def remove_everywhere(path: Path) -> None:
    """Remove a file from every version on the drive, so going back doesn't revive it."""
    path.unlink(missing_ok=True)
    disk = whole_disk()
    for system in (disk, *disk.glob("systems/*/")):
        (system / path.relative_to(path.anchor)).unlink(missing_ok=True)


def installed(disk: Path) -> str | None:
    """The version on a drive, or None if it is not ours or was only partly copied."""
    system = folder(disk, StartMenu(disk).current())
    # The installer writes this file last, also in the first version.
    if not (system / "var/lib/secure-home/grown").is_file():
        return None
    if not (system / "usr/lib/secure-home/secure_home").is_dir():
        return None
    return version(system)["version"] or "an older version"


def version(system: Path) -> dict[str, Any]:
    # The first versions didn't have this file.
    return files.read_json(system / VERSION, {"version": "", "build": 0})


# What is on the stick


def read_manifest(source: Path) -> dict[str, Any]:
    manifest = signed.read_manifest(source, PRODUCT)
    if not set(FILES) <= set(manifest["files"]):
        raise UpdateError("This version can't be used for updates")
    return manifest


@contextlib.contextmanager
def mounted(device: Path, name: str, *options: str) -> Iterator[Path]:
    """Look at a drive or file without changing it or running anything from it."""
    place = MOUNTS / name
    place.mkdir(parents=True, exist_ok=True)
    options = ("ro", "nosuid", "nodev", "noexec", *options)
    subprocess.run(
        ["mount", "-o", ",".join(options), str(device), str(place)],
        check=True,
        capture_output=True,
    )
    try:
        yield place
    finally:
        subprocess.run(["umount", "--lazy", str(place)], capture_output=True)


def sticks() -> list[Path]:
    """USB sticks and memory cards that are plugged in, except the one in use."""
    listed = subprocess.run(
        [
            "lsblk",
            "--json",
            "--paths",
            "--output",
            "NAME,PATH,TYPE,TRAN,RM,MOUNTPOINTS",
        ],
        capture_output=True,
        check=True,
        text=True,
    )
    found = []
    for drive in json.loads(listed.stdout)["blockdevices"]:
        parts = drive.get("children", [])
        used = any(any(item["mountpoints"]) for item in (drive, *parts))
        if drive["type"] in ("disk", "rom") and not used:
            if drive["tran"] == "usb" or drive["rm"]:
                found += [Path(item["path"]) for item in (*parts, drive)]
    return found


@contextlib.contextmanager
def found_update() -> Iterator[tuple[Path, dict[str, Any]]]:
    """The newest genuine version on a stick: written by Rufus, or copied as a file."""
    problem = "No Secure-Home version was found on a USB stick"
    best: tuple[int, Path, str | None] | None = None

    def look(source: Path, device: Path, image: str | None) -> None:
        nonlocal best, problem
        try:
            build = read_manifest(source)["build"]
        except UpdateError as error:
            problem = str(error)
            return
        if best is None or build > best[0]:
            best = (build, device, image)

    for device in sticks():
        with (
            contextlib.suppress(subprocess.CalledProcessError, OSError),
            mounted(device, "stick") as stick,
        ):
            if (stick / "secure-home").is_dir():
                look(stick / "secure-home", device, None)
            for image in sorted(stick.glob("*.iso")):
                with (
                    contextlib.suppress(subprocess.CalledProcessError),
                    mounted(image, "image", "loop") as inside,
                ):
                    if (inside / "secure-home").is_dir():
                        look(inside / "secure-home", device, image.name)
    if best is None:
        raise UpdateError(problem)
    _, device, image = best
    try:
        with mounted(device, "stick") as stick:
            if image is None:
                yield stick / "secure-home", read_manifest(stick / "secure-home")
                return
            with mounted(stick / image, "image", "loop") as inside:
                yield inside / "secure-home", read_manifest(inside / "secure-home")
    except subprocess.CalledProcessError:
        raise UpdateError("The USB stick can't be read any more") from None


# Putting it on the drive


def _used(disk: Path) -> int:
    space = os.statvfs(disk)
    return (space.f_blocks - space.f_bfree) * space.f_frsize


def _unpack(image: Path, target: Path, bytes_inside: int, progress: Progress) -> None:
    started = _used(target.parent)
    with mounted(image, "system", "loop") as system:
        # The cameras go first.
        copy = subprocess.Popen(
            ["nice", "-n", "19", "cp", "-a", f"{system}/.", str(target)],
            stderr=subprocess.DEVNULL,
        )
        while True:
            with contextlib.suppress(subprocess.TimeoutExpired):
                copy.wait(1)
                break
            share = (_used(target.parent) - started) / bytes_inside
            progress(35 + round(55 * max(0, min(share, 1))), "Unpacking")
    if copy.returncode:
        raise UpdateError("The new version could not be written to the drive")


def _user_numbers(system: Path) -> dict[str, tuple[str, str]]:
    lines = (system / "etc" / "passwd").read_text().splitlines()
    rows = [line.split(":") for line in lines]
    return {row[0]: (row[2], row[3]) for row in rows if row[0] in USERS}


def keep_what_is_yours(old: Path, new: Path) -> None:
    """Take over settings, logs, passwords and connected phones."""
    if _user_numbers(old) != _user_numbers(new):
        # The clips would belong to somebody else.
        raise UpdateError("This version doesn't fit the one on this computer")
    for pattern in KEPT:
        for source in old.glob(pattern):
            target = new / source.relative_to(old)
            if target.is_dir() and not target.is_symlink():
                shutil.rmtree(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                ["cp", "-a", "--remove-destination", str(source), str(target)],
                check=True,
            )
    passwords = {}
    for system in (old, new):
        text = (system / "etc" / "shadow").read_text()
        passwords[system] = {line.split(":")[0]: line for line in text.splitlines()}
    passwords[new]["owner"] = passwords[old]["owner"]
    shadow = new / "etc" / "shadow"
    group = shadow.stat().st_gid
    files.write_text(shadow, "\n".join(passwords[new].values()) + "\n", 0o640)
    os.chown(shadow, -1, group)


def remove_system(disk: Path, system: str) -> None:
    if system:
        shutil.rmtree(folder(disk, system), ignore_errors=True)
        return
    if disk == Path("/"):
        raise RuntimeError("The first system is running")
    for name in FIRST_SYSTEM:
        path = disk / name
        if path.is_symlink():
            path.unlink()
        else:
            shutil.rmtree(path, ignore_errors=True)
    for path in (disk / "boot").iterdir():
        if not path.is_dir():
            path.unlink()


def remove_unfinished(disk: Path) -> None:
    """What an update leaves behind when the power fails halfway."""
    (disk / "systems" / "system.squashfs").unlink(missing_ok=True)
    shutil.rmtree(disk / "systems" / "new", ignore_errors=True)


def _make_room(disk: Path, current: str) -> None:
    """Remove every system except the one that works."""
    menu = StartMenu(disk)
    previous = menu.previous()
    if previous is not None:
        menu.choose(current, None)  # before it is gone
        os.sync()
        remove_system(disk, previous)
    systems = disk / "systems"
    systems.mkdir(mode=0o755, exist_ok=True)
    remove_unfinished(disk)
    for path in systems.iterdir():
        if path.is_dir() and path != folder(disk, current):
            shutil.rmtree(path, ignore_errors=True)


@contextlib.contextmanager
def paused() -> Iterator[None]:
    """Stop what writes logs and settings, so nothing is copied half finished."""
    listed = subprocess.run(
        ["systemctl", "list-units", "--plain", "--no-legend", "--state=active"]
        + ["--type=service", "secure-home-*"],
        capture_output=True,
        check=True,
        text=True,
    )
    names = {line.split()[0] for line in listed.stdout.splitlines()}
    names -= {"secure-home-control.service", "secure-home-kiosk.service"}
    subprocess.run(["systemctl", "stop", *names], check=True)
    try:
        yield
    except BaseException:
        subprocess.run(["systemctl", "start", *names])
        raise


def install(
    source: Path,
    manifest: dict[str, Any],
    disk: Path,
    needed: list[str],
    progress: Progress,
    pause: Callable[[], contextlib.AbstractContextManager[None]],
) -> None:
    """Write the new system and let the next start try it."""
    menu = StartMenu(disk)
    current = menu.current()
    old = folder(disk, current)
    check_newer(manifest, version(old)["build"])
    systems = disk / "systems"
    progress(0, "Making room")
    _make_room(disk, current)
    wanted = manifest["files"]
    unpacked = manifest["unpacked"]
    free = os.statvfs(disk).f_bavail * os.statvfs(disk).f_frsize
    missing = wanted["system.squashfs"]["size"] + unpacked + SPARE_BYTES - free
    if missing > 0:
        raise UpdateError(
            f"The drive is too full. The update needs {missing / 1000**3:.1f} GB more"
        )
    new = systems / "new"
    image = systems / "system.squashfs"
    try:
        size = wanted["system.squashfs"]["size"]
        copy_checked(
            source / "system.squashfs",
            image,
            wanted["system.squashfs"],
            lambda done: progress(round(35 * done / size), "Checking the files"),
        )
        new.mkdir(mode=0o755)
        _unpack(image, new, unpacked, progress)
        progress(91, "Copying the start-up files")
        kernel = manifest["kernel"]
        if not re.fullmatch(r"[\w.+-]+", kernel):
            raise UpdateError("This version can't be used for updates")
        for name in ("vmlinuz", "initrd.img"):
            target = new / "boot" / f"{name}-{kernel}"
            copy_checked(source / name, target, wanted[name])
        os.sync()
        system = f"/systems/{int(manifest['build'])}"
        progress(94, "Taking over your settings")
        with pause():
            keep_what_is_yours(old, new)
            progress(96, "Writing the last files")
            os.sync()
            new.rename(folder(disk, system))
            _try_next(disk, system, manifest["version"], needed)
    except (OSError, subprocess.CalledProcessError) as error:
        logger.warning("The update stopped: %s", error)
        raise UpdateError("The new version could not be written to the drive") from None
    finally:
        remove_unfinished(disk)
    progress(100, "Restarting")


def _try_next(disk: Path, system: str, name: str, needed: list[str]) -> None:
    menu = StartMenu(disk)
    menu.replace(folder(disk, system))
    note = {"state": "trial", "version": name, "needed": needed, "time": time.time()}
    files.write_json(disk / "systems" / "update.json", note)
    os.sync()
    menu.set_trial(system)
    os.sync()


# After the restart


def _runs(service: str) -> bool:
    return not subprocess.run(["systemctl", "--quiet", "is-active", service]).returncode


def _screen_works() -> bool:
    with contextlib.suppress(OSError):
        return time.time() - files.DASHBOARD.stat().st_mtime < 60
    return False


def what_works() -> list[str]:
    # Somebody pressed the button on the screen, so that works.
    return [service for service in IMPORTANT if _runs(service)] + ["screen"]


def _answers() -> bool:
    connection = http.client.HTTPConnection("127.0.0.1", 8080, timeout=20)
    try:
        connection.request("GET", "/api/overview")
        return connection.getresponse().status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def problem(needed: list[str]) -> str | None:
    """What doesn't work yet, out of what worked before the update."""
    for name in needed:
        if name == "screen":
            if not _screen_works():
                return "the dashboard did not open"
        elif not _runs(name):
            return f"{name.removesuffix('.service')} did not run"
    return None if _answers() else "the control center did not answer"


def check() -> None:
    """At every start: judge a new system, or note that it failed."""
    disk = whole_disk()
    menu = StartMenu(disk)
    remove_unfinished(disk)
    trial, _tried = menu.trial()
    if not trial:
        return
    note_file = disk / "systems" / "update.json"
    note = files.read_json(note_file, {"needed": [], "version": ""})
    running = running_system()
    if running != trial:
        # It was tried and didn't get to the end of this, or could not be tried.
        reason = note.get("reason") or "it did not finish starting"
        logger.warning("Version %s was not kept: %s", note["version"], reason)
        files.write_json(note_file, note | {"state": "failed", "reason": reason})
        menu.set_trial("")
        if SYSTEM_NAME.fullmatch(trial) and trial != menu.current():
            remove_system(disk, trial)
        return
    started, good, reason = time.monotonic(), 0, None
    while good < GOOD_CHECKS:
        time.sleep(CHECK_SECONDS)
        found = problem(note["needed"])
        good = 0 if found else good + 1
        reason = found or reason
        if found and time.monotonic() - started > GIVE_UP_SECONDS:
            logger.warning("Going back to the previous version: %s", reason)
            files.write_json(note_file, note | {"reason": reason})
            os.sync()
            subprocess.run(["systemctl", "reboot"], check=True)
            return
    menu.choose(trial, menu.current())
    menu.set_trial("")
    files.write_json(note_file, note | {"state": "done", "time": time.time()})
    os.sync()
    logger.info("Version %s works and will be kept", note["version"])


# The System page


class Updater:
    """Looks and installs in the background, so the page can show how far it is."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: dict[str, Any] = {"step": "idle"}

    def view(self) -> dict[str, Any]:
        disk = whole_disk()
        last = files.read_json(disk / "systems" / "update.json", {})
        shown = {key: last.get(key) for key in ("state", "version", "reason", "time")}
        installed = version(Path("/"))
        return self._state | {"installed": installed["version"], "last": shown}

    def look(self, _body: dict[str, Any]) -> None:
        self._start(self._look, {"step": "looking"})

    def install(self, _body: dict[str, Any]) -> None:
        self._start(self._install, {"step": "installing", "percent": 0, "doing": ""})

    def _start(self, work: Callable[[], None], state: dict[str, Any]) -> None:
        with self._lock:
            if self._state["step"] in ("looking", "installing", "restarting"):
                raise UpdateError("An update is already being worked on")
            if StartMenu(whole_disk()).trial()[0]:
                raise UpdateError("The last update is still being checked")
            self._state = state
        threading.Thread(target=self._run, args=(work,), daemon=True).start()

    def _run(self, work: Callable[[], None]) -> None:
        try:
            work()
        except UpdateError as error:
            self._state = {"step": "idle", "problem": str(error)}
        except Exception:
            logger.exception("The update failed")
            self._state = {"step": "idle", "problem": "The update did not work"}

    def _look(self) -> None:
        with found_update() as (_, manifest):
            check_newer(manifest, version(Path("/"))["build"])
            self._state = {"step": "found", "version": manifest["version"]}

    def _install(self) -> None:
        def progress(percent: int, doing: str) -> None:
            self._state = {"step": "installing", "percent": percent, "doing": doing}

        with found_update() as (source, manifest):
            install(source, manifest, whole_disk(), what_works(), progress, paused)
        self._state = {"step": "restarting"}
        subprocess.run(["systemctl", "--no-block", "reboot"], check=True)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if sys.argv[1:] == ["check"]:
        check()
    elif sys.argv[1:2] == ["installed"] and len(sys.argv) == 3:
        # Used by the installer: is this drive one of ours, and what is on it?
        found = installed(Path(sys.argv[2]))
        if found is None:
            sys.exit(1)
        print(found)
    elif sys.argv[1:2] == ["install"] and len(sys.argv) == 4:
        source, disk = map(Path, sys.argv[2:])

        def progress(percent: int, doing: str) -> None:
            print(f"XXX\n{percent}\n{doing}...\nXXX", flush=True)

        try:
            manifest = read_manifest(source)
            needed = ["secure-home-control.service", "screen"]
            install(source, manifest, disk, needed, progress, contextlib.nullcontext)
        except UpdateError as error:
            sys.exit(str(error))
    else:
        sys.exit("Use: check, installed <drive> or install <files> <drive>")


if __name__ == "__main__":
    main()
