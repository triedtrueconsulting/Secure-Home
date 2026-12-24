"""A private network for the cameras, made by this computer.

It runs on the built-in Wi-Fi, or on the Ethernet port with an outdoor access point
plugged in: python3 -m secure_home.camera_net (starts it, as a service)
"""

import json
import logging
import os
import re
import secrets
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import files

logger = logging.getLogger(__name__)

SETTINGS = files.ETC / "camera-net.json"
LEASES = files.STATE / "camera-leases"
RESERVED = files.ETC / "camera-addresses"
CONNECTION = "secure-home-cameras"
# Some sleeping Tapo cameras are reported not to wake for their own router. So this
# computer has two addresses: it calls cameras from the first (used by default
# because it is listed first), and tells them the second is their router.
CALLER = "10.42.0.2"
ROUTER = "10.42.0.1"
CHANNEL = 6
# No characters that are easy to mix up, because this gets typed into a phone.
LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"


def suggest_password() -> str:
    return "-".join(
        "".join(secrets.choice(LETTERS) for _ in range(4)) for _ in range(4)
    )


def can_make_network(phy_info: str) -> bool:
    """Read "iw phy" output. Many built-in cards can act as an access point."""
    modes = re.search(r"Supported interface modes:\n((?:\s+\* .*\n)+)", phy_info)
    return bool(modes and re.search(r"\* AP$", modes[1], re.MULTILINE))


def find_wifi_card() -> tuple[str | None, str]:
    """Find a card for the camera network. Returns its name, or None and the reason."""
    built_in = []
    for interface in sorted(Path("/sys/class/net").iterdir()):
        if not (interface / "phy80211").exists():
            continue
        if "/usb" in str((interface / "device").resolve()):
            continue  # kept for listening
        built_in.append(interface.name)
        phy = (interface / "phy80211" / "name").read_text().strip()
        info = subprocess.run(
            ["iw", "phy", phy, "info"], capture_output=True, text=True
        )
        if can_make_network(info.stdout):
            return interface.name, ""
    if built_in:
        return None, "The built-in Wi-Fi card cannot make its own network."
    return None, "No built-in Wi-Fi card was found."


def find_ethernet() -> str | None:
    for interface in sorted(Path("/sys/class/net").iterdir()):
        if interface.name.startswith("e") and (interface / "device").exists():
            return interface.name
    return None


def save(kind: str, name: str = "", password: str = "") -> None:
    """Choose the camera network. kind: wifi, cable or none."""
    if kind == "none":
        SETTINGS.unlink(missing_ok=True)
        subprocess.run(
            ["nmcli", "connection", "delete", CONNECTION], capture_output=True
        )
        return
    interface = find_wifi_card()[0] if kind == "wifi" else find_ethernet()
    if interface is None:
        raise ValueError("There is no network port for that")
    if kind == "wifi" and not (1 <= len(name.encode()) <= 32):
        raise ValueError("The network name must have 1 to 32 characters")
    if kind == "wifi" and not re.fullmatch(r"[ -~]{12,63}", password):
        raise ValueError("The Wi-Fi password needs 12 to 63 plain characters")
    settings = {
        "kind": kind,
        "interface": interface,
        "name": name,
        "password": password,
        # The Tapo app needs this to set cameras up and to send its own alerts.
        "internet": True,
    }
    files.write_json(SETTINGS, settings)
    _make_connection(settings)


def _make_connection(settings: dict[str, Any]) -> None:
    subprocess.run(["nmcli", "connection", "delete", CONNECTION], capture_output=True)
    options = {
        "connection.autoconnect-priority": "100",
        "ipv4.method": "manual",
        "ipv4.addresses": f"{CALLER}/24,{ROUTER}/24",
        "ipv4.never-default": "yes",
        "ipv6.method": "disabled",
    }
    kind = ["type", "ethernet"]
    if settings["kind"] == "wifi":
        kind = ["type", "wifi", "ssid", settings["name"]]
        options |= {
            "802-11-wireless.mode": "ap",
            "802-11-wireless.band": "bg",
            "802-11-wireless.channel": str(CHANNEL),
            "802-11-wireless-security.key-mgmt": "wpa-psk",
            "802-11-wireless-security.proto": "rsn",
            "802-11-wireless-security.pairwise": "ccmp",
            "802-11-wireless-security.group": "ccmp",
            "802-11-wireless-security.psk": settings["password"],
        }
    words = [word for option in options.items() for word in option]
    subprocess.run(
        ["nmcli", "connection", "add", "con-name", CONNECTION]
        + ["ifname", settings["interface"], *kind, "--", *words],
        check=True,
        capture_output=True,
    )


