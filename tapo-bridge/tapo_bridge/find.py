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
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as asking:
        asking.setblocking(False)
        for _ in range(ROUNDS):
            for host in hosts:
                for port in PORTS:
                    try:
                        asking.sendto(question, (host, port))
                    except OSError:
                        pass  # nobody at that address
                _collect(asking, found, 0.002)  # also spreads the questions out
            _collect(asking, found, ROUND_SECONDS)
    cameras = [{"address": host} | camera for host, camera in found.items()]
    return sorted(cameras, key=lambda one: ipaddress.IPv4Address(one["address"]))


def _collect(asking: socket.socket, found: dict, seconds: float) -> None:
    end = time.monotonic() + seconds
    while (left := end - time.monotonic()) > 0:
        if not select.select([asking], [], [], left)[0]:
            return
        try:
            data, (host, _port) = asking.recvfrom(65535)
        except OSError:
            continue  # an address that refused the last question
        if camera := read_answer(data):
            found[host] = camera


if __name__ == "__main__":
    print(json.dumps(find(sys.argv[1:])))
