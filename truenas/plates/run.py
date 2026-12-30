"""Reads plates and faces for the laptop, with nothing to set up by hand.

run.py prepare   before Frigate: lay Secure-Home's changes over the official Frigate, and
                 write its settings
run.py look_after   next to Frigate: add new cameras, make the two accounts, and tell the
                 command center's page how it goes

The command center knows the laptop's address and shows the accounts. The two apps share
one small folder. make_app.py packs this file, setup.py and the changes into the app's text.
"""

import contextlib
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML

import setup

IMAGE_CODE = Path("/opt/frigate/frigate")
CODE = Path("/code")
MARK = ".secure-home"
SHARED = Path("/shared")
ACCOUNTS = Path("/config/secure-home-accounts.json")
FRIGATE = "http://frigate:5000/api"
# Frigate's own names for what an account may do
ROLES = {"laptop": "viewer", "owner": "admin"}
# No characters that are easy to mix up, because these get typed over.
LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
OURS = "vehicle_recognition"
STARTING_SECONDS = 15
LOOK_SECONDS = 60
# The laptop has the clips. Here they only need to last until it has read the results.
KEEP = {
    "  motion:\n    days: 7\n": "  motion:\n    days: 1\n",
    "  alerts:\n    retain:\n      days: 30\n": "  alerts:\n    retain:\n      days: 14\n",
    "  detections:\n    retain:\n      days: 30\n": (
        "  detections:\n    retain:\n      days: 14\n"
    ),
}


def changes() -> dict[str, Any]:
    folder = str(Path(__file__).parent / "changes.json")
    return json.loads(__loader__.get_data(folder))


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def changed_files(original: Path, wanted: dict[str, Any]) -> dict[str, str] | None:
    """The new text of each file, or None if this is not the Frigate they were made for."""
    found = {}
    for name, change in wanted.items():
        path = original / name
        old = path.read_text() if path.exists() else ""
        if sha256(old) != change["before"]:
            print(f"{name} is not the one that Secure-Home's changes were made for")
            return None
        lines = old.splitlines(keepends=True)
        # From the end, so that the earlier line numbers stay right
        for start, count, new in reversed(change["edits"]):
            lines[start : start + count] = new
        text = "".join(lines)
        if sha256(text) != change["after"]:
            print(f"The changes to {name} don't fit")
            return None
        found[name] = text
    return found


def lay_over() -> bool:
    """Put Frigate's code with our changes in its folder. Returns whether they fit.

    If they don't, Frigate runs as it is, and reads plates and faces less well.
    """
    wanted = changes()
    # Each start does it again, because the image may be another one now.
    files = changed_files(IMAGE_CODE, wanted)
    for path in CODE.iterdir():
        shutil.rmtree(path) if path.is_dir() else path.unlink()
    shutil.copytree(IMAGE_CODE, CODE, dirs_exist_ok=True)
    for name, text in (files or {}).items():
        path = CODE / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    (CODE / MARK).write_text("changed" if files is not None else "as it was")
    return files is not None


def is_changed() -> bool:
    return (CODE / MARK).read_text() == "changed"


