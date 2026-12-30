"""Look for Tapo cameras on a network: python -m tapo_bridge.find 192.168.1.0/24

Prints a JSON list. The question needs no password and does not wake a camera.
"""

import ipaddress
import json
import select
import socket
import sys
import time

from .camera import find_value
from .discovery import HEADER, PORT, build_question

# Battery cameras answer on the first, and cameras with a cable on the second.
PORTS = (PORT, 20002)
ROUNDS = 2
ROUND_SECONDS = 2.5
# A home network has 254 addresses. This keeps a mistake from asking a whole company.
MAX_ADDRESSES = 1024
# Questions to unused addresses wait in the socket for seconds, and Linux refuses more
# after about 160 of them. So a socket only asks this many addresses, PORTS times ROUNDS.
SOCKET_ADDRESSES = 32


def read_answer(data: bytes) -> dict[str, str | None] | None:
    """What answered, or None if it is not a camera."""
    try:
        answer = json.loads(data[HEADER.size :])
    except ValueError:
        return None
    kind = find_value(answer, "device_type")
    if not isinstance(kind, str) or "CAMERA" not in kind.upper():
        return None
    model = find_value(answer, "device_model")
    # The same whether the camera sleeps or not, and whatever its address is
    number = find_value(answer, "mac") or find_value(answer, "device_id")
    return {
        "model": model if isinstance(model, str) else None,
        "id": number.upper() if isinstance(number, str) else None,
    }


def find(networks: list[str]) -> list[dict[str, str | None]]:
    hosts = [
        str(host)
        for network in networks
        for host in ipaddress.IPv4Network(network, strict=False).hosts()
    ]
    if len(hosts) > MAX_ADDRESSES:
        raise ValueError("That network is too large to search")
    found: dict[str, dict[str, str | None]] = {}
    question = build_question()
    groups = [
        (
            socket.socket(socket.AF_INET, socket.SOCK_DGRAM),
            hosts[i : i + SOCKET_ADDRESSES],
        )
        for i in range(0, len(hosts), SOCKET_ADDRESSES)
    ]
    sockets = [asking for asking, _ in groups]
    try:
        for asking in sockets:
            asking.setblocking(False)
        for _ in range(ROUNDS):
            for asking, group in groups:
                for host in group:
                    for port in PORTS:
                        try:
                            asking.sendto(question, (host, port))
                        except OSError:
                            pass  # nobody at that address
                    _collect(sockets, found, 0.002)  # also spreads the questions out
            _collect(sockets, found, ROUND_SECONDS)
    finally:
        for asking in sockets:
            asking.close()
    cameras = [{"address": host} | camera for host, camera in found.items()]
    return sorted(cameras, key=lambda one: ipaddress.IPv4Address(one["address"]))


def _collect(sockets: list[socket.socket], found: dict, seconds: float) -> None:
    end = time.monotonic() + seconds
    while (left := end - time.monotonic()) > 0:
        ready = select.select(sockets, [], [], left)[0]
        if not ready:
            return
        for asking in ready:
            try:
                data, (host, _port) = asking.recvfrom(65535)
            except OSError:
                continue  # an address that refused the last question
            if camera := read_answer(data):
                found[host] = camera


if __name__ == "__main__":
    print(json.dumps(find(sys.argv[1:])))
