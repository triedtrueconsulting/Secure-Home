"""One live video from a camera, written to a file that many can read at once."""

import threading
import time
from collections.abc import Iterator
from pathlib import Path

PACKET = 188
CHUNK = PACKET * 256
VIDEO_TYPES = {0x1B, 0x24}  # H.264 and H.265


class LiveStream:
    """An MPEG-TS file that is still growing, and where to start reading it."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.started_at: float | None = None
        self.ended_at: float | None = None
        self.error: Exception | None = None
        self.done = False
        # Whether this is the camera's smaller picture
        self.small = False
        # Set while Frigate's player shows this video as it comes in
        self.taken: threading.Event | None = None
        self.played_at: float | None = None
        self._file = path.open("wb", buffering=0)
        self._changed = threading.Condition()
        self._size = 0
        self._unread = b""
        # The packets that say what is in the stream, and the newest full picture
        self._tables: dict[int, bytes] = {}
        self._table_pid: int | None = None
        self._video_pid: int | None = None
        self._key_picture: int | None = None

    def write(self, data: bytes) -> None:
        self.ended_at = time.time()  # a connection can break off long before we notice
        if self.started_at is None:
            self.started_at = self.ended_at
        self._file.write(data)
        self._scan(data)
        with self._changed:
            self._size += len(data)
            self._changed.notify_all()

    def close(self, error: Exception | None = None) -> None:
        self._file.close()
        self.error = error
        with self._changed:
            self.done = True
            self._changed.notify_all()

    def read(self, from_start: bool = False) -> Iterator[bytes]:
        """Yield the video until it ends, from the newest full picture on."""
        with self.path.open("rb") as file:
            with self._changed:
                self._changed.wait_for(lambda: self._size or self.done)
                if not from_start and self._key_picture:
                    yield b"".join(self._tables.values())
                    file.seek(self._key_picture)
            while True:
                with self._changed:
                    self._changed.wait_for(
                        lambda: self._size > file.tell() or self.done
                    )
                if not (chunk := file.read(CHUNK)):
                    return
                yield chunk

    def _scan(self, data: bytes) -> None:
        """Note the tables and full pictures. Anything unusual is passed over."""
        position = self._size - len(self._unread)
        data = self._unread + data
        whole = len(data) - len(data) % PACKET
        self._unread = data[whole:]
        for offset in range(0, whole, PACKET):
            if data[offset] != 0x47:
                continue
            pid = (data[offset + 1] & 0x1F) << 8 | data[offset + 2]
            if pid == 0 or pid == self._table_pid:
                self._read_table(pid, data[offset : offset + PACKET])
            elif (
                pid == self._video_pid
                and data[offset + 3] & 0x20
                and data[offset + 4]
                and data[offset + 5] & 0x40
            ):
                self._key_picture = position + offset

    def _read_table(self, pid: int, packet: bytes) -> None:
        if not packet[1] & 0x40:
            return
        self._tables[pid] = packet
        start = 4 + (1 + packet[4] if packet[3] & 0x20 else 0)
        section = packet[start + 1 + packet[start] :] if start < PACKET else b""
        if len(section) < 12:
            return
        end = 3 + ((section[1] & 0x0F) << 8 | section[2]) - 4
        if pid == 0:
            for at in range(8, min(end, len(section) - 3), 4):
                if section[at] or section[at + 1]:  # not the network table
                    self._table_pid = (section[at + 2] & 0x1F) << 8 | section[at + 3]
                    return
        at = 12 + ((section[10] & 0x0F) << 8 | section[11])
        while at + 4 < min(end, len(section)):
            if section[at] in VIDEO_TYPES:
                self._video_pid = (section[at + 1] & 0x1F) << 8 | section[at + 2]
                return
            at += 5 + ((section[at + 3] & 0x0F) << 8 | section[at + 4])