def load() -> dict[str, Any] | None:
    return files.read_json(SETTINGS, None)


def connected() -> list[dict[str, str]]:
    """Devices that have joined, from the address list dnsmasq keeps."""
    found = []
    try:
        lines = LEASES.read_text().splitlines()
    except FileNotFoundError:
        return []
    for line in lines:
        _expires, hardware, address, name, *_ = line.split()
        found.append(
            {
                "hardware": hardware,
                "address": address,
                "name": "" if name == "*" else name,
            }
        )
    return sorted(found, key=lambda device: int(device["address"].split(".")[-1]))


def reserve(address: str) -> None:
    """Always give a camera the address it has now."""
    for device in connected():
        if device["address"] == address:
            break
    else:
        return
    lines = RESERVED.read_text().splitlines() if RESERVED.exists() else []
    kept = [
        line
        for line in lines
        if device["hardware"] not in line and not line.endswith(f",{address}")
    ]
    kept.append(f"{device['hardware']},{address}")
    files.write_text(RESERVED, "\n".join(kept) + "\n", 0o644)
    subprocess.run(["systemctl", "kill", "-s", "HUP", "secure-home-camera-net"])


def set_internet(allowed: bool) -> None:
    settings = load()
    if settings is None:
        raise ValueError("There is no camera network")
    files.write_json(SETTINGS, settings | {"internet": allowed})
    subprocess.run(["nft", "-f", "-"], input=firewall(allowed), text=True, check=True)


def firewall(internet: bool) -> str:
    # Refused rather than ignored: cameras that wait for an answer are reported to
    # save clips late or not at all.
    outside = "accept" if internet else "reject"
    return f"""
table inet secure_home_cameras
delete table inet secure_home_cameras
table inet secure_home_cameras {{
  chain clock {{
    type nat hook prerouting priority dstnat;
    # Cameras only ask time servers on the internet, so answer in their place.
    iifname @cameras udp dport 123 redirect
  }}
  chain share {{
    type nat hook postrouting priority srcnat;
    ip saddr 10.42.0.0/24 oifname != @cameras masquerade
  }}
  chain forward {{
    type filter hook forward priority filter;
    ct state established,related accept
    iifname @cameras oifname "secure-home" accept comment "Frigate's sign-in page"
    iifname @cameras {outside}
    oifname @cameras iifname != "secure-home" drop
  }}
  set cameras {{ type ifname; elements = {{ "{load()["interface"]}" }} }}
}}
"""


def run() -> None:
    settings = load()
    interface = settings["interface"]
    subprocess.run(
        ["nft", "add", "element", "inet", "secure_home", "cameras"]
        + ["{", f'"{interface}"', "}"],
        check=True,
    )
    subprocess.run(
        ["nft", "-f", "-"], input=firewall(settings["internet"]), text=True, check=True
    )
    Path("/proc/sys/net/ipv4/ip_forward").write_text("1")
    subprocess.run(["nmcli", "connection", "up", CONNECTION], check=True)
    RESERVED.touch()
    os.execvp(
        "dnsmasq",
        ["dnsmasq", "--keep-in-foreground", "--log-facility=-", "--conf-file=/dev/null"]
        + [f"--interface={interface}", "--except-interface=lo", "--bind-dynamic"]
        + ["--dhcp-range=10.42.0.50,10.42.0.200,12h", "--dhcp-authoritative"]
        + [f"--dhcp-option=option:router,{ROUTER}"]
        + [f"--dhcp-option=option:dns-server,{ROUTER}"]
        + [f"--dhcp-option=option:ntp-server,{ROUTER}"]
        + [f"--dhcp-hostsfile={RESERVED}", f"--dhcp-leasefile={LEASES}"]
        + ["--resolv-file=/run/systemd/resolve/resolv.conf"],
    )


def main() -> None:
    """With an argument, used by the setup questions. Otherwise runs the network."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if sys.argv[1:] == ["options"]:
        name, reason = find_wifi_card()
        print(json.dumps({"wifi": name, "why": reason, "cable": find_ethernet()}))
    elif sys.argv[1:] == ["password"]:
        print(suggest_password())
    elif sys.argv[1:2] == ["save"]:
        try:
            save(*sys.argv[2:3], *os.environ.get("CAMERA_WIFI", "\n").split("\n"))
        except ValueError as error:
            sys.exit(str(error))
    else:
        run()


if __name__ == "__main__":
    main()
