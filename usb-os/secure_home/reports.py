"""Reports of finished incidents, for the copies on the TrueNAS.

If this computer is stolen, the clips are already on the TrueNAS. These reports add what
the clips don't tell: what the sensors noticed, the plates and the exact times. They are
the same as the copy for the police, so they leave out the names of workers.
"""

import hashlib
import json
import logging
import os
import re
import sqlite3

from . import copies, files, incidents_export
from .incidents_store import GAP_SECONDS, LEVELS, Store

logger = logging.getLogger(__name__)

# Later than this, a clip from a memory card rarely still joins an incident.
SETTLED_SECONDS = GAP_SECONDS
# A second look this often, because names, notes and late clips change a report
LOOK_SECONDS = 300
# Movement alone is mostly animals, and its clips are on the TrueNAS anyway.
TELLING = {"person", "vehicle", "equipment", "radio"}
# How each report is called: start, end, number and a short code for what it says.
NAME = re.compile(r"(\d+)-(\d+)-(\d+)-([0-9a-f]{12})\.zip")


class Reporter:
    def __init__(self, store: Store) -> None:
        self._store = store
        self._looked = -float(LOOK_SECONDS)

    def look(self, now: float, clock: float) -> None:
        """Write a report for each incident that ended or changed. clock never jumps."""
        if clock - self._looked < LOOK_SECONDS:
            return
        self._looked = clock
        if not files.read_json(copies.CONNECTION, None):
            return
        copies.REPORTS.mkdir(exist_ok=True)
        copies.REPORTS.chmod(0o750)
        for leftover in copies.REPORTS.glob("*.part"):
            leftover.unlink()
        there = {}
        for path in copies.REPORTS.glob("*.zip"):
            if match := NAME.fullmatch(path.name):
                there[int(match[3])] = (match[4], path)
        rows = self._store.database.execute(
            "SELECT * FROM incidents WHERE end < ? ORDER BY id",
            (now - SETTLED_SECONDS,),
        ).fetchall()
        wanted = set()
        for row in rows:
            digest = self._digest(row, now)
            if digest is None:
                continue
            wanted.add(row["id"])
            made, old = there.get(row["id"], ("", None))
            if made != digest:
                self._write(row, digest)
                if old:
                    old.unlink(missing_ok=True)
        for incident in there.keys() - wanted:
            there[incident][1].unlink(missing_ok=True)

    def _digest(self, row: sqlite3.Row, now: float) -> str | None:
        """What the report says, in short. None if it isn't worth one."""
        signals = [
            [s.key, s.kind, s.start, s.end, s.camera, s.place, s.known, s.correction]
            + [s.data]
            for s in self._store.signals(row["id"], now)
        ]
        kinds = {s[1] for s in signals if not s[6]}
        if not (
            row["saved"] or LEVELS[row["level"]] > LEVELS["low"] or kinds & TELLING
        ):
            return None
        evidence = self._store.database.execute(
            "SELECT file, sha256 FROM evidence WHERE incident = ? AND copied IS NOT NULL"
            " ORDER BY file",
            (row["id"],),
        ).fetchall()
        told = [
            row["name"],
            row["note"],
            row["title"],
            signals,
            list(map(tuple, evidence)),
        ]
        text = json.dumps(told, sort_keys=True, default=str)
        return hashlib.sha256(text.encode()).hexdigest()[:12]

    def _write(self, row: sqlite3.Row, digest: str) -> None:
        name = f"{int(row['start'])}-{int(row['end'])}-{row['id']}-{digest}.zip"
        target = copies.REPORTS / name
        partial = target.with_name(name + ".part")
        try:
            incidents_export.write(self._store, row, partial, names=False, clips=False)
            with partial.open("rb") as file:
                os.fsync(file.fileno())
            partial.chmod(0o640)
            partial.replace(target)
        except OSError as error:
            partial.unlink(missing_ok=True)
            logger.warning("Could not write the report of %s: %s", row["id"], error)
