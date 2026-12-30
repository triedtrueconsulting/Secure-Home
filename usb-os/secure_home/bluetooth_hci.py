"""Listens for Bluetooth LE broadcasts through the kernel's raw HCI socket.

The scan is passive: the adapter never sends a scan request, connects or pairs.
"""

import errno
import fcntl
import socket
import struct
import time
from dataclasses import dataclass, replace

from .bluetooth_types import company, device_type

AF_BLUETOOTH = 31
BTPROTO_HCI = 1
SOL_HCI = 0
HCI_FILTER = 2
HCIDEVUP = 0x400448C9
HCIDEVDOWN = 0x400448CA
HCIGETDEVINFO = 0x800448D3
ERFKILL = 132

COMMAND, EVENT = 0x01, 0x04
COMMAND_COMPLETE, COMMAND_STATUS, LE_META = 0x0E, 0x0F, 0x3E
ADVERTISING_REPORT, EXTENDED_REPORT = 0x02, 0x0D
READ_FEATURES = 0x2003
SET_SCAN_PARAMETERS, SET_SCAN_ENABLE = 0x200B, 0x200C
SET_EXTENDED_PARAMETERS, SET_EXTENDED_ENABLE = 0x2041, 0x2042
EXTENDED_ADVERTISING = 1 << 12
PASSIVE = 0x00


class AdapterError(Exception):
    """Carries a short state name for the dashboard."""

    def __init__(self, state: str, detail: str):
        super().__init__(detail)
        self.state = state


@dataclass(frozen=True)
class Report:
    address: str
    fixed: bool  # False when the device changes its address to stay private
    rssi: int
    public: bool = False  # the address was given out by its maker
    type: str | None = None  # such as "Watch", if the device says so
    company: int | None = None  # whose device it is, if it says so


def is_fixed(address_type: int, address: str) -> bool:
    """Public and "random static" addresses stay the same; the rest rotate."""
    return address_type in (0, 2) or int(address[:2], 16) >> 6 == 0b11


def parse_reports(packet: bytes) -> list[Report]:
    """Read the address, the signal strength and what type of device it is.

    The rest of a broadcast, such as the device's name, is not kept.
    """
    if len(packet) < 5 or packet[0] != EVENT or packet[1] != LE_META:
        return []
    # Where a report keeps its address type, address, signal strength and data
    # length, and whether the signal strength comes after the data instead.
    if packet[3] == ADVERTISING_REPORT:
        type_at, address_at, rssi_at, length_at, header, extra = 1, 2, None, 8, 9, 1
    elif packet[3] == EXTENDED_REPORT:
        type_at, address_at, rssi_at, length_at, header, extra = 2, 3, 13, 23, 24, 0
    else:
        return []
    reports = []
    start = 5
    for _ in range(packet[4]):
        if len(packet) < start + header:
            break
        length_place = start + length_at
        end = start + header + packet[length_place]
        if len(packet) < end + extra:
            break
        address_type = packet[start + type_at]
        raw = packet[start + address_at : start + address_at + 6]
        address = raw[::-1].hex(":").upper()
        position = end if rssi_at is None else start + rssi_at
        rssi = struct.unpack_from("b", packet, position)[0]
        start = end + extra
        # 127 means the strength is unknown, and 0xFF that no address was sent.
        if rssi != 127 and address_type != 0xFF:
            fixed = is_fixed(address_type, address)
            data = packet[end - packet[length_place] : end]
            public = address_type in (0, 2)
            says = device_type(data), company(data)
            reports.append(Report(address, fixed, rssi, public, *says))
    return reports


def open_adapter(index: int = 0) -> socket.socket:
    """Turn the adapter on and return a socket that receives its LE events."""
    try:
        sock = socket.socket(AF_BLUETOOTH, socket.SOCK_RAW, BTPROTO_HCI)
    except OSError as error:
        raise AdapterError("no_adapter", f"No Bluetooth support: {error}") from error
    try:
        try:
            fcntl.ioctl(sock.fileno(), HCIDEVUP, index)
        except OSError as error:
            if error.errno == ERFKILL:
                raise AdapterError("blocked", "Bluetooth is switched off") from error
            if error.errno == errno.ENODEV:
                raise AdapterError("no_adapter", "No Bluetooth adapter") from error
            if error.errno != errno.EALREADY:
                raise
        info = bytearray(128)
        struct.pack_into("<H", info, 0, index)
        fcntl.ioctl(sock.fileno(), HCIGETDEVINFO, info)
        if not info[25] & 0x40:  # LMP feature byte 4, bit 6
            raise AdapterError("no_le", "This adapter is too old for Bluetooth LE")
        events = 1 << COMMAND_COMPLETE | 1 << COMMAND_STATUS | 1 << LE_META
        event_filter = struct.pack(
            "<IIIH2x", 1 << EVENT, events & 0xFFFFFFFF, events >> 32, 0
        )
        sock.setsockopt(SOL_HCI, HCI_FILTER, event_filter)
        sock.bind((index,))
    except OSError as error:
        sock.close()
        raise AdapterError("error", str(error)) from error
    except AdapterError:
        sock.close()
        raise
    return sock


