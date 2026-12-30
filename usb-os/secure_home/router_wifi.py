"""Joins the owner's own router over Wi-Fi: python3 -m secure_home.router_wifi

That network may be hidden. It leads to the internet, the TrueNAS and cameras that use
the router. There are three ways, chosen by what this computer has:

- usb: a USB Wi-Fi adapter that is not the one for listening. Nothing else changes.
- shared: the built-in card makes the camera network and joins the router at once.
  Both then have to be on the same channel, so the camera network follows the router.
- alone: the built-in card can only do one of the two, or there is no camera network
  on it. A camera network that was there is put aside until this is turned off.

Others may use the same router, so everything on it counts as a stranger: it only
reaches the phone app's service, and is not told what this computer is.
"""

import ipaddress
import json
import logging
import re
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from . import camera_net, files

logger = logging.getLogger(__name__)

SERVICE = "secure-home-router"
SETTINGS = files.ETC / "router-wifi.json"
NOW = files.RUN / "router-wifi.json"
CONNECTION = "secure-home-router"
CONNECTION_FILE = camera_net.CONNECTION_FILE.with_name(f"{CONNECTION}.nmconnection")
CARDS = Path("/sys/class/net")
# The built-in card's second side, when it does both
SECOND = camera_net.SECOND_INTERFACE
# Channels on which a computer may make a network everywhere
LAST_CHANNEL = 11
CHECK_SECONDS = 10
# While the router is off. Each search takes the card away from the cameras for a moment.
RETRY_SECONDS = 60
FIRST_RETRY_SECONDS = 3
# How often to try new details before saying that they don't work
FIRST_TRIES = 5
# A right password can fail once, when the signal is weak.
REFUSALS = 2
CONNECT_SECONDS = 45

NOT_FOUND = (
    "The router's Wi-Fi was not found. The name must match exactly, with capital "
    "letters. The laptop may also be too far away"
)
NOT_FOUND_SHARED = (
    f"{NOT_FOUND}, or the router may only use 5 GHz. This needs its 2.4 GHz Wi-Fi"
)
REFUSED = "The router refused the password. Type it again"
FAILED = "The router did not let this computer in. Try again in a minute"
HIGH_CHANNEL = (
    "The router's 2.4 GHz Wi-Fi uses channel 12 or higher. Set it to 1, 6 or 11"
)
SAME_ADDRESSES = (
    "The router uses the same addresses as the camera Wi-Fi (10.42.0.x). "
    "Change the router's address range"
)


class RouterError(Exception):
    """The router can't be joined now, with a reason to show."""


# What this computer has


def can_share(phy_info: str) -> bool:
    """Read "iw phy" output: whether a card can join and make a network at once."""
    part = phy_info.partition("valid interface combinations:")[2]
    for one in re.split(r"^\s+\* ", part, flags=re.MULTILINE)[1:]:
        total = re.search(r"total <= (\d+)", one)
        if not total or int(total[1]) < 2:
            continue
        groups = [
            ({kind.strip() for kind in kinds.split(",")}, int(most))
            for kinds, most in re.findall(r"#\{([^}]*)\} <= (\d+)", one)
        ]
        for number, (kinds, most) in enumerate(groups):
            if "managed" not in kinds:
                continue
            if "AP" in kinds and most >= 2:
                return True
            if any("AP" in g[0] for i, g in enumerate(groups) if i != number):
                return True
    return False


def find_card() -> tuple[str, str] | None:
    """How to join the router, and with which card."""
    built_in = []
    for card in sorted(CARDS.iterdir()):
        if not (card / "phy80211").exists() or card.name == SECOND:
            continue
        if "/usb" not in str((card / "device").resolve()):
            built_in.append(card)
            continue
        driver = (card / "device" / "driver").resolve().name
        if driver not in camera_net.LISTENING_DRIVERS:
            return "usb", card.name
    if not built_in:
        return None
    network = camera_net.load() or {}
    if network.get("kind") == "wifi":
        for card in built_in:
            if card.name == network["interface"] and can_share(_phy_info(card)):
                return "shared", card.name
    return "alone", built_in[0].name


def _phy_info(card: Path) -> str:
    phy = (card / "phy80211" / "name").read_text().strip()
    return _run("iw", "phy", phy, "info").stdout


