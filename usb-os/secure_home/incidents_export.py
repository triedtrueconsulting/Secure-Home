"""Puts one saved incident on a USB stick, as a single file for the police.

Inside the Windows app it goes in a folder of the PC instead. On a TrueNAS the browser
downloads it, because a USB stick would be in another room.

The files inside are the copies made when the incident was saved, unchanged,
with a checksum for each. The report says where every time came from and which
ones were corrected.
"""

import csv
import html
import io
import json
import logging
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import files, incidents_profile, windows
from . import incidents_store as stores
from .incidents import FACE, evidence_of, folder_of
from .incidents_score import Signal
from .incidents_store import Store, place_of

logger = logging.getLogger(__name__)

# How Linux names each file system a USB stick is likely to have
FILE_SYSTEMS = {"vfat": "vfat", "exfat": "exfat", "ntfs": "ntfs3", "ext4": "ext4"}
SOURCES = {
    "camera": "Camera, noticed by Frigate",
    "tapo": "Tapo camera, recorded clip",
    "wifi": "Wi-Fi sensor",
    "bluetooth": "Bluetooth sensor",
}
DISTANCES = {"near": "near", "medium": "medium distance", "far": "far"}


def describe(signal: Signal, names: bool, band: bool = True) -> str:
    """What a sensor noticed, in words that claim no more than it can know."""
    data = signal.data
    if signal.kind == "radio" or data.get("what") in ("hotspot", "camera"):
        return data["title"]
    if signal.kind == "device":
        if signal.known:
            return f"{signal.known}'s device" if names else "A known person's device"
        count = data.get("count") or 1
        what = "Unknown device" if count == 1 else f"{count} unknown signals"
        if band and data.get("distance"):
            what += f", {DISTANCES[data['distance']]}"
        if names and data.get("enrolled"):
            what += f". Also there: {', '.join(data['enrolled'])}"
        return what
    if signal.kind == "vehicle":
        looks = " ".join(
            str(data[key]) for key in ("color", "make", "model") if data.get(key)
        )
        details = [looks, str(data.get("type", "")).replace("_", " ")]
        trailer = data.get("trailer")
        if trailer in ("livestock", "other"):
            details.append("livestock trailer" if trailer == "livestock" else "trailer")
        if data.get("logo"):
            details.append(f"{data['logo'].replace('_', ' ')} logo")
        if not signal.known and not data.get("plate"):
            details.append("plate not read")
        who = "Vehicle, unfamiliar" if data.get("plate") else "Vehicle"
        if signal.known:
            who = signal.known if names else "A known vehicle"
        return ", ".join([who, *(d for d in details if d)])
    if signal.kind == "person":
        if signal.known:
            return signal.known if names else "A known person"
        return "Unknown person"
    if signal.kind == "equipment":
        change = "went quiet" if data.get("what") == "missing" else "may have moved"
        return f"{data.get('name') or 'Equipment'} {change}"
    if signal.kind == "animal":
        return data["label"].capitalize()
    return {
        "motion": "Movement",
        "offline": "Sensor stopped answering",
        "marker": "Recording kept because of an unknown device",
    }[signal.kind]


# USB sticks


# Next to the recordings, where Windows shows it
PC_FOLDER = "For the police"
# On a TrueNAS: the browser asks for the file itself
DOWNLOAD = "download"
# Each one takes as much room as its clips until it is sent.
_packing = threading.Lock()