def laptop_address() -> str | None:
    try:
        address = json.loads((SHARED / "laptop.json").read_text())["address"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if isinstance(address, str) and re.fullmatch(r"[\d.]{7,15}", address):
        return address
    return None


def follow_laptop(address: str) -> bool:
    """Use the laptop's new address for the cameras that are already here."""
    if not setup.CONFIG.exists():
        return False
    old = setup.CONFIG.read_text()
    new = re.sub(
        rf"http://[\d.]+:{setup.BRIDGE_PORT}/",
        f"http://{address}:{setup.BRIDGE_PORT}/",
        old,
    )
    if new != old:
        setup.write(new)
    return new != old


def write_settings(tries: int) -> bool:
    """Returns whether Frigate has to start again."""
    address = laptop_address()
    moved = bool(address) and follow_laptop(address)
    environment = {"PLATES_AND_FACES": "on", "NETBOOK": address or ""}
    # Only our own Frigate knows this one, and the other would not start with it.
    ours = is_changed()
    if not ours and OURS in setup.READERS:
        setup.READERS.remove(OURS)
    changed = setup.update(environment, tries)
    if not ours:
        editor = YAML()
        config = editor.load(setup.CONFIG.read_text())
        if config.pop(OURS, None) is not None:
            text = io.StringIO()
            editor.dump(config, text)
            setup.write(text.getvalue())
    return moved or changed


def tell_page(data: dict[str, Any]) -> None:
    temporary = SHARED / "plates.tmp"
    temporary.touch(0o600)
    temporary.write_text(json.dumps(data))
    temporary.replace(SHARED / "plates.json")


def prepare() -> None:
    for old, new in KEEP.items():
        setup.BASE_CONFIG = setup.BASE_CONFIG.replace(old, new)
    tell_page({"ready": False, "problem": None})
    try:
        print("With" if lay_over() else "Without", "Secure-Home's changes to Frigate")
        write_settings(tries=2)
    except setup.SetupError as error:
        tell_page({"ready": False, "problem": str(error)})
        sys.exit(f"Setup stopped: {error}")


def ask(method: str, path: str, body: dict[str, str] | None = None) -> Any:
    request = urllib.request.Request(
        f"{FRIGATE}/{path}",
        json.dumps(body).encode() if body else None,
        {"Content-Type": "application/json"},
        method=method,
    )
    with urllib.request.urlopen(request, timeout=20) as answer:
        text = answer.read().decode()
    return json.loads(text) if text[:1] in ("{", "[") else text


def accounts() -> dict[str, str]:
    """Make the accounts for the laptop and the owner, once."""
    try:
        passwords = json.loads(ACCOUNTS.read_text())
    except (OSError, ValueError):
        passwords = {}
    there = {user["username"] for user in ask("GET", "users")}
    for name, role in ROLES.items():
        if name in there and name in passwords:
            continue
        if name in there:
            ask("DELETE", f"users/{name}")
        letters = [secrets.choice(LETTERS) for _ in range(16)]
        password = "-".join("".join(letters[at : at + 4]) for at in range(0, 16, 4))
        # Saved first, so that no account has a password that nobody knows
        ACCOUNTS.touch(0o600)
        ACCOUNTS.write_text(json.dumps(passwords | {name: password}))
        ask("POST", "users", {"username": name, "password": password, "role": role})
        passwords[name] = password
        print(f"Made the account {name}")
    return passwords


def camera_names() -> list[str]:
    config = YAML(typ="safe").load(setup.CONFIG.read_text()) or {}
    return sorted(config.get("cameras") or {})


def step() -> bool:
    """One look. Returns whether Frigate answers."""
    try:
        ask("GET", "version")
    except OSError:
        tell_page({"ready": False, "problem": None})
        return False
    passwords = accounts()
    if write_settings(tries=1):
        print("The settings changed, so Frigate starts again")
        ask("POST", "restart")
    tell_page(
        {
            "ready": True,
            "cameras": camera_names(),
            "user": "laptop",
            "password": passwords["laptop"],
            "owner_password": passwords["owner"],
        }
    )
    return True


def look_after() -> None:
    said = ""
    while True:
        words = io.StringIO()
        ready = False
        with contextlib.redirect_stdout(words):
            try:
                ready = step()
            except (OSError, ValueError, setup.SetupError) as error:
                print(f"That didn't work, and is tried again: {error}")
        # The same words every minute would hide the rest.
        if words.getvalue() != said:
            said = words.getvalue()
            print(said, end="", flush=True)
        time.sleep(LOOK_SECONDS if ready else STARTING_SECONDS)


def main() -> None:
    os.umask(0o022)
    {"prepare": prepare, "look_after": look_after}[os.environ["RUN"]]()
