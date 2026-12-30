"""Recognizes the phones of workers who agreed and paired once.

A phone hides behind an address that keeps changing. Pairing gives the netbook
the phone's identity key, and only a holder of that key can tell that a changing
address is that phone. Phones that never paired cannot be recognized this way.

The keys are kept apart from the log, in a file only the sensor and root can read.
"""

import json
import os
import secrets
from pathlib import Path

from .bluetooth_hci import Report

KEYS = Path("/var/lib/secure-home-bluetooth/keys.json")
PREFIX = "phone:"


def _times2(value: int) -> int:
    value <<= 1
    return value ^ 0x11B if value & 0x100 else value


def _make_sbox() -> list[int]:
    powers, logs = [0] * 256, [0] * 256
    value = 1
    for power in range(255):
        powers[power], logs[value] = value, power
        value ^= _times2(value)
    box = [0x63] * 256
    for number in range(1, 256):
        inverse = powers[(255 - logs[number]) % 255]
        result = 0x63
        for turn in range(5):
            result ^= (inverse << turn | inverse >> (8 - turn)) & 0xFF
        box[number] = result
    return box


SBOX = _make_sbox()


def expand_key(key: bytes) -> list[bytes]:
    """The eleven AES-128 round keys."""
    words = [key[i : i + 4] for i in range(0, 16, 4)]
    constant = 1
    for i in range(4, 44):
        word = words[-1]
        if i % 4 == 0:
            word = bytes(SBOX[b] for b in word[1:] + word[:1])
            word = bytes([word[0] ^ constant]) + word[1:]
            constant = _times2(constant)
        words.append(bytes(a ^ b for a, b in zip(words[-4], word, strict=True)))
    return [b"".join(words[i : i + 4]) for i in range(0, 44, 4)]


def encrypt_block(round_keys: list[bytes], block: bytes) -> bytes:
    """AES-128 for one block. Python has no built-in AES, and one is enough."""
    state = [a ^ b for a, b in zip(block, round_keys[0], strict=True)]
    for number, round_key in enumerate(round_keys[1:], 1):
        state = [SBOX[state[(i + 4 * (i % 4)) % 16]] for i in range(16)]
        if number < 10:
            mixed = []
            for i in range(0, 16, 4):
                column = state[i : i + 4]
                total = column[0] ^ column[1] ^ column[2] ^ column[3]
                mixed += [
                    column[j] ^ total ^ _times2(column[j] ^ column[(j + 1) % 4])
                    for j in range(4)
                ]
            state = mixed
        state = [a ^ b for a, b in zip(state, round_key, strict=True)]
    return bytes(state)


def matches(round_keys: list[bytes], address: str) -> bool:
    """Whether a changing address was made with this identity key."""
    raw = bytes.fromhex(address.replace(":", ""))
    if raw[0] >> 6 != 0b01:  # not the kind that a key can explain
        return False
    return encrypt_block(round_keys, bytes(13) + raw[:3])[-3:] == raw[3:]


def load() -> dict[str, dict]:
    try:
        return json.loads(KEYS.read_text())
    except FileNotFoundError:
        return {}


def _write(phones: dict[str, dict]) -> None:
    temporary = KEYS.with_suffix(".tmp")
    temporary.unlink(missing_ok=True)
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with open(descriptor, "w") as file:
        if os.geteuid() == 0:  # the control center writes, the sensor reads
            owner = KEYS.parent.stat()
            os.fchown(file.fileno(), owner.st_uid, owner.st_gid)
        json.dump(phones, file)
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, KEYS)


def add(name: str, key: bytes) -> None:
    phones = {i: p for i, p in load().items() if p["key"] != key.hex()}
    phones[secrets.token_hex(4)] = {"name": name, "key": key.hex()}
    _write(phones)


def remove(phone: str) -> str | None:
    """Delete a phone's key and return the name it had."""
    phones = load()
    removed = phones.pop(phone, None)
    if removed is None:
        return None
    _write(phones)
    return removed["name"]


class Recognizer:
    """Replaces the changing address of an enrolled phone with its own label."""

    def __init__(self):
        self.stamp = None
        self.names: dict[str, str] = {}
        self.keys: dict[str, list[bytes]] = {}
        self.checked: dict[str, str | None] = {}

    def refresh(self) -> bool:
        """Reload the keys if they changed. Returns whether they did."""
        try:
            stat = KEYS.stat()
            stamp = (stat.st_mtime_ns, stat.st_ino)
        except FileNotFoundError:
            stamp = None
        if stamp == self.stamp:
            return False
        self.stamp = stamp
        phones = load()
        self.names = {PREFIX + i: p["name"] for i, p in phones.items()}
        self.keys = {
            PREFIX + i: expand_key(bytes.fromhex(p["key"])) for i, p in phones.items()
        }
        self.checked = {}
        return True

    def label(self, heard: dict[str, list[Report]]) -> dict[str, list[Report]]:
        if not self.keys:
            return heard
        checked = {}  # keeps only addresses heard in this window
        result = {}
        for zone, reports in heard.items():
            result[zone] = []
            for report in reports:
                phone = None
                if not report.fixed:
                    address = report.address
                    if address in self.checked:
                        phone = self.checked[address]
                    elif address in checked:
                        phone = checked[address]
                    else:
                        phone = self._find(address)
                    checked[address] = phone
                result[zone].append(
                    Report(phone, True, report.rssi, type=report.type)
                    if phone
                    else report
                )
        self.checked = checked
        return result

    def _find(self, address: str) -> str | None:
        for phone, round_keys in self.keys.items():
            if matches(round_keys, address):
                return phone
        return None
