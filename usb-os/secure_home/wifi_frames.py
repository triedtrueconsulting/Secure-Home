"""Read the few header bytes that say which device is transmitting.

The kernel filter drops everything except two kinds of frame, and cuts those off
after the addresses. Message contents, network names and passwords never reach
this program.
"""

import struct
from dataclasses import dataclass

# How much of the 802.11 header to keep: frame type and the three addresses
HEADER_BYTES = 24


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
        _step(0x15, 5, 0, 0x40),  # probe request: keep
        _step(0x54, 0, 0, 0x0C),
        _step(0x15, 0, 5, 0x08),  # not data: drop
        _step(0x50, 0, 0, 1),  # A = direction flags
        _step(0x54, 0, 0, 0x03),
        _step(0x15, 0, 2, 0x01),  # not from a device to its router: drop
        _step(0x87, 0, 0, 0),  # A = X
        _step(0x05, 0, 0, 1),
        _step(0x06, 0, 0, 0),  # drop
        _step(0x04, 0, 0, HEADER_BYTES),  # A += header
        _step(0x16, 0, 0, 0),  # keep A bytes
    ]
)


@dataclass(frozen=True)
class Sighting:
    device: str
    signal: int | None
    # The router the device is talking to, or None if it is only searching
    network: str | None


def parse(packet: bytes) -> Sighting | None:
    if len(packet) < 8:
        return None
    length = struct.unpack_from("<H", packet, 2)[0]
    header = packet[length : length + HEADER_BYTES]
    if len(header) < HEADER_BYTES:
        return None
    kind, direction = header[0], header[1] & 0x03
    sender = _address(header[10:16])
    if kind == 0x40:
        return Sighting(sender, _signal(packet[:length]), None)
    if kind & 0x0C == 0x08 and direction == 0x01:
        return Sighting(sender, _signal(packet[:length]), _address(header[4:10]))
    return None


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
