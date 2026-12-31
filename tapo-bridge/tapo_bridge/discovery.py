"""Ask a battery camera whether it is asleep, without waking it.

Battery cameras answer TP-Link's discovery message from their low-power chip.
It needs no password. This was worked out on a C460 in
https://github.com/JurajNyiri/HomeAssistant-Tapo-Control/issues/1503
"""

import binascii
import json
import secrets
import socket
import struct
import time
from dataclasses import dataclass
from functools import cache

from Crypto.PublicKey import RSA

from .camera import find_value

PORT = 20004
HEADER = struct.Struct(">BBHHBBII")
CRC_SEED = 0x5A6B7C8D


@dataclass(frozen=True)
class Status:
    sleeping: bool
    battery: int | None
    last_alarm: int | None = None


@cache
def _public_key() -> str:
    return RSA.generate(2048).public_key().export_key().decode()


def build_question() -> bytes:
    payload = json.dumps({"params": {"rsa_key": _public_key()}}).encode()

    def header(checksum: int) -> bytes:
        return HEADER.pack(2, 0, 1, len(payload), 17, 0, serial, checksum)

    serial = secrets.randbits(32)
    return header(binascii.crc32(header(CRC_SEED) + payload)) + payload


def ask(host: str, timeout: float = 1) -> Status | None:
    """Return the camera's status, or None if it gives no usable answer."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as connection:
            connection.settimeout(timeout / 2)
            # Connecting makes the system drop packets from anyone else.
            connection.connect((host, PORT))
            question = build_question()
            connection.send(question)
            try:
                data = connection.recv(65535)
            except TimeoutError:  # one of the two got lost, or it is only slow
                connection.send(question)
                data = connection.recv(65535)
            answer = json.loads(data[HEADER.size :])
    except (OSError, ValueError):
        return None
    sleeping = find_value(answer, "sleep")
    if not isinstance(sleeping, bool):
        return None
    battery = find_value(answer, "battery_percent")
    alarm = find_value(answer, "last_alarm_time")
    return Status(
        sleeping,
        battery if isinstance(battery, int) else None,
        # Only if it is a time, and not something that changes all the time
        alarm if type(alarm) is int and alarm > 10**9 else None,
    )


def ask_twice(host: str) -> Status | None:
    """Like ask, but double-check "awake", which can be wrong for an instant."""
    status = ask(host)
    if status and not status.sleeping:
        time.sleep(0.25)
        return ask(host) or status
    return status
