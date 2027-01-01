"""Runs the laptop's programs in the TrueNAS app, in the place of systemd.

Started by command/station.py. The programs find their folders where the laptop has them.
They are links into one volume, so that everything outlives an update of the app. Other
parts of the app reach them through one door, which wants the key in the shared folder.
"""

import asyncio
import contextlib
import json
import os
import pwd
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent
STATE = Path("/state")
SHARED = Path("/shared")
RUN = Path("/run/secure-home")
ETC = Path("/etc/secure-home")
VAR = Path("/var/lib")
CLIPS = Path("/srv/secure-home/clips")
# In memory, and shared with the page's program, which says who may use the cameras
LEASE = Path("/lease")
BOOT = Path("/proc/sys/kernel/random/boot_id")
PAUSED = RUN / "paused"
ORDERS = "/run/secure-home-orders.sock"
USER = "secure-home"
DOOR = 18790
TELL_SECONDS = 60
AGAIN_SECONDS = 5
STOP_SECONDS = 10
GUARD_SECONDS = 0.25
LET_GO_SECONDS = 2


@dataclass
class Service:
    module: str
    user: str | None = None
    # Which ways to run it belongs to. Empty for all of them.
    ways: tuple[str, ...] = ()
    needs: Path | None = None
    # Connects to the cameras, which only one computer may do
    cameras: bool = False
    words: tuple[str, ...] = ()
    program: subprocess.Popen | None = None
    wanted: bool = True
    failed: bool = False
    again_at: float = field(default=0.0)


SERVICES = {
    "control": Service("secure_home.control"),
    "phones": Service("secure_home.phones", USER),
    "incidents": Service("secure_home.incidents"),
    "clips": Service(
        "secure_home.clips_only",
        USER,
        ("lite",),
        needs=ETC / "tapo.yml",
        cameras=True,
    ),
    "bridge": Service(
        "tapo_bridge",
        USER,
        ("helped",),
        needs=ETC / "tapo.yml",
        words=(str(ETC / "tapo.yml"), str(CLIPS)),
        cameras=True,
    ),
    "copies": Service("secure_home.copies", USER, needs=ETC / "copies.json"),
}
_changing = threading.RLock()
_said_using: bool | None = None


def make_places() -> None:
    """The user, and the folders where the programs look for their files."""
    if USER not in {one.pw_name for one in pwd.getpwall()}:
        subprocess.run(["groupadd", "--system", USER], check=True)
        subprocess.run(
            ["useradd", "--system", "--gid", USER, "--no-create-home", USER], check=True
        )
    os.umask(0o022)
    for place, owner, mode in (
        (ETC, "root", 0o755),
        (VAR / "secure-home", "root", 0o755),
        (VAR / "secure-home-phones", USER, 0o700),
        (VAR / "secure-home-incidents", "root", 0o710),
        (VAR / "secure-home-copies", USER, 0o700),
    ):
        kept = STATE / place.name if place != ETC else STATE / "etc"
        kept.mkdir(parents=True, exist_ok=True)
        shutil.chown(kept, owner, USER)
        kept.chmod(mode)
        if not place.is_symlink():
            place.parent.mkdir(parents=True, exist_ok=True)
            place.symlink_to(kept)
    CLIPS.mkdir(parents=True, exist_ok=True)
    for folder in (CLIPS.parent, CLIPS):
        shutil.chown(folder, USER, USER)
    for folder, owner, mode in (
        (RUN, "root", 0o755),
        (RUN / "kiosk", "root", 0o755),
        (RUN / "alerts", "root", 0o2770),
        (Path("/run/secure-home-phones"), USER, 0o700),
        (Path("/run/secure-home-copies"), USER, 0o700),
    ):
        folder.mkdir(parents=True, exist_ok=True)
        shutil.chown(folder, owner, USER)
        folder.chmod(mode)
    wake = RUN / "wake"
    wake.touch()
    shutil.chown(wake, "root", USER)
    wake.chmod(0o664)
    make_tools()


def make_tools() -> None:
    """Commands that the laptop has and this small system does not."""
    tools = Path("/usr/local/bin")
    sys.path.insert(0, str(HERE / "lib"))
    import imageio_ffmpeg

    for name, target in (
        ("ffmpeg", Path(imageio_ffmpeg.get_ffmpeg_exe())),
        ("ffprobe", HERE / "tools/ffprobe"),
        ("systemctl", HERE / "tools/systemctl"),
    ):
        target.chmod(0o755)
        link = tools / name
        link.unlink(missing_ok=True)
        link.symlink_to(target)
    # The laptop has a Python of its own for what talks to cameras.
    python = Path("/opt/secure-home/venv/bin/python")
    python.parent.mkdir(parents=True, exist_ok=True)
    python.unlink(missing_ok=True)
    python.symlink_to(sys.executable)


