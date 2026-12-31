"""A private network for the cameras, made by this computer.

It runs on the built-in Wi-Fi, or on the Ethernet port with an outdoor access point
plugged in: python3 -m secure_home.camera_net (starts it, as a service)
"""

import ipaddress
import json
import logging
import os
import re
import secrets
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

from . import files

logger = logging.getLogger(__name__)

SETTINGS = files.ETC / "camera-net.json"
# Settings of a camera network that made room for the router's Wi-Fi, or was turned off
ASIDE = files.ETC / "camera-net-aside.json"
SERVICE = "secure-home-camera-net"
LEASES = files.STATE / "camera-leases"
RESERVED = files.ETC / "camera-addresses"
CONNECTION = "secure-home-cameras"
CONNECTION_FILE = Path(
    f"/etc/NetworkManager/system-connections/{CONNECTION}.nmconnection"
)
# Some sleeping Tapo cameras are reported not to wake for their own router. So this
# computer has two addresses: it calls cameras from the first (used by default
# because it is listed first), and tells them the second is their router.
CALLER = "10.42.0.2"
ROUTER = "10.42.0.1"
NETWORK = ipaddress.IPv4Network("10.42.0.0/24")
CHANNEL = 6
# Drivers of the Alfa AWUS036NHA (Atheros AR9271) and the older AWUS036H, which listen
LISTENING_DRIVERS = ("ath9k_htc", "rtl8187")
# Made by router_wifi, on the same card as the camera network
SECOND_INTERFACE = "router0"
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
        if interface.name == SECOND_INTERFACE:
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
        forget_aside()
        CONNECTION_FILE.unlink(missing_ok=True)
        subprocess.run(["nmcli", "connection", "reload"], check=True)
        return
    interface = find_wifi_card()[0] if kind == "wifi" else find_ethernet()
    if interface is None:
        raise ValueError("There is no network port for that")
    if kind == "wifi" and not (1 <= len(name.encode()) <= 32):
        raise ValueError("The network name must have 1 to 32 characters")
    if kind == "wifi" and not re.fullmatch(r"[!-\[\]-~]{12,63}", password):
        raise ValueError(
            "The Wi-Fi password needs 12 to 63 letters, numbers or signs, without spaces"
        )
    settings = {
        "kind": kind,
        "interface": interface,
        "name": name,
        "password": password,
        # The Tapo app needs this to set cameras up and to send its own alerts.
        "internet": True,
    }
    _write(settings)
    forget_aside()


def _write(settings: dict[str, Any]) -> None:
    files.write_json(SETTINGS, settings)
    files.write_text(CONNECTION_FILE, connection_file(settings))
    subprocess.run(["nmcli", "connection", "reload"], check=True)


def changed() -> int | None:
    """Something else after each change of the network, such as of its channel."""
    try:
        return SETTINGS.stat().st_mtime_ns
    except FileNotFoundError:
        return None


def set_channel(channel: int) -> bool:
    """Move the network. Its devices follow by themselves. Returns whether it moved."""
    settings = load()
    if settings is None or settings.get("channel", CHANNEL) == channel:
        return False
    _write(settings | {"channel": channel})
    subprocess.run(["nmcli", "connection", "up", CONNECTION], check=True)
    # Whoever looks at changed() may have looked before the network had moved.
    os.utime(SETTINGS)
    return True


def put_aside(by_owner: bool = False) -> None:
    """Turn the network off, but remember it. by_owner: until somebody turns it on."""
    settings = load()
    subprocess.run(["systemctl", "stop", SERVICE], check=True)
    subprocess.run(["nmcli", "connection", "down", CONNECTION], check=False)
    files.write_json(ASIDE, settings | {"by_owner": by_owner})
    SETTINGS.unlink()
    CONNECTION_FILE.unlink(missing_ok=True)
    subprocess.run(["nmcli", "connection", "reload"], check=True)
    # The card may join the router next, and those devices are not cameras.
    subprocess.run(
        ["nft", "delete", "table", "inet", "secure_home_cameras"], check=False
    )
    subprocess.run(
        ["nft", "flush", "set", "inet", "secure_home", "cameras"], check=False
    )


def aside() -> dict[str, Any] | None:
    return files.read_json(ASIDE, None)


def bring_back(by_owner: bool = False) -> None:
    """Turn on the network that was put aside, unless its owner wants it off."""
    settings = aside()
    if settings is None or (settings.pop("by_owner", False) and not by_owner):
        return
    _write(settings)
    forget_aside()
    subprocess.run(["systemctl", "--no-block", "restart", SERVICE], check=True)


def forget_aside() -> None:
    ASIDE.unlink(missing_ok=True)


def connection_file(settings: dict[str, Any]) -> str:
    """The network in NetworkManager's own format.

    Written by hand because nmcli stores it through netplan here, which turns an
    access point's fixed addresses into NetworkManager's own address sharing.
    """
    lines = [
        "[connection]",
        f"id={CONNECTION}",
        f"uuid={uuid.uuid5(uuid.NAMESPACE_DNS, CONNECTION)}",
        f"type={'wifi' if settings['kind'] == 'wifi' else 'ethernet'}",
        f"interface-name={settings['interface']}",
        "autoconnect-priority=100",
    ]
    if settings["kind"] == "wifi":
        name = "".join(f"{byte};" for byte in settings["name"].encode())
        lines += [
            "[wifi]",
            "mode=ap",
            "band=bg",
            f"channel={settings.get('channel', CHANNEL)}",
            f"ssid={name}",
            "[wifi-security]",
            "key-mgmt=wpa-psk",
            "proto=rsn;",
            "pairwise=ccmp;",
            "group=ccmp;",
            f"psk={settings['password']}",
        ]
    lines += [
        "[ipv4]",
        "method=manual",
        f"address1={CALLER}/24",
        f"address2={ROUTER}/24",
        "never-default=true",
        "[ipv6]",
        "method=disabled",
    ]
    return "\n".join(lines) + "\n"


def is_inside(address: str) -> bool:
    return ipaddress.IPv4Address(address) in NETWORK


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
        words = line.split()
        if len(words) < 4:  # cut short by a full drive or a power cut
            continue
        _expires, hardware, address, name, *_ = words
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
    subprocess.run(["systemctl", "kill", "-s", "HUP", SERVICE])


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
    iifname @cameras oifname "secure-home" tcp dport 8971 accept comment "Frigate's sign-in page"
    iifname @cameras ip daddr {{ 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16 }} reject comment "Other computers on the property"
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
    from . import router_wifi  # it needs this module too

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if sys.argv[1:] == ["options"]:
        name, reason = find_wifi_card()
        print(json.dumps({"wifi": name, "why": reason, "cable": find_ethernet()}))
    elif sys.argv[1:] == ["password"]:
        print(suggest_password())
    elif sys.argv[1:2] == ["save"]:
        try:
            save(*sys.argv[2:3], *os.environ.get("CAMERA_WIFI", "\n").split("\n"))
            router_wifi.settle()
        except ValueError as error:
            sys.exit(str(error))
    else:
        run()


if __name__ == "__main__":
    main()