def drives() -> list[dict[str, str]]:
    """USB sticks that can be written to. Never the one this system runs from."""
    if files.on_nas():
        return [{"path": DOWNLOAD, "kind": DOWNLOAD, "name": "This device"}]
    if told := windows.host():
        if not windows.valid_storage(told["storage"]):
            return []
        folder = Path(told["storage"]).with_name(PC_FOLDER)
        return [{"path": str(folder), "kind": "pc", "name": f"{PC_FOLDER} (this PC)"}]
    result = subprocess.run(
        ["lsblk", "--json", "-o", "PATH,TRAN,FSTYPE,LABEL,SIZE,MOUNTPOINTS,RO"],
        capture_output=True,
        text=True,
    )
    try:
        disks = json.loads(result.stdout)["blockdevices"]
    except (ValueError, KeyError):
        return []
    found = []
    for disk in disks:
        parts = disk.get("children") or [disk]
        in_use = any(mount for part in (disk, *parts) for mount in part["mountpoints"])
        if disk["tran"] != "usb" or in_use:
            continue
        found += [
            {
                "path": part["path"],
                "kind": FILE_SYSTEMS[part["fstype"]],
                "name": f"{part['label'] or 'USB stick'} ({part['size']})",
            }
            for part in parts
            if part["fstype"] in FILE_SYSTEMS and not part["ro"]
        ]
    return found


def copy_to_drive(store: Store, incident: Any, drive: str, names: bool) -> None:
    row = store.incident(incident)
    if row is None or not row["saved"]:
        raise ValueError("Keep the incident first, so its files are copied")
    with _opened(drive) as folder:
        target = _free_name(folder, row)
        try:
            write(store, row, target, names)
        except OSError:
            target.unlink(missing_ok=True)
            raise


def copy_case(
    store: Store, case: sqlite3.Row, linked: list[sqlite3.Row], drive: str, names: bool
) -> None:
    """Put a case on a USB stick: one page about it, and each incident's own file."""
    with _opened(drive) as stick:
        day = time.strftime("%Y-%m-%d")
        name = f"Secure-Home case {case['id']}, {day}"
        folder, number = stick / name, 2
        while folder.exists():
            folder, number = stick / f"{name} ({number})", number + 1
        folder.mkdir()
        try:
            _write_case(store, case, linked, folder, names)
        except OSError:
            shutil.rmtree(folder, ignore_errors=True)
            raise


def _write_case(
    store: Store,
    case: sqlite3.Row,
    linked: list[sqlite3.Row],
    folder: Path,
    names: bool,
) -> None:
    chosen, now = stores.settings(), time.time()
    listed = []
    for row in linked:
        target = _free_name(folder, row)
        write(store, row, target, names)
        signals = placed_signals(store, row["id"], chosen, now)
        listed.append((row, target.name, _profile_table(signals, names, now)))
    (folder / "case.html").write_text(_case_page(case, listed))


@contextmanager
def packed(store: Store, kind: str, number: int, names: bool) -> Iterator[Path]:
    """The copy for the police as one file, which is gone afterwards."""
    with _packing, tempfile.TemporaryDirectory(dir=stores.FOLDER) as place:
        folder, target = Path(place) / "files", Path(place) / "copy.zip"
        try:
            if kind == "incident":
                row = store.incident(number)
                if row is None or not row["saved"]:
                    raise ValueError("Keep the incident first, so its files are copied")
                write(store, row, target, names)
            else:
                case, linked = store.case(number)
                folder.mkdir()
                _write_case(store, case, linked, folder, names)
                with zipfile.ZipFile(target, "x", zipfile.ZIP_STORED) as archive:
                    for file in sorted(folder.iterdir()):
                        archive.write(file, file.name)
                        file.unlink()
        except OSError as error:
            raise ValueError(f"Could not copy: {error.strerror or error}") from None
        yield target


@contextmanager
def _opened(drive: str) -> Iterator[Path]:
    chosen = next((d for d in drives() if d["path"] == drive), None)
    if chosen is None or chosen["kind"] == DOWNLOAD:
        raise ValueError("Plug in a USB stick and try again")
    if chosen["kind"] == "pc":
        try:
            Path(chosen["path"]).mkdir(exist_ok=True)
            yield Path(chosen["path"])
        except OSError as error:
            raise ValueError(f"Could not copy: {error.strerror or error}") from None
        return
    with tempfile.TemporaryDirectory() as mount:
        mounted = subprocess.run(
            ["mount", "-t", chosen["kind"], "-o", "nosuid,nodev,noexec"]
            + [chosen["path"], mount],
            capture_output=True,
            text=True,
        )
        if mounted.returncode:
            logger.warning("Could not open the USB stick: %s", mounted.stderr.strip())
            raise ValueError("The USB stick could not be opened. Try another one")
        try:
            yield Path(mount)
        except OSError as error:
            raise ValueError(f"Could not copy: {error.strerror or error}") from None
        finally:
            # This waits until everything is really on the stick.
            closed = subprocess.run(["umount", mount], capture_output=True, text=True)
        if closed.returncode:
            raise ValueError("The USB stick did not close properly. Copy it again")