def _run(*command: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, capture_output=True, text=True)


# Used by the control center


def load() -> dict[str, Any] | None:
    return files.read_json(SETTINGS, None)


def interface() -> str | None:
    """The card that belongs to the router, so that nothing else takes it."""
    return (load() or {}).get("interface")


def connect(body: dict[str, Any]) -> None:
    name, password = str(body.get("name", "")), str(body.get("password", ""))
    if not 1 <= len(name.encode()) <= 32:
        raise ValueError("Enter the name of the router's Wi-Fi, up to 32 characters")
    if not re.fullmatch(r"[ -~]{8,63}", password):
        raise ValueError("A Wi-Fi password has 8 to 63 letters, numbers or signs")
    if load():
        disconnect()
    found = find_card()
    if found is None:
        raise ValueError("No Wi-Fi card was found for the router")
    how, card = found
    replaces = how == "alone" and _uses(card)
    if replaces and body.get("replace") is not True:
        raise ValueError("Agree first that the camera Wi-Fi is turned off")
    if replaces:
        camera_net.put_aside()
    settings = {
        "name": name,
        "password": password,
        "how": how,
        "card": card,
        "interface": SECOND if how == "shared" else card,
        # Until it worked once, a failure undoes everything.
        "worked": False,
    }
    files.write_json(SETTINGS, settings)
    _publish("connecting")
    if how == "usb":  # it may have been used for listening until now
        _run("systemctl", "restart", "secure-home-wifi")
    subprocess.run(["systemctl", "--no-block", "restart", SERVICE], check=True)


def _uses(card: str) -> bool:
    network = camera_net.load() or {}
    return network.get("kind") == "wifi" and network["interface"] == card


def disconnect(_body: dict[str, Any] | None = None) -> None:
    _run("systemctl", "stop", SERVICE)
    _undo()
    NOW.unlink(missing_ok=True)


def _undo() -> None:
    """Forget the router, and bring back a camera network that made room for it."""
    settings = load()
    _run("nmcli", "connection", "down", CONNECTION)
    SETTINGS.unlink(missing_ok=True)
    CONNECTION_FILE.unlink(missing_ok=True)
    _run("nmcli", "connection", "reload")
    if settings and settings["how"] == "shared":
        _run("iw", "dev", SECOND, "del")
    _run("nft", "delete", "table", "inet", "secure_home_router")
    camera_net.bring_back()


def view() -> dict[str, Any]:
    settings = load()
    now = files.read_json(NOW, {})
    if settings:
        if time.time() - now.get("time", 0) > 3 * RETRY_SECONDS:
            now = {"state": "connecting"}
        names = ("state", "address", "signal", "problem")
        shown = {name: now.get(name) for name in names}
        return shown | {
            "name": settings["name"],
            "how": settings["how"],
            # To find it in the router's list, where it has no name
            "hardware": _hardware(settings["interface"]),
        }
    found = find_card()
    how = found[0] if found else None
    replaces = (camera_net.load() or {}).get("name") if how == "alone" else None
    if found and replaces and not _uses(found[1]):
        replaces = None
    return {
        "state": "off",
        "problem": now.get("problem"),
        "how": how,
        # The camera network that would have to go
        "replaces": replaces,
    }


def _hardware(card: str) -> str | None:
    try:
        return (CARDS / card / "address").read_text().strip()
    except OSError:
        return None


def networks() -> set[str]:
    """Transmitters of the router this computer has joined."""
    card = interface()
    words = _run("iw", "dev", card, "link").stdout.split() if card else []
    return {words[2].lower()} if words[:2] == ["Connected", "to"] else set()


def settle() -> None:
    """Fit in with a camera network that the setup questions have just changed."""
    settings = load()
    if settings is None:
        return
    camera_net.forget_aside()
    found = find_card()
    if found and (settings["how"], settings["card"]) == found:
        return
    if found is None or (found[0] == "alone" and _uses(found[1])):
        SETTINGS.unlink(missing_ok=True)
        CONNECTION_FILE.unlink(missing_ok=True)
        return
    how, card = found
    settings |= {"how": how, "card": card}
    settings["interface"] = SECOND if how == "shared" else card
    files.write_json(SETTINGS, settings)


