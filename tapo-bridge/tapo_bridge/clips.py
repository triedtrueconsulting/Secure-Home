"""Clips on disk: waiting to be played, already played, and the play history.

The folders are the queue, so a restart neither loses nor skips a clip.
"""

import contextlib
import json
import logging
import os
import re
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass(frozen=True, order=True)
class Clip:
    """A recording, in real time.

    clock_error is the seconds that were added to the camera's own time to get
    there. It is part of the file name so that it survives a restart. None means
    unknown, for files saved before it was recorded.
    """

    start: int
    end: int
    clock_error: int | None = field(default=0, compare=False)

    @property
    def filename(self) -> str:
        error = "" if self.clock_error is None else f"{self.clock_error:+d}"
        return f"{self.start}-{self.end}{error}.mp4"

    @classmethod
    def from_file(cls, path: Path) -> "Clip":
        start, end, error = re.fullmatch(r"(\d+)-(\d+)([+-]\d+)?", path.stem).groups()
        return cls(int(start), int(end), None if error is None else int(error))


# Shorter gaps are left alone. The times compared are off by a second or two.
MIN_PIECE_SECONDS = 3
# Played clips make way when the drive has less room than this.
MIN_FREE_BYTES = 500_000_000


class ClipStore:
    """The clips of one camera, waiting to be played and played.

    With show_at_once, a clip is also among the played ones from the start. Then it can
    be watched, and makes way for newer ones, while Frigate is away.
    """

    def __init__(self, folder: Path, show_at_once: bool = False) -> None:
        self._show_at_once = show_at_once
        self.incoming = folder / "incoming"
        self.pending = folder / "pending"
        self.played = folder / "played"
        for directory in (self.incoming, self.pending, self.played):
            directory.mkdir(parents=True, exist_ok=True)
        self._cursor_file = folder / "cursor"
        self._history_file = folder / "playback.jsonl"
        # The player adds to the history while old lines are being deleted.
        self._history_lock = threading.Lock()

    @property
    def cursor(self) -> int:
        """Start time of the newest recording that has been dealt with."""
        try:
            return int(self._cursor_file.read_text())
        except (FileNotFoundError, ValueError):
            # First run, or a power cut spoiled the file: only take clips recorded
            # from now on.
            self.cursor = int(time.time())
            return self.cursor

    @cursor.setter
    def cursor(self, value: int) -> None:
        temporary = self._cursor_file.with_suffix(".tmp")
        temporary.write_text(str(value))
        os.replace(temporary, self._cursor_file)

    def add(self, downloaded: Path, clip: Clip) -> None:
        # Otherwise a power cut soon after can leave an empty file in its place.
        with downloaded.open("rb") as file:
            os.fsync(file.fileno())
        if self._show_at_once:
            shown = self.played / clip.filename
            shown.unlink(missing_ok=True)
            os.link(downloaded, shown)
            self._note_clip(clip, None)
        os.replace(downloaded, self.pending / clip.filename)

    def pending_clips(self) -> list[Clip]:
        return sorted(Clip.from_file(path) for path in self.pending.glob("*.mp4"))

    def missing(self, clip: Clip) -> list[Clip]:
        """The parts of a clip on the card that were not recorded from live video."""
        pieces, start = [], clip.start
        folders = (self.pending, self.played)
        saved = sorted(
            Clip.from_file(path) for one in folders for path in one.glob("*.mp4")
        )
        for one in saved:
            if one.end <= start or one.start >= clip.end:
                continue
            if one.start - start >= MIN_PIECE_SECONDS:
                pieces.append(Clip(start, one.start, clip.clock_error))
            start = one.end
        if clip.end - start >= MIN_PIECE_SECONDS or start == clip.start:
            pieces.append(Clip(start, clip.end, clip.clock_error))
        return pieces

    def finish(self, clip: Clip, played_at: float | None) -> None:
        """Move a clip out of the queue. played_at is None if it could not be played."""
        self._note_clip(clip, played_at)
        waiting = self.pending / clip.filename
        if waiting.exists():  # or it made way for newer ones
            os.replace(waiting, self.played / clip.filename)
        # Moving does nothing if it was already there under both names.
        waiting.unlink(missing_ok=True)

    def _note_clip(self, clip: Clip, played_at: float | None) -> None:
        entry = {
            "clip": clip.filename,
            "recorded_start": clip.start,
            "recorded_end": clip.end,
            "played_start": None if played_at is None else round(played_at, 2),
        }
        if clip.clock_error is not None:
            entry["clock_error"] = clip.clock_error
        try:
            self._note(json.dumps(entry).encode())
        except OSError as error:
            # Keep going, or this clip would be played again and again.
            logger.error("Could not note when %s was played: %s", clip.filename, error)

    def _note(self, line: bytes) -> None:
        with self._history_lock, self._history_file.open("a+b") as history:
            # A power cut or a full drive can leave half a line at the end.
            if history.tell():
                history.seek(-1, os.SEEK_END)
                if history.read(1) != b"\n":
                    line = b"\n" + line
            history.write(line + b"\n")

    def make_room(self, max_bytes: int) -> bool:
        """Keep the clips within a size, by deleting the oldest played ones.

        The same goes when the drive itself is nearly full.

        Clips that Frigate has not seen are only deleted with show_at_once. Returns
        False when those alone fill the space.
        """
        used = 0
        if not self._show_at_once:
            used = sum(size for _, size in _sizes(self.pending))
        played = _sizes(self.played)
        used += sum(size for _, size in played)
        played.sort(key=lambda item: Clip.from_file(item[0]))
        free = shutil.disk_usage(self.played).free
        for path, size in played:
            if used < max_bytes and free >= MIN_FREE_BYTES:
                break
            path.unlink(missing_ok=True)
            if self._show_at_once:
                (self.pending / path.name).unlink(missing_ok=True)
            used -= size
            free += size
        return used < max_bytes

    def delete_older_than(self, days: int) -> None:
        """Forget played clips, and their history, recorded before the limit."""
        limit = time.time() - days * 86400
        for path in self.played.glob("*.mp4"):
            if Clip.from_file(path).end < limit:
                path.unlink(missing_ok=True)
                if self._show_at_once:
                    (self.pending / path.name).unlink(missing_ok=True)

        with self._history_lock:
            if not self._history_file.exists():
                return
            lines = self._history_file.read_text(errors="replace").splitlines()
            kept = [line for line in lines if _recorded_end(line) >= limit]
            if len(kept) != len(lines):
                temporary = self._history_file.with_suffix(".tmp")
                temporary.write_text("".join(f"{line}\n" for line in kept))
                os.replace(temporary, self._history_file)


def _sizes(folder: Path) -> list[tuple[Path, int]]:
    """The clips in a folder. The player can move one away at any moment."""
    found = []
    for path in folder.glob("*.mp4"):
        with contextlib.suppress(FileNotFoundError):
            found.append((path, path.stat().st_size))
    return found


def _recorded_end(line: str) -> float:
    """When a clip in the history ended, or 0 if a power cut spoiled the line."""
    try:
        return json.loads(line)["recorded_end"]
    except (ValueError, KeyError, TypeError):
        return 0
