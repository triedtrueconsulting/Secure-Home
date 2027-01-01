"""Set up a new Tapo camera from this computer, without the Tapo app.

A new camera makes an open Wi-Fi of its own, such as Tapo_Cam_12AB. The USB adapter that
otherwise listens for devices joins it for a moment, so the camera Wi-Fi and the
connection to the router stay as they are. The page lists every network in range, because
a C410 may use another name. Only an open one that somebody chose is joined, and it gets
the owner's Wi-Fi only after it answered like a new camera. Afterwards the adapter
listens again. In the Windows app, the PC's own Wi-Fi does the same: see
windows_wifi.py.

What the camera answers comes from tapo_bridge.first_setup. Nobody has tried any of this
on a real C410, so what was seen is kept for whoever has to find out why it failed.
"""

import contextlib
import ipaddress
import json
import logging
import re
import subprocess
import threading
import time
from collections.abc import Iterable, Iterator
from typing import Any

from . import (
    camera_net,
    cameras,
    files,
    router_wifi,
    wifi_watch,
    windows,
    windows_wifi,
)

logger = logging.getLogger(__name__)

CONNECTION = "secure-home-first-setup"
LISTENER = "secure-home-wifi"
REPORT = files.STATE / "first-setup.json"
# There while the adapter is borrowed. A restart in between must not leave it there.
BORROWED = files.RUN / "first-setup"
# Cameras are called Tapo_Cam_ and the end of their hardware address. Others in the
# Tapo family differ a little.
NAME = re.compile(r"Tapo[A-Za-z0-9 _-]{1,28}", re.IGNORECASE)
SEARCHES = 3
CONNECT_SECONDS = 45
TOOL_SECONDS = 150
APPEAR_SECONDS = 120
# A stranger's camera, or a fake one, is farther away than one beside the laptop.
MIN_SIGNAL = -65

NO_ADAPTER = (
    "Plug in the USB Wi-Fi adapter first. The built-in Wi-Fi is needed for the cameras"
)

NO_ROUTER = (
    "The router's 2.4 GHz Wi-Fi was not found, so the camera got nothing. The name must "
    "match exactly, and the router needs 2.4 GHz turned on"
)


class FirstSetupError(ValueError):
    """It can't go on, with a reason to show."""


def _run(*command: str, seconds: float = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, capture_output=True, text=True, timeout=seconds)


# The adapter


def adapter() -> str:
    if files.on_windows():
        return "PC"  # whether it has one shows when the app searches with it
    try:
        found = wifi_watch.find_adapter(files.load_settings()["wifi"]["adapter"])
    except OSError:
        found = None
    # The camera Wi-Fi and the router must never be interrupted for this.
    taken = {(camera_net.load() or {}).get("interface"), router_wifi.interface()}
    if found is None or found in taken:
        raise FirstSetupError(NO_ADAPTER)
    return found


def fence(card: str) -> str:
    """Nothing beyond the camera is reachable from its open network, and no service."""
    return f"""
table inet secure_home_first_setup
delete table inet secure_home_first_setup
table inet secure_home_first_setup {{
  chain input {{
    type filter hook input priority filter - 1;
    iifname "{card}" ct state established,related accept
    iifname "{card}" udp sport 67 udp dport 68 accept
    iifname "{card}" drop
  }}
  chain forward {{
    type filter hook forward priority filter - 1;
    iifname "{card}" drop
    oifname "{card}" drop
  }}
}}
"""


@contextlib.contextmanager
def borrowed() -> Iterator[str]:
    """The listening adapter, as one that can join a network."""
    card = adapter()
    if files.on_windows():
        yield card
        return
    files.write_text(BORROWED, card)
    try:
        _run("systemctl", "stop", LISTENER)
        subprocess.run(["nft", "-f", "-"], input=fence(card), text=True, check=True)
        _run("nmcli", "device", "set", card, "managed", "no")
        _run("ip", "link", "set", card, "down")
        changed = _run("iw", "dev", card, "set", "type", "managed")
        _run("ip", "link", "set", card, "up")
        if changed.returncode:
            logger.warning("The adapter: %s", changed.stderr.strip())
            raise FirstSetupError("The USB Wi-Fi adapter can't be used for this")
        yield card
    except (OSError, subprocess.SubprocessError) as error:
        logger.warning("The adapter: %s", error)
        raise FirstSetupError("The USB Wi-Fi adapter did not work") from None
    finally:
        give_back()


