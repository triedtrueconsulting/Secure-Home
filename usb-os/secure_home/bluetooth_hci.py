"""Listens for Bluetooth LE broadcasts through the kernel's raw HCI socket.

The scan is passive: the adapter never sends a scan request, connects or pairs.
"""

import errno
import fcntl
import socket
import struct
import time
from dataclasses import dataclass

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
ADVERTISING_REPORT = 0x02
SET_SCAN_PARAMETERS, SET_SCAN_ENABLE = 0x200B, 0x200C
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


def is_fixed(address_type: int, address: str) -> bool:
    """Public and "random static" addresses stay the same; the rest rotate."""
    return address_type in (0, 2) or int(address[:2], 16) >> 6 == 0b11


def parse_reports(packet: bytes) -> list[Report]:
    """Read the address type, address and signal strength, and nothing else."""
    if len(packet) < 5 or packet[0] != EVENT or packet[1] != LE_META:
        return []
    if packet[3] != ADVERTISING_REPORT:
        return []
    reports = []
    position = 5
    for _ in range(packet[4]):
        if len(packet) < position + 10:
            break
        address_type = packet[position + 1]
        address = packet[position + 2 : position + 8][::-1].hex(":").upper()
        end = position + 9 + packet[position + 8]
        if len(packet) <= end:
            break
        rssi = struct.unpack_from("b", packet, end)[0]
        position = end + 1
        if rssi != 127:  # 127 means the adapter could not measure it
            reports.append(Report(address, is_fixed(address_type, address), rssi))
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
        self._enable(False)
        parameters = struct.pack("<BHHBB", PASSIVE, interval, window, 0, 0)
        self._command(SET_SCAN_PARAMETERS, parameters)

    def listen(self, seconds: float) -> list[Report]:
        """Return the strongest report from each device heard.

        The adapter drops repeats itself, so the processor wakes about once per
        device. Restarting the scan clears its memory for the next window.
        """
        self._enable(False)
        heard: dict[str, Report] = {}
        self._collect(heard, self._command(SET_SCAN_ENABLE, b"\x01\x01"))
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
                known = heard.get(report.address)
                if known is None or report.rssi > known.rssi:
                    heard[report.address] = report

    def _enable(self, on: bool) -> None:
        # Stopping a scan that isn't running is refused, which is harmless.
        self._command(SET_SCAN_ENABLE, bytes([on, 1]), check=on)

    def _command(self, opcode: int, data: bytes, check: bool = True) -> list[bytes]:
        """Send a command, wait for the answer, and return other packets seen."""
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
            elif packet[1] == COMMAND_STATUS:
                status, _, answered = struct.unpack_from("<BBH", packet, 3)
            else:
                others.append(packet)
                continue
            if answered != opcode:
                continue
            if status and check:
                raise AdapterError("error", f"Adapter refused with code {status}")
            return others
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
