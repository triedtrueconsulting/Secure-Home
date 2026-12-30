"""Finds a TV on the HDMI port, and decides what each screen of the laptop shows."""

import re
from dataclasses import dataclass, field
from pathlib import Path

CONNECTORS = Path("/sys/class/drm")
# What the kernel and X call a laptop's own screen
OWN_SCREENS = ("eDP", "LVDS", "DSI")
# Sharp enough for a TV. This laptop's graphics chip would be too slow for 4K.
TV_MODES = ("1920x1080", "1280x720")

OUTPUT = re.compile(
    r"^(\S+) (connected|disconnected)(?: primary)?(?: (\d+)x(\d+)\+(\d+)\+(\d+))?"
)
MODE = re.compile(r"^\s+(\d+x\d+)\s")


@dataclass
class Output:
    """A connector as xrandr lists it. The area is x, y, width and height."""

    name: str
    connected: bool
    area: tuple[int, int, int, int] | None = None
    modes: list[str] = field(default_factory=list)


def tv_connected(folder: Path = CONNECTORS) -> bool:
    """Whether a TV is on the HDMI port of a laptop.

    A computer without a screen of its own needs its HDMI screen for the dashboard,
    or nobody could change a setting there.
    """
    names = set()
    for path in folder.glob("card*-*/status"):
        try:
            if path.read_text().strip() == "connected":
                names.add(path.parent.name.split("-", 1)[1])
        except OSError:
            continue  # unplugged this moment
    return any(name.startswith("HDMI") for name in names) and any(
        name.startswith(OWN_SCREENS) for name in names
    )


def outputs(listed: str) -> list[Output]:
    """The connectors in what xrandr prints."""
    found: list[Output] = []
    for line in listed.splitlines():
        if match := OUTPUT.match(line):
            width, height, x, y = match.groups()[2:]
            area = (int(x), int(y), int(width), int(height)) if width else None
            found.append(Output(match[1], match[2] == "connected", area))
        elif found and (match := MODE.match(line)):
            found[-1].modes.append(match[1])
    return found


def own_screen(found: list[Output]) -> Output | None:
    return next(
        (one for one in found if one.connected and one.name.startswith(OWN_SCREENS)),
        None,
    )


def tv(found: list[Output]) -> Output | None:
    return next(
        (one for one in found if one.connected and one.name.startswith("HDMI")), None
    )


def arrange(found: list[Output], use_tv: bool) -> list[str] | None:
    """What to tell xrandr, or None if a screen it needs is missing.

    The two screens stand side by side instead of showing the same.
    """
    own, television = own_screen(found), tv(found)
    if own is None or (use_tv and television is None):
        return None
    orders = ["--output", own.name, "--auto", "--primary", "--pos", "0x0"]
    for one in found:
        if one is own:
            continue
        orders += ["--output", one.name]
        if not use_tv or one is not television:
            orders.append("--off")
            continue
        mode = next((mode for mode in TV_MODES if mode in one.modes), None)
        orders += ["--mode", mode] if mode else ["--auto"]
        orders += ["--right-of", own.name]
    return orders
