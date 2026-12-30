"""Read the few bytes that say which device is transmitting, and little else.

The kernel filter drops everything except four kinds of frame and cuts those off.
Message contents and passwords never reach this program. The start of a network's
public announcement does, because spotting a copy of your network takes its
name. Names and addresses of other people's networks are never saved.
"""

import struct
from dataclasses import dataclass

from .bluetooth_range import Fit

# How much of the 802.11 header to keep: frame type, three addresses and a counter
HEADER_BYTES = 24
# Enough of an announcement for the longest name and the channel after it
ANNOUNCEMENT_BYTES = 84

# Rough on purpose: walls, pockets and phone models change the strength a lot.
NEAR_DBM = -55
MEDIUM_DBM = -70

# The same bands as a formula, to place a device on the map. A signal that is 10 dB off,
# which is common, makes the distance 2.3 times larger or smaller.
TYPICAL = Fit(at_one_foot=-23.2, slope=27, spread=10, farthest=150)

SEARCH, ANNOUNCE, LEAVE, DISCONNECT = 0x40, 0x80, 0xA0, 0xC0


def distance(signal: int) -> str:
    if signal >= NEAR_DBM:
        return "near"
    return "medium" if signal >= MEDIUM_DBM else "far"


def _step(code: int, jump_true: int, jump_false: int, value: int) -> bytes:
    return struct.pack("HBBI", code, jump_true, jump_false, value)


# Classic BPF. A captured packet starts with a radiotap header, whose length is in
# bytes 2 and 3 (little endian), followed by the 802.11 header.
KERNEL_FILTER = b"".join(
    [
        _step(0x30, 0, 0, 3),  # A = byte 3
        _step(0x64, 0, 0, 8),  # A <<= 8
        _step(0x07, 0, 0, 0),  # X = A
        _step(0x30, 0, 0, 2),  # A = byte 2
        _step(0x4C, 0, 0, 0),  # A |= X
        _step(0x07, 0, 0, 0),  # X = A, the radiotap length
        _step(0x50, 0, 0, 0),  # A = frame type
        _step(0x15, 9, 0, SEARCH),  # keep the header
        _step(0x15, 8, 0, DISCONNECT),
        _step(0x15, 7, 0, LEAVE),
        _step(0x15, 8, 0, ANNOUNCE),  # keep the announcement
        _step(0x54, 0, 0, 0x0C),
        _step(0x15, 0, 3, 0x08),  # not data: drop
        _step(0x50, 0, 0, 1),  # A = direction flags
        _step(0x54, 0, 0, 0x03),
        _step(0x15, 1, 0, 0x01),  # from a device to its router: keep the header
        _step(0x06, 0, 0, 0),  # drop
        _step(0x00, 0, 0, HEADER_BYTES),
        _step(0x05, 0, 0, 1),
        _step(0x00, 0, 0, ANNOUNCEMENT_BYTES),
        _step(0x0C, 0, 0, 0),  # A += radiotap length
        _step(0x16, 0, 0, 0),  # keep A bytes
    ]
)


@dataclass(frozen=True)
class Sighting:
    device: str
    signal: int | None
    # The router the device is talking to, or None if it is only searching
    network: str | None


@dataclass(frozen=True)
class Announcement:
    """A router or hotspot saying that it is there, about ten times a second."""

    network: str
    signal: int | None
    name: str
    # The channel it says it is on. Strong signals are heard on others too.
    channel: int | None
    # Microseconds since the router started. A copy cannot easily match it.
    clock: int
    has_password: bool


@dataclass(frozen=True)
class Disconnect:
    """A message that ends a connection. Anyone can forge one."""

    addresses: tuple[str, str, str]
    # Sent again by the hardware because nobody confirmed it
    repeated: bool
    # Signed, so it cannot be forged
    protected: bool


def parse(packet: bytes) -> Sighting | Announcement | Disconnect | None:
    if len(packet) < 8:
        return None
    length = struct.unpack_from("<H", packet, 2)[0]
    frame = packet[length:]
    if len(frame) < HEADER_BYTES:
        return None
    kind, flags = frame[0], frame[1]
    receiver, sender = _address(frame[4:10]), _address(frame[10:16])
    if kind == SEARCH:
        return Sighting(sender, _signal(packet[:length]), None)
    if kind in (DISCONNECT, LEAVE):
        addresses = (receiver, sender, _address(frame[16:22]))
        return Disconnect(addresses, bool(flags & 0x08), bool(flags & 0x40))
    if kind == ANNOUNCE:
        return _announcement(frame, _signal(packet[:length]))
    if kind & 0x0C == 0x08 and flags & 0x03 == 0x01:
        return Sighting(sender, _signal(packet[:length]), receiver)
    return None


def _announcement(frame: bytes, signal: int | None) -> Announcement | None:
    if len(frame) < HEADER_BYTES + 12:
        return None
    clock, _interval, abilities = struct.unpack_from("<QHH", frame, HEADER_BYTES)
    name, channel = "", None
    place = HEADER_BYTES + 12
    while place + 2 <= len(frame):
        field, size = frame[place], frame[place + 1]
        value = frame[place + 2 : place + 2 + size]
        if len(value) < size:
            break
        if field == 0:
            name = value.strip(b"\0").decode(errors="replace")
        elif field == 3 and size == 1:
            channel = value[0]
        place += 2 + size
    return Announcement(
        _address(frame[16:22]), signal, name, channel, clock, bool(abilities & 0x10)
    )


def _address(raw: bytes) -> str:
    return raw.hex(":")


def _signal(radiotap: bytes) -> int | None:
    """Find the signal strength in dBm. Fields before it are optional and aligned."""
    present = struct.unpack_from("<I", radiotap, 4)[0]
    offset = 8
    word = present
    while word & (1 << 31):  # more "present" words follow
        if offset + 4 > len(radiotap):
            return None
        word = struct.unpack_from("<I", radiotap, offset)[0]
        offset += 4
    if not present & (1 << 5):
        return None
    # (size, alignment) of the fields that can come first: time, flags, rate, channel, hopping
    for bit, (size, align) in enumerate([(8, 8), (1, 1), (1, 1), (4, 2), (2, 1)]):
        if present & (1 << bit):
            offset = (offset + align - 1) // align * align + size
    if offset >= len(radiotap):
        return None
    return struct.unpack_from("b", radiotap, offset)[0]