def read_networks() -> None:
    """What this computer is, and where it looks for cameras."""
    told = json.loads((SHARED / "run-cameras.json").read_text())
    networks = [one for one in told.get("networks", []) if isinstance(one, str)]
    settings = {
        "networks": networks,
        "max_gb": int(os.environ.get("RECORDINGS_GB", 100)),
        "keep_days": int(os.environ.get("RECORDINGS_DAYS", 30)),
    }
    write(ETC / "nas.json", json.dumps(settings), 0o644)


def first_settings() -> None:
    read_networks()
    path = ETC / "settings.json"
    if not path.exists():
        # The TrueNAS has no Wi-Fi or Bluetooth to listen with.
        write(path, json.dumps({"mode": "lite", "wifi": {"enabled": False}}), 0o640)
        shutil.chown(path, "root", USER)
    (ETC / "ready").touch()


def write(path: Path, text: str, mode: int) -> None:
    temporary = path.with_name(path.name + ".new")
    temporary.write_text(text)
    temporary.chmod(mode)
    temporary.replace(path)


def environment() -> dict[str, str]:
    kept = {name: os.environ[name] for name in ("PATH", "TZ") if name in os.environ}
    paths = f"{HERE}:{HERE / 'lib'}"
    return kept | {"PYTHONPATH": paths, "HOME": "/tmp", "PYTHONUNBUFFERED": "1"}


def tapo_password() -> dict[str, str]:
    """The same file as on the laptop, where systemd reads it."""
    try:
        text = (ETC / "tapo.env").read_text()
    except FileNotFoundError:
        return {}
    saved = re.fullmatch(r'TAPO_PASSWORD="(.*)"\n?', text)
    if not saved:
        return {}
    return {"TAPO_PASSWORD": re.sub(r'\\([\\"$`])', r"\1", saved[1])}


def way_to_run() -> str:
    try:
        settings = json.loads((ETC / "settings.json").read_text())
    except (OSError, ValueError):
        settings = {}
    return "helped" if settings.get("server") else "lite"


def may_use_cameras() -> bool:
    """Whether the page's program said so a moment ago. See command/standby.py."""
    try:
        lease = json.loads((LEASE / "lease.json").read_text())
        return (
            lease["boot"] == BOOT.read_text().strip()
            and time.monotonic() < lease["until"]
        )
    except (OSError, ValueError, KeyError, TypeError):
        return False


def say_using(using: bool) -> None:
    global _said_using
    if using == _said_using:
        return
    _said_using = using
    temporary = LEASE / "using.tmp"
    temporary.write_text(json.dumps({"using": using}))
    temporary.replace(LEASE / "using.json")


def guard() -> None:
    """Let go of the cameras the moment another computer may have them."""
    while True:
        time.sleep(GUARD_SECONDS)
        allowed = may_use_cameras()
        if allowed == PAUSED.exists():
            if allowed:
                PAUSED.unlink()
            else:
                PAUSED.touch()
        if allowed:
            continue
        for service in SERVICES.values():
            program = service.program
            if service.cameras and program and program.poll() is None:
                print("Another computer runs the cameras now", flush=True)
                program.terminate()
                try:
                    program.wait(LET_GO_SECONDS)
                except subprocess.TimeoutExpired:
                    program.kill()
                    program.wait()
        with _changing:  # nothing is being started now
            if not any(s.cameras and running(s) for s in SERVICES.values()):
                say_using(False)


def may_run(service: Service) -> bool:
    if service.cameras and not may_use_cameras():
        return False
    if service.ways and way_to_run() not in service.ways:
        return False
    return service.needs is None or service.needs.exists()


def start(service: Service) -> None:
    more = (
        tapo_password()
        if service.module in ("tapo_bridge", "secure_home.clips_only")
        else {}
    )
    who = {}
    if service.user:
        # The phones, and what comes from a camera, never meet administrator rights.
        who = {"user": service.user, "group": service.user, "extra_groups": []}
    else:
        who = {"group": USER, "extra_groups": []}
    service.program = subprocess.Popen(
        [sys.executable, "-m", service.module, *service.words],
        env=environment() | more,
        cwd=HERE,
        umask=0o077 if service.module != "secure_home.control" else 0o022,
        **who,
    )


def stop(service: Service) -> None:
    program, service.program = service.program, None
    if program is None or program.poll() is not None:
        return
    program.terminate()
    try:
        program.wait(STOP_SECONDS)
    except subprocess.TimeoutExpired:
        program.kill()
        program.wait()


