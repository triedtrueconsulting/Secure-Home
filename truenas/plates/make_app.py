"""Write the text of the TrueNAS app that reads plates and faces.

    python3 truenas/plates/make_app.py [output-file]

It holds Secure-Home's changes to Frigate instead of a whole copy, because TrueNAS
refuses a message of more than 64 KB. They fit the official image of one version, and
run.py checks that before it uses them. Needs git, with the history.
"""

import difflib
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent / "command"))
from make_app import fill, pack

# The commit that brought this version of Frigate in, before any change of ours
BASE = "a50ed47cf"
BASE_VERSION = "0.18.4"
MAIN = "import run\n\nrun.main()\n"


def git(*command: str) -> str:
    done = subprocess.run(
        ["git", *command], cwd=ROOT, check=True, capture_output=True, text=True
    )
    return done.stdout


def change(before: str, after: str) -> dict[str, Any]:
    old, new = before.splitlines(keepends=True), after.splitlines(keepends=True)
    matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
    return {
        "before": hashlib.sha256(before.encode()).hexdigest(),
        "after": hashlib.sha256(after.encode()).hexdigest(),
        "edits": [
            [a, b - a, new[c:d]]
            for kind, a, b, c, d in matcher.get_opcodes()
            if kind != "equal"
        ],
    }


def changes() -> dict[str, Any]:
    names = git(
        "diff", "--name-status", "--no-renames", BASE, "--", "frigate", "migrations"
    ).splitlines()
    found = {}
    for line in names:
        status, name = line.split("\t")
        if name.startswith("frigate/test/"):
            continue
        if status not in ("A", "M") or not name.startswith("frigate/"):
            sys.exit(f"This app can't carry a change like this yet: {line}")
        before = "" if status == "A" else git("show", f"{BASE}:{name}")
        found[name.removeprefix("frigate/")] = change(before, (ROOT / name).read_text())
    return found


def app_text() -> str:
    contents = {
        "__main__.py": MAIN.encode(),
        "run.py": (HERE / "run.py").read_bytes(),
        "setup.py": (HERE.parent / "app/setup.py").read_bytes(),
        "changes.json": json.dumps(changes(), separators=(",", ":")).encode(),
    }
    return fill(HERE / "app.yaml", pack(contents))


if __name__ == "__main__":
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "secure-home-plates-faces.yaml")
    out.write_text(app_text())
    print(out)