def _free_name(folder: Path, row: sqlite3.Row) -> Path:
    day = time.strftime("%Y-%m-%d", time.localtime(row["start"]))
    name = f"Secure-Home incident {row['id']}, {day}"
    target, number = folder / f"{name}.zip", 2
    while target.exists():
        target, number = folder / f"{name} ({number}).zip", number + 1
    return target


# The report


def placed_signals(
    store: Store, incident: int, chosen: dict[str, Any], now: float
) -> list[Signal]:
    """The signals of an incident, with the owner's name for each camera's place."""
    signals = store.signals(incident, now)
    for signal in signals:
        if signal.camera:
            signal.place = place_of(chosen, signal.camera)
    return signals


def _profile_table(signals: list[Signal], names: bool, now: float) -> str:
    esc = html.escape
    lines = "".join(
        f"<tr><th>{esc(row['what'])}</th><td>{esc(row['text'])}</td></tr>"
        for row in incidents_profile.rows(signals, names, now)
    )
    return f"<table>{lines}</table>" if lines else ""


def write(
    store: Store, row: sqlite3.Row, target: Path, names: bool, clips: bool = True
) -> None:
    """Without clips, the Tapo clips are left out, because they are kept elsewhere."""
    now = time.time()
    chosen = stores.settings()
    signals = placed_signals(store, row["id"], chosen, now)
    evidence = evidence_of(store, row["id"])
    if not clips:
        elsewhere = "it is among the camera clips on the TrueNAS"
        evidence = [
            dict(item) | {"copied": None, "problem": elsewhere}
            if item["origin"].startswith("tapo/")
            else item
            for item in evidence
        ]
    kept = [item for item in evidence if item["copied"]]
    clock = store.get("frigate_clock")
    pages = {
        "report.html": _report(row, signals, evidence, names, clock, now),
        "timeline.csv": _table(signals, evidence, names),
        "checksums-sha256.txt": "".join(
            f"{item['sha256']}  files/{item['file']}\n" for item in kept
        ),
    }
    with zipfile.ZipFile(target, "x", zipfile.ZIP_STORED) as archive:
        for name, text in pages.items():
            archive.writestr(name, text, zipfile.ZIP_DEFLATED)
        for item in kept:
            archive.write(folder_of(row["id"]) / item["file"], f"files/{item['file']}")


def _local(moment: float | None) -> str:
    if moment is None:
        return ""
    return datetime.fromtimestamp(moment).astimezone().isoformat(" ", "seconds")


def _utc(moment: float | None) -> str:
    if moment is None:
        return ""
    return datetime.fromtimestamp(moment, UTC).isoformat(" ", "seconds")


def _files_of(signal: Signal, evidence: list[sqlite3.Row]) -> list[sqlite3.Row]:
    clip = signal.data.get("clip")
    return [
        item
        for item in evidence
        if item["signal"] == signal.key
        or (clip and item["file"] == f"{signal.camera}-{clip}")
    ]


