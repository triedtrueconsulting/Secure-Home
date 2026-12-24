"""Clips on disk: waiting to be played, already played, and the play history.

The folders are the queue, so a restart neither loses nor skips a clip.
"""

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, order=True)
class Clip:
    start: int
    end: int

    @property
    def filename(self) -> str:
        return f"{self.start}-{self.end}.mp4"


class ClipStore:
    def __init__(self, folder: Path) -> None:
        self.incoming = folder / "incoming"
        self.pending = folder / "pending"
        self.played = folder / "played"
        for directory in (self.incoming, self.pending, self.played):
            directory.mkdir(parents=True, exist_ok=True)
        self._cursor_file = folder / "cursor"
        self._history_file = folder / "playback.jsonl"

    @property
    def cursor(self) -> int:
        """Start time of the newest recording that has been dealt with."""
        try:
            return int(self._cursor_file.read_text())
        except FileNotFoundError:
            # First run: only take clips recorded from now on.
            self.cursor = int(time.time())
            return self.cursor

    @cursor.setter
    def cursor(self, value: int) -> None:
        temporary = self._cursor_file.with_suffix(".tmp")
        temporary.write_text(str(value))
        os.replace(temporary, self._cursor_file)

    def add(self, downloaded: Path, clip: Clip) -> None:
        os.replace(downloaded, self.pending / clip.filename)

    def pending_clips(self) -> list[Clip]:
        clips = []
        for path in self.pending.glob("*.mp4"):
            start, end = path.stem.split("-")
            clips.append(Clip(int(start), int(end)))
        return sorted(clips)

    def finish(self, clip: Clip, played_at: float | None) -> None:
        """Move a clip out of the queue. played_at is None if it could not be played."""
        entry = {
            "clip": clip.filename,
            "recorded_start": clip.start,
            "recorded_end": clip.end,
            "played_start": None if played_at is None else round(played_at, 2),
        }
        with self._history_file.open("a") as history:
            history.write(json.dumps(entry) + "\n")
        os.replace(self.pending / clip.filename, self.played / clip.filename)

    def delete_older_than(self, days: int) -> None:
        """Forget played clips, and their history, recorded before the limit."""
        limit = time.time() - days * 86400
        for path in self.played.glob("*.mp4"):
            if int(path.stem.split("-")[1]) < limit:
                path.unlink()

        if not self._history_file.exists():
            return
        lines = self._history_file.read_text().splitlines()
        kept = [line for line in lines if json.loads(line)["recorded_end"] >= limit]
        if len(kept) != len(lines):
            temporary = self._history_file.with_suffix(".tmp")
            temporary.write_text("".join(f"{line}\n" for line in kept))
            os.replace(temporary, self._history_file)
