"""Which company made a device, from the start of its address.

Uses the public list that Ubuntu installs with udev, so nothing is looked up on the
internet. Only an address that was given out by a maker says something. Phones make up
their own addresses to stay private, and those are left alone.
"""

import functools
import mmap
import re
from pathlib import Path

LIST = Path("/usr/lib/udev/hwdb.d/20-OUI.hwdb")
# Makers own blocks of three sizes. The smallest block is the most exact.
DIGITS = (9, 7, 6)


def made_up(address: str) -> bool:
    """Whether a Wi-Fi device chose this address by itself."""
    return bool(int(address[:2], 16) & 0b10)


def maker(address: str) -> str | None:
    digits = address.replace(":", "").upper()
    # Only the start is remembered. It is the same for thousands of devices.
    return _look_up(digits[: DIGITS[0]])


@functools.lru_cache(maxsize=512)
def _look_up(start: str) -> str | None:
    try:
        with (
            open(LIST, "rb") as file,
            mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as text,
        ):
            for size in DIGITS:
                entry = text.find(f"\nOUI:{start[:size]}*\n".encode())
                if entry >= 0:
                    break
            else:
                return None
            text.seek(entry + 1)
            text.readline()
            name = text.readline().decode(errors="replace").partition("=")[2]
    except (OSError, ValueError):  # not there, or empty
        return None
    return _short(name.strip()) or None


def _short(name: str) -> str:
    """Leave out what every company name ends with, and don't shout."""
    name = re.sub(r" *\(.*", "", name)
    ending = (
        r"[ ,.]*\b(co|corp|corporation|inc|incorporated|limited|llc|ltd|gmbh)\b\.?$"
    )
    while (shorter := re.sub(ending, "", name, flags=re.IGNORECASE)) != name:
        name = shorter
    words = name.strip(" ,.").split()
    if name.isupper():
        words = [word.capitalize() if len(word) > 3 else word for word in words]
    return " ".join(words)[:40]