def close_adapter(sock: socket.socket, index: int = 0) -> None:
    """Turn the adapter off, which saves power and lets pairing set it up."""
    try:
        fcntl.ioctl(sock.fileno(), HCIDEVDOWN, index)
    except OSError:
        pass  # it was unplugged
    sock.close()


class Listener:
    def __init__(self, sock, duty: float = 0.5):
        self.sock = sock
        interval = 160  # 100 ms, in units of 0.625 ms
        window = max(4, min(interval, round(interval * duty)))
        scan = struct.pack("<BHH", PASSIVE, interval, window)
        answer, _ = self._command(READ_FEATURES)
        # Bluetooth 5 adapters refuse the older commands once Linux has used any
        # of the newer ones, which it does when it turns the adapter on.
        self.extended = bool(int.from_bytes(answer, "little") & EXTENDED_ADVERTISING)
        self._enable(False)
        if self.extended:
            one_megabit = b"\x01"
            self._command(SET_EXTENDED_PARAMETERS, b"\0\0" + one_megabit + scan)
        else:
            self._command(SET_SCAN_PARAMETERS, scan + b"\0\0")

    def listen(self, seconds: float) -> list[Report]:
        """Return the strongest report from each device heard.

        The adapter drops repeats itself, so the processor wakes about once per
        device. Restarting the scan clears its memory for the next window.
        """
        self._enable(False)
        heard: dict[str, Report] = {}
        self._collect(heard, self._enable(True))
        deadline = time.monotonic() + seconds
        while (left := deadline - time.monotonic()) > 0:
            packet = self._receive(left)
            if packet:
                self._collect(heard, [packet])
        return list(heard.values())

    @staticmethod
    def _collect(heard: dict[str, Report], packets: list[bytes]) -> None:
        for packet in packets:
            for report in parse_reports(packet):
                known = heard.get(report.address, report)
                # A device may say what it is in only some of its broadcasts.
                heard[report.address] = replace(
                    max(known, report, key=lambda one: one.rssi),
                    type=known.type or report.type,
                    company=known.company or report.company,
                )

    def _enable(self, on: bool) -> list[bytes]:
        # Stopping a scan that isn't running is refused, which is harmless.
        if self.extended:
            opcode, data = SET_EXTENDED_ENABLE, bytes([on, 1, 0, 0, 0, 0])
        else:
            opcode, data = SET_SCAN_ENABLE, bytes([on, 1])
        return self._command(opcode, data, check=on)[1]

    def _command(
        self, opcode: int, data: bytes = b"", check: bool = True
    ) -> tuple[bytes, list[bytes]]:
        """Send a command. Returns its answer, and other packets seen meanwhile."""
        others = []
        try:
            self.sock.send(struct.pack("<BHB", COMMAND, opcode, len(data)) + data)
        except OSError as error:
            raise AdapterError("error", str(error)) from error
        deadline = time.monotonic() + 2
        while (left := deadline - time.monotonic()) > 0:
            packet = self._receive(left)
            if not packet or len(packet) < 7:
                continue
            if packet[1] == COMMAND_COMPLETE:
                answered, status = struct.unpack_from("<HB", packet, 4)
                answer = packet[7:]
            elif packet[1] == COMMAND_STATUS:
                status, _, answered = struct.unpack_from("<BBH", packet, 3)
                answer = b""
            else:
                others.append(packet)
                continue
            if answered != opcode:
                continue
            if status and check:
                raise AdapterError("error", f"Adapter refused with code {status}")
            return answer, others
        raise AdapterError("error", "The Bluetooth adapter stopped answering")

    def _receive(self, timeout: float) -> bytes | None:
        self.sock.settimeout(timeout)
        try:
            packet = self.sock.recv(1024)
        except TimeoutError:
            return None
        except OSError as error:
            raise AdapterError("error", str(error)) from error
        if not packet:
            raise AdapterError("error", "The Bluetooth adapter was removed")
        return packet
