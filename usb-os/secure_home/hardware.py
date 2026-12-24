"""Decide what this computer is strong enough to run.

Prints the suggested mode and the reason: python3 -m secure_home.hardware
"""

import re
from pathlib import Path

# A "4 GB" computer reports less, because graphics and firmware keep some.
MIN_FULL_MB = 3400


def suggest_mode(cpuinfo: str, meminfo: str) -> tuple[str, str]:
    flags = set()
    if match := re.search(r"^flags\s*:(.*)$", cpuinfo, re.MULTILINE):
        flags = set(match[1].split())
    match = re.search(r"^MemTotal:\s*(\d+) kB", meminfo, re.MULTILINE)
    memory_mb = int(match[1]) // 1024 if match else 0

    missing = [name.upper() for name in ("avx", "avx2") if name not in flags]
    if missing:
        return (
            "lite",
            f"the processor has no {' or '.join(missing)}, which Frigate needs",
        )
    if memory_mb < MIN_FULL_MB:
        return "lite", f"it has {memory_mb} MB of memory and Frigate needs about 4 GB"
    return "full", "the processor and memory can run Frigate"


def processor_name(cpuinfo: str) -> str:
    match = re.search(r"^model name\s*:\s*(.*)$", cpuinfo, re.MULTILINE)
    return match[1] if match else "unknown processor"


if __name__ == "__main__":
    cpuinfo = Path("/proc/cpuinfo").read_text()
    mode, reason = suggest_mode(cpuinfo, Path("/proc/meminfo").read_text())
    print(mode, processor_name(cpuinfo), reason, sep="\n")
