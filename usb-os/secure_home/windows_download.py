"""Turns what "docker pull" prints into a percentage for the screen.

docker pull IMAGE | python3 -m secure_home.windows_download FILE
"""

import re
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path

from . import files

# Each part of the image is downloaded and then unpacked.
STEPS = {
    "Pulling fs layer": 0,
    "Download complete": 1,
    "Pull complete": 2,
    "Already exists": 2,
}


def percentages(lines: Iterable[str]) -> Iterator[int]:
    parts: dict[str, int] = {}
    for line in lines:
        if match := re.match(r"([0-9a-f]{12}): (.+?)\s*$", line):
            if match[2] in STEPS:
                parts[match[1]] = STEPS[match[2]]
                yield round(100 * sum(parts.values()) / (2 * len(parts)))


def main() -> None:
    target = Path(sys.argv[1])
    files.write_json(target, {"percent": 0})
    for percent in percentages(sys.stdin):
        files.write_json(target, {"percent": percent})


if __name__ == "__main__":
    main()
