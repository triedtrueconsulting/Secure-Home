"""Receives what small ESP32 sensors around the property heard.

Each sensor sends one signed UDP packet per window, even when it heard nothing,
so a sensor that stops can be told apart from a quiet spot. Packet layout:

    "SHB1", id length, id, counter (8 bytes, big endian), device count,
    then per device: address type, address (6, as sent on air), signal strength,
    then an HMAC-SHA256 of everything before it, made with that sensor's key.
"""

import hashlib
import hmac
import logging
import socket
import struct

from .bluetooth_hci import Report, is_fixed

log = logging.getLogger("bluetooth")

PORT = 8767
MAGIC = b"SHB1"


class RemoteSensors:
    """`sensors` is a list of {"id", "zone", "key"} from the settings file."""

    def __init__(self, sensors: list[dict], port: int = PORT):
        self.sensors = {s["id"].encode(): s for s in sensors}
        self.keys = {s["id"].encode(): bytes.fromhex(s["key"]) for s in sensors}
        if any(len(key) < 16 for key in self.keys.values()):
            raise ValueError("Each sensor key needs at least 32 hex digits")
        self.counters: dict[bytes, int] = {}
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("0.0.0.0", port))
        self.sock.setblocking(False)

    def read(self) -> dict[str, list[Report]]:
        """Empty the socket. Called once per window, so it adds no wake-ups."""
        zones: dict[str, dict[str, Report]] = {}
        for _ in range(1000):
            try:
                packet = self.sock.recv(2048)
            except BlockingIOError:
                break
            parsed = self._parse(packet)
            if parsed is None:
                continue
            zone, reports = parsed
            heard = zones.setdefault(zone, {})
            for report in reports:
                known = heard.get(report.address)
                if known is None or report.rssi > known.rssi:
                    heard[report.address] = report
        return {zone: list(heard.values()) for zone, heard in zones.items()}

    def _parse(self, packet: bytes) -> tuple[str, list[Report]] | None:
        if len(packet) < 46 or packet[:4] != MAGIC:
            return None
        end = 5 + packet[4]
        sensor = packet[5:end]
        key = self.keys.get(sensor)
        body, signature = packet[:-32], packet[-32:]
        if key is None or len(body) < end + 9:
            return None
        if not hmac.compare_digest(
            hmac.new(key, body, hashlib.sha256).digest(), signature
        ):
            log.warning("Ignored a packet with a wrong key")
            return None
        counter, count = struct.unpack_from(">QB", body, end)
        if len(body) != end + 9 + count * 8:
            return None
        if counter <= self.counters.get(sensor, -1):  # a replayed packet
            return None
        self.counters[sensor] = counter
        reports = []
        for position in range(end + 9, len(body), 8):
            kind = body[position]
            address = body[position + 1 : position + 7][::-1].hex(":").upper()
            rssi = struct.unpack_from("b", body, position + 7)[0]
            if rssi != 127:
                fixed = is_fixed(kind, address)
                reports.append(Report(address, fixed, rssi, public=kind in (0, 2)))
        return self.sensors[sensor]["zone"], reports

    def close(self) -> None:
        self.sock.close()