def give_back() -> None:
    """Let the adapter listen again. Also after a restart in the middle."""
    if files.on_windows():
        windows_wifi.give_back()
        return
    if not BORROWED.exists():
        return
    card = BORROWED.read_text().strip()
    _run("nmcli", "connection", "delete", CONNECTION)
    _run("nmcli", "device", "set", card, "managed", "no")
    _run("nft", "delete", "table", "inet", "secure_home_first_setup")
    _run("systemctl", "start", LISTENER)
    BORROWED.unlink(missing_ok=True)


def _name(shown: str) -> str:
    """A network's name. iw writes anything but plain letters and signs as \\xc3."""
    plain = re.sub(
        rb"\\x([0-9a-f]{2})",
        lambda code: bytes.fromhex(code[1].decode()),
        shown.encode(),
    )
    return plain.decode(errors="replace").strip("\0")


def _nearest(networks: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each network once, cameras first. Hidden ones have no name to tell them apart."""
    kept: dict[Any, dict[str, Any]] = {}
    for one in sorted(networks, key=lambda one: -one["signal"]):
        kept.setdefault((one["name"] or one["bssid"], one["open"]), one)
    return sorted(kept.values(), key=lambda one: (not one["likely"], -one["signal"]))


def _rated(one: dict[str, Any]) -> dict[str, Any]:
    return one | {
        "near": one["signal"] >= MIN_SIGNAL,
        "likely": one["open"] and bool(NAME.fullmatch(one["name"])),
    }


def read_scan(listing: str) -> list[dict[str, Any]]:
    """All networks in range. "likely" is an open one with the name of a new camera."""
    found = []
    for part in re.split(r"^BSS ", listing, flags=re.MULTILINE)[1:]:
        name = re.search(r"^\tSSID: (.*)$", part, re.MULTILINE)
        signal = re.search(r"^\tsignal: (-?[\d.]+)", part, re.MULTILINE)
        locked = re.search(r"^\tcapability: .*\bPrivacy\b", part, re.MULTILINE)
        if not signal:
            continue
        one = {
            "name": _name(name[1]) if name else "",
            "signal": round(float(signal[1])),
            "bssid": part[:17],
            "open": not (locked or "\tRSN:" in part or "\tWPA:" in part),
        }
        found.append(_rated(one))
    return _nearest(found)


def search(card: str) -> list[dict[str, Any]]:
    if files.on_windows():
        return _nearest(map(_rated, windows_wifi.scan()))
    frequencies = [str(2407 + 5 * channel) for channel in range(1, 14)]
    found: dict[str, dict[str, Any]] = {}
    worked = False
    for _ in range(SEARCHES):
        scan = _run("iw", "dev", card, "scan", "freq", *frequencies)
        if scan.returncode:
            logger.warning("The search: %s", scan.stderr.strip())
        else:
            worked = True
        found |= {one["bssid"]: one for one in read_scan(scan.stdout)}
        time.sleep(1)
    if not worked:  # not the same as finding nothing
        raise FirstSetupError(
            "The USB Wi-Fi adapter could not search. Unplug it, plug it in and try again"
        )
    return _nearest(found.values())


@contextlib.contextmanager
def joined(card: str, name: str, bssid: str) -> Iterator[str]:
    """On the camera's own network. Gives the camera's address."""
    if files.on_windows():
        with windows_wifi.joined(name, bssid) as host:
            yield host
        return
    _run("nmcli", "device", "set", card, "managed", "yes")
    _run("nmcli", "connection", "delete", CONNECTION)
    added = _run(
        *("nmcli", "connection", "add", "save", "no", "type", "wifi"),
        *("ifname", card, "con-name", CONNECTION, "autoconnect", "no"),
        *("ssid", name, "wifi.bssid", bssid, "ipv4.never-default", "yes"),
        *("ipv4.ignore-auto-dns", "yes", "ipv4.ignore-auto-routes", "yes"),
        *("ipv6.method", "disabled"),
    )
    if added.returncode:
        logger.warning("The camera's network: %s", added.stderr.strip())
        raise FirstSetupError("The camera's Wi-Fi could not be joined")
    for _ in range(3):  # NetworkManager needs a moment to find it
        up = _run(
            *("nmcli", "-w", str(CONNECT_SECONDS), "connection", "up", CONNECTION),
            seconds=CONNECT_SECONDS + 15,
        )
        if not up.returncode:
            break
        logger.info("The camera's network: %s", up.stderr.strip())
        time.sleep(3)
    else:
        raise FirstSetupError(
            "The camera's Wi-Fi could not be joined. Hold the camera's power button "
            "to turn it off and on, and try again. If that doesn't help, unplug the "
            "USB adapter and plug it in again"
        )
    try:
        yield _camera_address(card)
    finally:
        _run("nmcli", "connection", "delete", CONNECTION)


def _camera_address(card: str) -> str:
    shown = json.loads(
        _run("ip", "-j", "-4", "address", "show", "dev", card).stdout or "[]"
    )
    for one in shown:
        for address in one.get("addr_info", []):
            own = ipaddress.IPv4Interface(f"{address['local']}/{address['prefixlen']}")
            used = [camera_net.NETWORK]
            used += map(ipaddress.IPv4Network, router_wifi.home_networks())
            if any(own.network.overlaps(network) for network in used):
                raise FirstSetupError(
                    "The camera's own Wi-Fi uses the same addresses as your network"
                )
            # The camera is the router of its little network, 192.168.191.1 so far.
            return str(next(own.network.hosts()))
    raise FirstSetupError("The camera gave no address")


def tool(**order: Any) -> dict[str, Any]:
    """Ask the bridge's program, which knows the cameras' language."""
    try:
        result = subprocess.run(
            [windows.BRIDGE_PYTHON, "-m", "tapo_bridge.first_setup"],
            input=json.dumps(order),
            capture_output=True,
            text=True,
            timeout=TOOL_SECONDS,
            check=True,
            user="secure-home",
        )
        answer = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        logger.warning("The setup program: %s", type(error).__name__)
        raise FirstSetupError("The camera's answers could not be read") from None
    for line in result.stderr.splitlines():
        logger.info("%s", line)
    if "error" in answer:
        raise FirstSetupError(answer["error"])
    return answer


# What is asked for


def targets() -> list[dict[str, Any]]:
    """The networks that a camera can move to, without their passwords."""
    if files.on_windows():
        return [{"kind": "other", "name": None, "own": windows_wifi.own_network()}]
    found: list[dict[str, Any]] = []
    router = router_wifi.load()
    if router and router.get("worked"):
        found.append({"kind": "router", "name": router["name"]})
    elif router_wifi.home_networks():  # by cable, so its Wi-Fi is not known here
        found.append({"kind": "other", "name": None})
    network = camera_net.load()
    if network and network["kind"] == "wifi":
        found.append({"kind": "cameras", "name": network["name"]})
    return found


def target_details(kind: str, body: dict[str, Any]) -> dict[str, str]:
    if kind == "other":
        name, password = str(body.get("ssid", "")), str(body.get("wifi_password", ""))
        if not 1 <= len(name.encode()) <= 32:
            raise FirstSetupError("Enter the name of the router's Wi-Fi")
        if not re.fullmatch(r"[ -~]{8,63}", password):
            raise FirstSetupError(
                "The router's Wi-Fi password has 8 to 63 letters, numbers or signs"
            )
        return {"ssid": name, "password": password}
    settings = {"cameras": camera_net.load, "router": router_wifi.load}[kind]()
    return {"ssid": settings["name"], "password": settings["password"]}


class FirstSetup:
    """One camera at a time. The page asks how far it is."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: dict[str, Any] = {"step": "idle"}
        # A camera that got the Wi-Fi's password, but not its own yet
        self._unfinished: tuple[Any, ...] | None = None
        self._seen: set[str] = set()  # in the search before

    def view(self) -> dict[str, Any]:
        state = dict(self._state)
        missing = None
        if state["step"] == "idle":
            try:
                adapter()
            except FirstSetupError as error:
                missing = str(error)
        return state | {
            "missing": missing,
            "unfinished": self._unfinished[0]["name"] if self._unfinished else None,
            "targets": targets(),
            "password_saved": cameras.saved_password() is not None,
        }

    def look(self, body: dict[str, Any]) -> None:
        """Without a network, search. With one, ask that camera what it offers."""
        bssid = body.get("bssid")
        if bssid is None:
            self._start("searching", self._search)
            return
        network = self._known(bssid)
        # Other people's open networks are none of our business.
        if not network["likely"] and body.get("mine") is not True:
            raise FirstSetupError("Choose the network of your own camera")
        self._start("asking", self._ask, network)

    def _known(self, bssid: Any) -> dict[str, Any]:
        for one in self._state.get("found", []):
            if one["bssid"] == bssid:
                if not (one["open"] and one["name"]):
                    raise FirstSetupError(
                        "That network needs a password. A new camera's has none"
                    )
                if not one["near"]:
                    raise FirstSetupError(
                        f"That camera is too far away. Put yours beside this "
                        f"{files.computer()} and search again"
                    )
                return one
        raise FirstSetupError("Search for the camera again")

    def set_up(self, body: dict[str, Any]) -> None:
        camera = self._known(body.get("camera"))
        # Whoever makes that network gets the Wi-Fi's password.
        if not self._state.get("can") or self._state.get("asked") != camera["bssid"]:
            raise FirstSetupError("Ask this camera first")
        name, kind = str(body.get("name", "")).strip(), body.get("target")
        if kind not in [one["kind"] for one in targets()]:
            raise FirstSetupError("Choose a Wi-Fi for the camera")
        cameras.check_name(name)
        # All cameras share one password, so another one would lock the others out.
        password = cameras.saved_password() or str(body.get("password", ""))
        if not re.fullmatch(r"[!-~]{8,32}", password):
            raise FirstSetupError(
                "The camera password needs 8 to 32 letters, numbers or signs, "
                "without spaces"
            )
        target = target_details(str(kind), body)
        self._start("asking", self._set_up, camera, name, kind, password, target)

    def finish(self, _body: dict[str, Any]) -> None:
        """Go on with a camera that was found too late, or did not answer."""
        if self._unfinished is None:
            raise FirstSetupError("There is no camera to go on with")
        cameras.check_name(self._unfinished[1])
        self._start("waiting", self._finish)

    def _start(self, step: str, work: Any, *arguments: Any) -> None:
        if not self._lock.acquire(blocking=False):
            raise FirstSetupError("Wait until the last step has finished")
        try:
            if step != "waiting":
                adapter()
            kept = {
                key: self._state[key] for key in ("found", "new") if key in self._state
            }
            self._state = kept | {"step": step}
            threading.Thread(
                target=self._work, args=(work, *arguments), daemon=True
            ).start()
        except BaseException:
            self._lock.release()
            raise

    def _work(self, work: Any, *arguments: Any) -> None:
        try:
            work(*arguments)
        except ValueError as error:
            self._failed(str(error))
        except Exception:
            logger.exception("The first setup of a camera")
            self._failed("That did not work")
        finally:
            self._lock.release()

    def _failed(self, problem: str) -> None:
        self._note({"problem": problem, "during": self._state["step"]})
        # The router's settings may be the reason, so the page says what to change.
        refused = (
            self._state["step"] in ("sending", "waiting")
            and self._state.get("target") != "cameras"
        )
        self._state = self._state | {
            "step": "idle",
            "problem": problem,
            "router_refused": refused,
        }

    def _note(self, more: dict[str, Any]) -> None:
        """Keep what was seen. No passwords, and no names of other people's Wi-Fi."""
        noted = files.read_json(REPORT, [])[-19:]
        files.write_json(REPORT, [*noted, {"time": round(time.time())} | more])

    def _search(self) -> None:
        with borrowed() as card:
            found = search(card)
        cameras_found = [one for one in found if one["likely"]]
        self._note({"found": cameras_found, "others": len(found) - len(cameras_found)})
        # Turning the camera on between two searches shows which network is its own.
        names = {one["bssid"]: one["name"] or one["bssid"] for one in found}
        new = [bssid for bssid, name in names.items() if name not in self._seen]
        self._state = {
            "step": "idle",
            "found": found,
            "new": new if self._seen else [],
            "searched": True,
        }
        self._seen = set(names.values())

    def _ask(self, camera: dict[str, Any]) -> None:
        names = [one["name"] for one in targets() if one["name"]]
        with borrowed() as card:
            with joined(card, camera["name"], camera["bssid"]) as host:
                report = tool(action="look", host=host, wanted=names)
        can = bool(report["new"] and report["networks"] is not None)
        known = camera["name"] if can or camera["likely"] else "another name"
        self._note({"camera": known, "report": report})
        self._state = self._state | {
            "step": "idle",
            "camera": camera["name"],
            "asked": camera["bssid"],
            "report": report,
            "can": can,
        }

    def _set_up(
        self,
        camera: dict[str, Any],
        name: str,
        kind: str,
        password: str,
        target: dict[str, str],
    ) -> None:
        before = self._addresses()
        self._state = self._state | {"target": kind}
        with borrowed() as card:
            if kind != "cameras":
                # The camera can't see a hidden name, so it is told the transmitter.
                bssid = (
                    windows_wifi.find_transmitter(target["ssid"])
                    if files.on_windows()
                    else router_wifi.find_transmitter(card, target["ssid"])
                )
                if bssid is None:
                    raise FirstSetupError(NO_ROUTER)
                target = target | {"bssid": bssid}
            with joined(card, camera["name"], camera["bssid"]) as host:
                self._state = self._state | {"step": "sending"}
                tool(action="join", host=host, target=target)
        self._unfinished = (camera, name, kind, password, before)
        self._finish()

    def _finish(self) -> None:
        """Give the camera its password. Until then it has one that anybody can look up."""
        camera, name, kind, password, before = self._unfinished
        self._state = self._state | {"step": "waiting", "target": kind}
        address = self._appeared(camera, kind, before)
        self._state = self._state | {"step": "claiming"}
        done = tool(action="claim", host=address, new=password)
        try:
            cameras.add_camera(name, address, password, files.load_settings()["mode"])
        except subprocess.SubprocessError:
            self._unfinished = (
                None  # it is in the list, so there is nothing to go on with
            )
            raise FirstSetupError(
                "The camera was added, but recording did not start. Restart this "
                f"{files.computer()}"
            ) from None
        self._unfinished = None
        self._note({"camera": camera["name"], "done": done})
        self._state = {
            "step": "idle",
            "done": done | {"name": name, "address": address},
        }

    def _addresses(self) -> set[str]:
        known = set(cameras.list_cameras().values())
        return known | {one["address"] for one in camera_net.connected()}

    def _appeared(self, camera: dict[str, Any], kind: str, before: set[str]) -> str:
        """The address of the camera that has just joined."""
        # Its name ends like its hardware address, unless a model does that differently.
        ends = (
            camera["name"][-4:].lower(),
            camera["bssid"].replace(":", "")[-4:].lower(),
        )
        until = time.monotonic() + APPEAR_SECONDS
        while time.monotonic() < until:
            if kind == "cameras":
                for one in camera_net.connected():
                    if one["hardware"].replace(":", "").lower().endswith(ends):
                        return one["address"]
                new = [
                    one["address"]
                    for one in camera_net.connected()
                    if one["address"] not in before
                ]
                # The name may not come from this hardware address.
                if len(new) == 1 and until - time.monotonic() < APPEAR_SECONDS / 2:
                    return new[0]
            else:
                with contextlib.suppress(ValueError):  # the search did not work
                    for one in windows.find_cameras(
                        None if files.on_windows() else router_wifi.home_networks()
                    ):
                        number = re.sub(r"[^0-9a-f]", "", (one["id"] or "").lower())
                        if number.endswith(ends):
                            return one["address"]
            time.sleep(3)
        raise FirstSetupError(
            "The camera took the Wi-Fi's name and password, but did not turn up there. "
            f"Leave it on beside this {files.computer()}, and press Go on"
        )


first_setup = FirstSetup()
