import socket
import struct
import unittest

from secure_home.wifi_frames import (
    ANNOUNCEMENT_BYTES,
    HEADER_BYTES,
    Announcement,
    Disconnect,
    Sighting,
    parse,
)
from secure_home.wifi_watch import attach_filter

PHONE = bytes.fromhex("a2b4c6d8e0f2")
ROUTER = bytes.fromhex("001122334455")
OTHER = b"\xff" * 6

# Radiotap headers: flags, rate, channel and signal, with and without a clock in front,
# and the two-word form that several drivers send.
SIMPLE = struct.pack("<BBHIBBHHb", 0, 0, 15, 0x2E, 0, 2, 2412, 0xA0, -48)
CLOCK = struct.pack("<BBHIQBBHHb", 0, 0, 23, 0x2F, 1, 0, 2, 2412, 0xA0, -61)
# What Linux builds for the Atheros AR9271: a clock, and the antenna's own signal
ATHEROS = struct.pack(
    "<BBHII4xQBBHHbxHbB",
    0,
    0,
    36,
    0xA000402F,
    0x820,
    1,
    0,
    2,
    2437,
    0xA0,
    -52,
    0,
    -52,
    0,
)
TWO_WORDS = struct.pack("<BBHIIBBHHb", 0, 0, 19, 0x8000002E, 0, 0, 2, 2412, 0xA0, -70)


def frame(kind: int, direction: int, first: bytes, second: bytes) -> bytes:
    return bytes([kind, direction, 0, 0]) + first + second + OTHER + b"\0\0"


SEARCH = frame(0x40, 0, OTHER, PHONE)
TO_ROUTER = frame(0x88, 0x41, ROUTER, PHONE)  # encrypted data
FROM_ROUTER = frame(0x08, 0x02, PHONE, ROUTER)
FAREWELL = frame(0xC0, 0, PHONE, ROUTER)
ACCEPT = frame(0x10, 0, PHONE, ROUTER)


def beacon(name: bytes, channel: int = 6, abilities: int = 0x11) -> bytes:
    fixed = struct.pack("<QHH", 5_000_000, 100, abilities)
    fields = bytes([0, len(name)]) + name + b"\x01\x08" + b"\x82" * 8
    header = bytes([0x80, 0, 0, 0]) + OTHER + ROUTER + ROUTER + b"\0\0"
    return header + fixed + fields + bytes([3, 1, channel])


ACKNOWLEDGE = bytes([0xD4, 0, 0, 0]) + PHONE


class ParseTest(unittest.TestCase):
    def test_reads_sender_and_signal(self):
        for radiotap, signal in (
            (SIMPLE, -48),
            (CLOCK, -61),
            (TWO_WORDS, -70),
            (ATHEROS, -52),
        ):
            with self.subTest(signal=signal):
                self.assertEqual(
                    parse(radiotap + SEARCH), Sighting(PHONE.hex(":"), signal, None)
                )

    def test_names_the_router_for_connected_devices(self):
        seen = parse(SIMPLE + TO_ROUTER)
        self.assertEqual(seen, Sighting(PHONE.hex(":"), -48, ROUTER.hex(":")))

    def test_ignores_routers_and_broken_packets(self):
        for data in (FROM_ROUTER, ACCEPT, ACKNOWLEDGE, SEARCH[:12], beacon(b"")[:30]):
            self.assertIsNone(parse(SIMPLE + data))
        self.assertIsNone(parse(b"\0"))

    def test_reads_announcements(self):
        name = b"n" * 32  # the longest there is
        cut = (SIMPLE + beacon(name, 11))[: len(SIMPLE) + ANNOUNCEMENT_BYTES]
        router = ROUTER.hex(":")
        self.assertEqual(
            parse(cut), Announcement(router, -48, "n" * 32, 11, 5_000_000, True)
        )
        hidden = parse(SIMPLE + beacon(b"\0" * 5, abilities=0x01))
        self.assertEqual((hidden.name, hidden.has_password), ("", False))

    def test_reads_disconnects(self):
        seen = parse(SIMPLE + FAREWELL)
        addresses = (PHONE.hex(":"), ROUTER.hex(":"), OTHER.hex(":"))
        self.assertEqual(seen, Disconnect(addresses, False, False))
        again = parse(SIMPLE + bytes([0xA0, 0x48]) + FAREWELL[2:])
        self.assertEqual((again.repeated, again.protected), (True, True))

    def test_missing_signal(self):
        radiotap = struct.pack("<BBHI", 0, 0, 8, 0)
        self.assertEqual(parse(radiotap + SEARCH).signal, None)


class KernelFilterTest(unittest.TestCase):
    """Runs the filter in the real kernel, on an ordinary local socket."""

    def received(self, packet: bytes) -> bytes | None:
        sender, receiver = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        with sender, receiver:
            attach_filter(receiver)
            receiver.setblocking(False)
            try:
                sender.send(packet)
                return receiver.recv(4096)
            except (BlockingIOError, PermissionError):
                return None

    def test_cuts_off_everything_after_the_addresses(self):
        for radiotap in (SIMPLE, CLOCK, TWO_WORDS, ATHEROS):
            for data in (SEARCH, TO_ROUTER, FAREWELL):
                expected = radiotap + data[:HEADER_BYTES]
                self.assertEqual(
                    self.received(radiotap + data + b"secret" * 50), expected
                )

    def test_keeps_the_start_of_an_announcement(self):
        packet = TWO_WORDS + beacon(b"n" * 32) + b"more" * 50
        kept = packet[: len(TWO_WORDS) + ANNOUNCEMENT_BYTES]
        self.assertEqual(self.received(packet), kept)

    def test_drops_other_frames(self):
        for data in (FROM_ROUTER, ACCEPT, ACKNOWLEDGE + b"\0" * 20):
            self.assertIsNone(self.received(SIMPLE + data))


if __name__ == "__main__":
    unittest.main()
