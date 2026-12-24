"""The silent mode switch shared by every sensor.

Silent mode stops sounds, pop-ups and phone alerts. Logging carries on.
"""

import json
import os
from pathlib import Path

PATH = Path("/var/lib/secure-home/silent.json")


def get() -> bool:
    try:
        return json.loads(PATH.read_text()).get("silent") is True
    except (OSError, ValueError, AttributeError):
        return False


def set(silent: bool) -> None:
    temporary = PATH.with_suffix(".tmp")
    temporary.write_text(json.dumps({"silent": bool(silent)}))
    temporary.chmod(0o644)  # sensors read it as another user
    os.replace(temporary, PATH)