# The owner's network, by Wi-Fi or cable


def home_network(routes: str | None = None, addresses: str | None = None) -> str | None:
    """The network that leads to the internet, such as 192.168.1.0/24."""
    if routes is None:
        routes = _run("ip", "-j", "-4", "route", "show", "default").stdout
    ways = sorted(json.loads(routes or "[]"), key=lambda way: way.get("metric", 0))
    if not ways:
        return None
    if addresses is None:
        card = ways[0]["dev"]
        addresses = _run("ip", "-j", "-4", "address", "show", "dev", card).stdout
    for one in json.loads(addresses or "[]"):
        for address in one.get("addr_info", []):
            own = ipaddress.IPv4Interface(f"{address['local']}/{address['prefixlen']}")
            if own.is_private and own.ip not in camera_net.NETWORK:
                # A larger network takes too long to search.
                size = max(own.network.prefixlen, 24)
                return str(ipaddress.IPv4Network(f"{own.ip}/{size}", strict=False))
    return None


# The service


def connection_file(settings: dict[str, Any], bssid: str | None = None) -> str:
    """The network in NetworkManager's own format, which allows a hidden name."""
    name = "".join(f"{byte};" for byte in settings["name"].encode())
    # Spaces at the start would be dropped, and a backslash has a meaning there.
    password = settings["password"].replace("\\", "\\\\").replace(" ", "\\s")
    lines = [
        "[connection]",
        f"id={CONNECTION}",
        f"uuid={uuid.uuid5(uuid.NAMESPACE_DNS, CONNECTION)}",
        "type=wifi",
        f"interface-name={settings['interface']}",
        # This service decides when, because the camera network may have to move first.
        "autoconnect=false",
        "[wifi]",
        "mode=infrastructure",
        "hidden=true",
        f"ssid={name}",
    ]
    if bssid:
        lines += ["band=bg", f"bssid={bssid}"]
    lines += [
        "[wifi-security]",
        "key-mgmt=wpa-psk",
        f"psk={password}",
        "[ipv4]",
        "method=auto",
        # The name would tell everyone on the router what this computer does.
        "dhcp-send-hostname=false",
        "[ipv6]",
        "method=disabled",
    ]
    return "\n".join(lines) + "\n"


def firewall(card: str) -> str:
    """Closes on this card what nftables.conf leaves open for the owner's own network.

    A rule can only refuse here. What passes still has to pass the other rules.
    """
    return f"""
table inet secure_home_router
delete table inet secure_home_router
table inet secure_home_router {{
  chain input {{
    type filter hook input priority filter - 1;
    iifname != "{card}" return
    ct state established,related return
    udp sport 67 udp dport 68 return
    ip protocol icmp return
    tcp dport 8790 return comment "Phone app and TrueNAS, which need a code"
    drop
  }}
  chain forward {{
    type filter hook forward priority filter - 1;
    iifname "{card}" ct state new drop
  }}
  chain output {{
    type filter hook output priority filter - 1;
    oifname "{card}" udp dport 5353 drop comment "Would announce secure-home.local"
  }}
}}
"""


def _protect(card: str) -> None:
    subprocess.run(["nft", "-f", "-"], input=firewall(card), text=True, check=True)


def read_scan(listing: str, name: str) -> list[tuple[float, str, int]]:
    """Signal, address and channel of each 2.4 GHz transmitter with this name."""
    found = []
    for part in re.split(r"^BSS ", listing, flags=re.MULTILINE)[1:]:
        shown = re.search(r"^\tSSID: (.*)$", part, re.MULTILINE)
        frequency = re.search(r"^\tfreq: (\d+)", part, re.MULTILINE)
        signal = re.search(r"^\tsignal: (-?[\d.]+)", part, re.MULTILINE)
        if not (shown and frequency and signal):
            continue
        plain = re.sub(
            rb"\\x([0-9a-f]{2})",
            lambda code: bytes([int(code[1], 16)]),
            shown[1].encode(),
        )
        if plain != name.encode():
            continue
        megahertz = int(frequency[1])
        if 2412 <= megahertz <= 2484:
            channel = 14 if megahertz == 2484 else (megahertz - 2407) // 5
            found.append((float(signal[1]), part[:17], channel))
    return sorted(found, reverse=True)