def _table(signals: list[Signal], evidence: list[sqlite3.Row], names: bool) -> str:
    output = io.StringIO()
    table = csv.writer(output)
    table.writerow(
        ["start", "end", "start (UTC)", "time first given", "why the time was changed"]
        + ["sensor", "place", "noticed", "plate", "files"]
    )
    for signal in signals:
        plate = signal.data.get("plate")
        if plate and signal.data.get("read"):
            plate += f" (the camera read {signal.data['read']})"
        if signal.known and not names:
            plate = None
        cells = [
            _local(signal.start),
            _local(signal.end),
            _utc(signal.start),
            _local(signal.reported_start),
            signal.correction,
            SOURCES[signal.source],
            signal.place,
            ". ".join([describe(signal, names), *(signal.data.get("notes") or [])]),
            plate,
            " ".join(i["file"] for i in _files_of(signal, evidence) if i["copied"]),
        ]
        table.writerow([_cell(cell) for cell in cells])
    return "\ufeff" + output.getvalue()  # so that Excel reads it as UTF-8


def _cell(value: str | None) -> str:
    """Stop spreadsheet programs from running text as a formula."""
    text = value or ""
    return f"'{text}" if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


STYLE = """
body { font: 15px/1.5 system-ui, sans-serif; color: #17191a; max-width: 60rem; margin: 2rem auto; padding: 0 1rem; }
h1 { font-size: 1.6rem; margin: 0; } h2 { font-size: 1.15rem; margin: 2rem 0 .5rem; }
table { border-collapse: collapse; width: 100%; } tr { break-inside: avoid; }
th, td { text-align: left; vertical-align: top; padding: .5rem .75rem .5rem 0; border-top: 1px solid #ccc; }
img { max-width: 15rem; display: block; margin-top: .5rem; } .note { color: #555; font-size: .85rem; }
code { overflow-wrap: anywhere; font-size: .8rem; } .time { white-space: nowrap; }
"""


def _report(
    row: sqlite3.Row,
    signals: list[Signal],
    evidence: list[sqlite3.Row],
    names: bool,
    clock: float | None,
    now: float,
) -> str:
    esc = html.escape
    lines = []
    for signal in signals:
        items = _files_of(signal, evidence)
        told = [esc(describe(signal, names))]
        for note in signal.data.get("notes") or []:
            told.append(f'<br><span class="note">{esc(note)}</span>')
        plate = signal.data.get("plate")
        if plate and (names or not signal.known):
            read = signal.data.get("read")
            who = "Plate, corrected by hand" if read else "Plate as read by the camera"
            told.append(f"<br>{who}: <b>{esc(plate)}</b>")
            if read:
                told.append(f" (the camera read {esc(read)})")
        for item in items:
            if not item["copied"]:
                told.append(
                    f'<br><span class="note">{esc(item["file"])} is not included:'
                    f" {esc(item['problem'] or 'not copied yet')}</span>"
                )
            elif item["file"].endswith(".webp"):
                address = f"files/{esc(item['file'])}"
                told.append(f'<a href="{address}"><img src="{address}" alt=""></a>')
                if item["file"].endswith(FACE):
                    told.append('<span class="note">Face, cut from the video</span>')
            else:
                told.append(
                    f'<br><a href="files/{esc(item["file"])}">{esc(item["file"])}</a>'
                )
        when = _local(signal.start)
        if signal.end and signal.end - signal.start >= 1:
            when += f"<br>to {_local(signal.end)}"
        if signal.correction:
            when += '<br><span class="note">See the note</span>'
            first = (
                f" It first said {_local(signal.reported_start)}."
                if signal.reported_start is not None
                else ""
            )
            told.append(
                f'<br><span class="note">{esc(signal.correction)}{first}</span>'
            )
        lines.append(
            f'<tr><td class="time">{when}</td><td>{esc(signal.place)}</td>'
            f"<td>{SOURCES[signal.source]}</td><td>{''.join(told)}</td></tr>"
        )

    copies = "".join(
        f"<tr><td>{esc(i['file'])}</td><td>{i['size']:,}</td>"
        f'<td class="time">{_local(i["copied"])}</td>'
        f"<td><code>{i['sha256']}</code></td></tr>"
        for i in evidence
        if i["copied"]
    )
    warning = ""
    if clock is not None:
        side = "ahead of" if clock > 0 else "behind"
        minutes = round(abs(clock) / 60)
        warning = (
            f"<li><b>Clock problem:</b> when this was exported, the clock of the computer"
            f" that runs Frigate was about {minutes} minutes {side} this one. Times from"
            " its cameras have not been corrected for that.</li>"
        )
    left_out = (
        ""
        if names
        else (
            "<li>Names of workers and of known vehicles are left out. The owner has them.</li>"
        )
    )
    name = esc(row["name"]) or f"Incident {row['id']}"
    note = (
        f"<h2>Note from the owner</h2><p>{esc(row['note'])}</p>" if row["note"] else ""
    )
    return f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><title>{name}</title><style>{STYLE}</style>
