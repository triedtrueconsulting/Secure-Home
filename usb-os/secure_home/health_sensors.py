"""What this computer's own hardware says about itself. Nothing here is estimated.

Inside the Windows app most of it is missing, because Windows does not pass it on.
"""

import os
import re
import subprocess
from pathlib import Path
from typing import Any

SYS = Path("/sys")
PROC = Path("/proc")
PROCESSORS = ("coretemp", "k10temp", "zenpower", "cpu_thermal", "soc_thermal")
DRIVES = ("nvme", "drivetemp")
# A sensor that is not connected can report nonsense.
BELIEVABLE = range(-60, 151)


def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def _degrees(path: Path) -> int | None:
    text = _read(path)
    if not re.fullmatch(r"-?\d+", text):
        return None
    value = round(int(text) / 1000)
    return value if value in BELIEVABLE else None


def _hottest(names: tuple[str, ...]) -> dict[str, Any] | None:
    found = []
    for chip in SYS.glob("class/hwmon/*"):
        if _read(chip / "name") not in names:
            continue
        for sensor in chip.glob("temp*_input"):
            now = _degrees(sensor)
            if now is not None:
                limit = _degrees(chip / sensor.name.replace("input", "crit"))
                found.append({"now": now, "limit": limit if (limit or 0) > 0 else None})
    return max(found, key=lambda one: one["now"], default=None)


def processor() -> dict[str, Any] | None:
    """The hottest part of the processor, and the limit its maker gave it."""
    if found := _hottest(PROCESSORS):
        return found
    zones = [
        _degrees(zone / "temp")
        for zone in SYS.glob("class/thermal/thermal_zone*")
        if _read(zone / "type") in ("x86_pkg_temp", "cpu-thermal", "cpu_thermal")
    ]
    known = [one for one in zones if one is not None]
    return {"now": max(known), "limit": None} if known else None


def drive() -> dict[str, Any] | None:
    return _hottest(DRIVES)


def drive_wear() -> int | None:
    """How much of its writing life a built-in memory chip (eMMC) has used, in percent.

    It only says so in steps of ten, so this is the upper end of the step.
    """
    used = []
    for device in SYS.glob("block/mmcblk*/device"):
        steps = re.findall(r"0x([0-9a-fA-F]{2})", _read(device / "life_time"))
        used += [int(step, 16) * 10 for step in steps]
    return min(max(used), 100) if any(used) else None


def drive_errors() -> int:
    """Faults that Linux has found in its own drives since they were set up."""
    counts = (_read(path) for path in SYS.glob("fs/ext4/*/errors_count"))
    return sum(int(count) for count in counts if count.isdigit())


def memory() -> dict[str, float] | None:
    found = dict(re.findall(r"^(\w+):\s+(\d+) kB", _read(PROC / "meminfo"), re.M))
    if not {"MemTotal", "MemAvailable"} <= found.keys():
        return None
    total, free = int(found["MemTotal"]), int(found["MemAvailable"])
    return {
        "total_gb": round(total * 1024 / 1e9, 1),
        "used_percent": round(100 * (total - free) / total),
    }


def busy_percent() -> int:
    """How much work waited for the processor in the past 15 minutes. 100 is full."""
    return round(100 * os.getloadavg()[2] / (os.cpu_count() or 1))


def running_since(now: float) -> float | None:
    uptime = _read(PROC / "uptime").split()
    return now - float(uptime[0]) if uptime else None


def broken_programs() -> list[str]:
    """Secure-Home's own programs that stopped with an error."""
    try:
        listing = subprocess.run(
            ["systemctl", "show", "-p", "Id,ActiveState,SubState", "secure-home-*"],
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    found = []
    for unit in listing.strip().split("\n\n"):
        about = dict(line.split("=", 1) for line in unit.splitlines() if "=" in line)
        failed = about.get("ActiveState") == "failed"
        if failed or about.get("SubState") == "auto-restart":
            name = about.get("Id", "").removeprefix("secure-home-")
            found.append(name.removesuffix(".service"))
    return sorted(found)