def _make_room(settings: dict[str, Any]) -> str:
    """Move the camera network to the router's channel. Returns the router's address."""
    if not (CARDS / SECOND).exists():
        phy = (CARDS / settings["card"] / "phy80211" / "name").read_text().strip()
        _run("iw", "phy", phy, "interface", "add", SECOND, "type", "managed")
        _run("nmcli", "device", "set", SECOND, "managed", "yes")
    _run("ip", "link", "set", SECOND, "up")
    frequencies = [str(2407 + 5 * channel) for channel in range(1, 14)]
    for _ in range(3):  # another program may be searching at this moment
        scan = _run("iw", "dev", SECOND, "scan", "freq", *frequencies)
        # The second search asks for the hidden name. The first is for the others.
        asked = _run(
            "iw", "dev", SECOND, "scan", "freq", *frequencies, "ssid", settings["name"]
        )
        if found := read_scan(scan.stdout + asked.stdout, settings["name"]):
            break
        time.sleep(1)
    else:
        raise RouterError(NOT_FOUND_SHARED)
    _signal, bssid, channel = found[0]
    if channel > LAST_CHANNEL:
        raise RouterError(HIGH_CHANNEL)
    if camera_net.set_channel(channel):
        logger.info("The camera network moved to the router's channel %s", channel)
    return bssid


def join(settings: dict[str, Any]) -> None:
    bssid = _make_room(settings) if settings["how"] == "shared" else None
    files.write_text(CONNECTION_FILE, connection_file(settings, bssid))
    _run("nmcli", "connection", "reload")
    _run("nmcli", "device", "set", settings["interface"], "managed", "yes")
    result = _run("nmcli", "-w", str(CONNECT_SECONDS), "connection", "up", CONNECTION)
    if result.returncode:
        raise RouterError(explain(result.stderr))


def explain(message: str) -> str:
    logger.info("%s", message.strip())
    if "ecrets were required" in message:
        return REFUSED
    if "could not be found" in message:
        return NOT_FOUND
    return FAILED


def state(settings: dict[str, Any]) -> dict[str, Any]:
    """Address and signal, or an empty answer without a connection."""
    card = settings["interface"]
    link = _run("iw", "dev", card, "link").stdout
    if not link.startswith("Connected"):
        return {}
    shown = json.loads(
        _run("ip", "-j", "-4", "address", "show", "dev", card).stdout or "[]"
    )
    addresses = [a["local"] for one in shown for a in one.get("addr_info", [])]
    if not addresses:
        return {}
    signal = re.search(r"signal: (-\d+)", link)
    return {"address": addresses[0], "signal": int(signal[1]) if signal else None}


def _publish(what: str, **more: Any) -> None:
    files.write_json(NOW, {"state": what, "time": time.time()} | more)


def run() -> None:
    tries = refusals = 0
    lost = None
    if settings := load():
        _protect(settings["interface"])  # before it can connect
    while settings := load():
        if now := state(settings):
            if camera_net.is_inside(now["address"]) and camera_net.load():
                _run("nmcli", "connection", "down", CONNECTION)
                problem = SAME_ADDRESSES
            else:
                if not settings["worked"]:
                    files.write_json(SETTINGS, settings | {"worked": True})
                    logger.info("Joined the router")
                _publish("connected", **now)
                lost = None
                time.sleep(CHECK_SECONDS)
                continue
        else:
            try:
                join(settings)
                continue
            except RouterError as error:
                problem = str(error)
            except (OSError, subprocess.SubprocessError) as error:
                logger.warning("Could not join the router: %s", error)
                problem = FAILED
        tries += 1
        refusals += problem == REFUSED
        final = problem in (SAME_ADDRESSES, HIGH_CHANNEL)
        if not settings["worked"]:
            if final or refusals >= REFUSALS or tries >= FIRST_TRIES:
                logger.info("Gave up: %s", problem)
                _undo()
                _publish("off", problem=problem)
                return
            time.sleep(FIRST_RETRY_SECONDS)
            continue
        if lost != problem:
            logger.warning("Not connected to the router: %s", problem)
            lost = problem
        _publish("connecting", problem=problem)
        time.sleep(RETRY_SECONDS)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    run()