<h1>{name}</h1>
<p>{_local(row["start"])} to {_local(row["end"])}<br>
<span class="note">Exported {_local(now)} by Secure-Home. The number at the end of each time is its difference from UTC.</span></p>
{note.replace(chr(10), "<br>")}
<h2>Summary</h2>
{_profile_table(signals, names, now)}
<h2>Timeline</h2>
<table><tr><th>Time</th><th>Place</th><th>Sensor</th><th>What it noticed</th></tr>{"".join(lines)}</table>
<h2>How to read this</h2>
<ul>
<li>This was put together automatically from several sensors. They are listed together because they happened close in time. That alone does not show they are connected.</li>
<li>All times rest on the clock of the computer that recorded them. Where a time was changed, the note beside it says why and gives the first time.</li>
{warning}
<li>"Unknown" means the system did not recognize someone or something. It says nothing about who they are or what they were doing.</li>
<li>Plates, colors, makes and models are read by software and can be wrong. Check them against the pictures.</li>
<li>Faces are only compared with people who agreed to be recognized. The picture of anyone else is kept for this visit and was not compared with other visits.</li>
<li>Devices are counted, not identified. One phone can count as several, and distance is rough.</li>
{left_out}
</ul>
<h2>Files</h2>
<p>Each file is an exact copy of what this computer received, checked with SHA-256 when it was copied. Tapo clips were downloaded from the camera's memory card. The card may still hold the original. Other videos and pictures were made by Frigate from the camera's stream.</p>
<table><tr><th>File</th><th>Bytes</th><th>Copied</th><th>SHA-256</th></tr>{copies}</table>
</html>
"""


def _case_page(case: sqlite3.Row, listed: list[tuple[sqlite3.Row, str, str]]) -> str:
    esc = html.escape
    facts = {
        "Police case number": case["police"],
        "License plate": case["plate"],
        "Description by the owner": case["look"],
        "Losses reported by the owner": case["losses"],
        "Notes from the owner": case["note"],
    }
    rows = "".join(
        f"<tr><th>{name}</th><td>{esc(text).replace(chr(10), '<br>')}</td></tr>"
        for name, text in facts.items()
        if text
    )
    incidents = "".join(
        f'<tr><td class="time">{_local(row["start"])}<br>to {_local(row["end"])}</td>'
        f"<td>{esc(row['name'] or row['title'])}{profile}</td><td>{esc(file)}</td></tr>"
        for row, file, profile in listed
    )
    return f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><title>{esc(case["name"])}</title><style>{STYLE}</style>
<h1>{esc(case["name"])}</h1>
<p class="note">Case opened {_local(case["opened"])}, copied {_local(time.time())} by Secure-Home.</p>
<table>{rows}</table>
<h2>Incidents</h2>
<table><tr><th>Time</th><th>What was noticed</th><th>File in this folder</th></tr>{incidents}</table>
<h2>How to read this</h2>
<ul>
<li>The owner of the land put these incidents together, because they believe the same person or vehicle was involved. The system did not decide that, and does not compare faces or phones.</li>
<li>Descriptions and notes are the owner's own words.</li>
<li>Plates are read by software and can be wrong. Check them against the pictures in each incident's file.</li>
</ul>
</html>
"""