def look_after(now: float) -> None:
    """Start what should run, and start again what has ended."""
    with _changing:
        for name, service in SERVICES.items():
            program = service.program
            if program is not None and program.poll() is not None:
                service.program = None
                service.failed = program.returncode not in (0, -signal.SIGTERM)
                service.again_at = now + AGAIN_SECONDS
                if service.failed:
                    print(f"{name} ended and starts again", flush=True)
            should = service.wanted and may_run(service)
            if service.program is None and should and now >= service.again_at:
                if service.cameras:
                    # First say so, then look again. In the other order, the page's
                    # program could hand the cameras out between the two.
                    say_using(True)
                    if not may_use_cameras():
                        say_using(False)
                        continue
                start(service)
            elif service.program is not None and not should:
                stop(service)


def order(words: list[str]) -> str:
    """What the programs ask of systemctl."""
    words = [word for word in words if word != "--no-block"]
    if not words:
        return ""
    action, names = words[0], [one.removesuffix(".service") for one in words[1:]]
    with _changing:
        if action == "show":
            return "\n\n".join(
                f"Id=secure-home-{name}.service\nActiveState={state(service)}\n"
                f"SubState={'auto-restart' if service.failed and not running(service) else 'dead'}"
                for name, service in SERVICES.items()
                if service.wanted and may_run(service)
            )
        chosen = [
            SERVICES[short]
            for name in names
            if (short := name.removeprefix("secure-home-")) in SERVICES
        ]
        if action == "is-active":
            return state(chosen[0]) if chosen else "inactive"
        if action in ("restart", "try-restart", "stop"):
            for service in chosen:
                stop(service)
        if action in ("start", "restart", "stop"):
            for service in chosen:
                service.wanted = action != "stop"
                service.again_at, service.failed = 0.0, False
    return ""


def running(service: Service) -> bool:
    return service.program is not None and service.program.poll() is None


def state(service: Service) -> str:
    return "active" if running(service) else "inactive"


def take_orders() -> None:
    """Only programs in this container with administrator rights can ask here."""
    Path(ORDERS).unlink(missing_ok=True)
    door = socket.socket(socket.AF_UNIX)
    door.bind(ORDERS)
    os.chmod(ORDERS, 0o600)
    door.listen()
    while True:
        caller, _ = door.accept()
        with caller:
            try:
                caller.settimeout(5)
                words = json.loads(caller.makefile().readline())
                caller.sendall(order(words).encode())
            except (OSError, ValueError) as error:
                print(f"An order was not understood: {error}", flush=True)


def tell(key: str) -> None:
    names = [name for name, one in SERVICES.items() if one.failed]
    problem = f"Not running: {', '.join(names)}" if names else None
    told = {"state": "on", "problem": problem, "key": key}
    temporary = SHARED / "station.tmp"
    temporary.touch(0o600)
    temporary.write_text(json.dumps(told))
    temporary.replace(SHARED / "station.json")


def open_door(key: str) -> None:
    from secure_home.windows_link import Door

    places = {
        b"control": ("127.0.0.1", 8080),
        b"phones": ("127.0.0.1", 8790),
        b"bridge": ("127.0.0.1", 8710),
    }

    async def run() -> None:
        door = Door(key, places)
        server = await asyncio.start_server(door.enter, "", DOOR)
        async with server:
            await server.serve_forever()

    asyncio.run(run())


def main() -> None:
    make_places()
    first_settings()
    sys.path.insert(0, str(HERE))
    key = secrets.token_urlsafe(32)

    def end(*_: Any) -> None:
        with _changing:
            for service in SERVICES.values():
                stop(service)
        os._exit(0)

    signal.signal(signal.SIGTERM, end)
    signal.signal(signal.SIGINT, end)
    say_using(False)
    PAUSED.touch()
    threading.Thread(target=guard, daemon=True).start()
    threading.Thread(target=take_orders, daemon=True).start()
    threading.Thread(target=open_door, args=(key,), daemon=True).start()
    print("This TrueNAS runs the cameras", flush=True)
    told_at, told_failed = -TELL_SECONDS, None
    while True:
        now = time.monotonic()
        look_after(now)
        failed = [one.failed for one in SERVICES.values()]
        if now - told_at >= TELL_SECONDS or failed != told_failed:
            tell(key)
            told_at, told_failed = now, failed
            with contextlib.suppress(OSError, ValueError):
                read_networks()  # The page may have learned another one.
        time.sleep(0.5)


if __name__ == "__main__":
    main()
