"""The control center shown on the netbook: python3 -m secure_home.control

Answers only to the browser on this computer. The phone app goes through phones.py,
which passes on a few requests from connected phones and nothing else.
"""

import contextlib
import errno
import json
import logging
import math
import re
import shutil
import socket
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.request
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import (
    alerts,
    camera_net,
    cameras,
    cases,
    copies,
    files,
    health,
    incidents_export,
    incidents_store,
    incidents_view,
    mains,
    moved,
    overview,
    phones,
    plates_view,
    reader,
    router_wifi,
    sounds,
    update,
    watch,
    windows,
    windows_wifi,
)
from . import (
    nearby as nearby_map,
)
from .away import away
from .first_setup import first_setup, give_back
from .handover import handover
from .live import LiveError, LiveProxy
from .lock import Locked, lock
from .motion_live import WAIT_SECONDS, MotionLive
from .standby import standby
from .wifi_protect import EventLog

try:
    # Added by the Bluetooth sensor
    from . import bluetooth_view, silent
except ImportError:
    bluetooth_view = silent = None

logger = logging.getLogger(__name__)

ADDRESS = ("127.0.0.1", 8080)
WEB = Path(__file__).parent / "web"
PAGES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css"),
    "/tv": ("tv.html", "text/html; charset=utf-8"),
    "/tv.css": ("tv.css", "text/css"),
    "/tv.js": ("tv.js", "text/javascript"),
    "/app.js": ("app.js", "text/javascript"),
    "/watch.js": ("watch.js", "text/javascript"),
    "/protection.js": ("protection.js", "text/javascript"),
    "/charts.js": ("charts.js", "text/javascript"),
    "/views.js": ("views.js", "text/javascript"),
    "/welcome.js": ("welcome.js", "text/javascript"),
    "/health.js": ("health.js", "text/javascript"),
    "/sounds.js": ("sounds.js", "text/javascript"),
    "/map.js": ("map.js", "text/javascript"),
    "/logo.svg": ("logo.svg", "image/svg+xml"),
    "/bluetooth.js": ("bluetooth.js", "text/javascript"),
    "/cases.js": ("cases.js", "text/javascript"),
    "/plates.js": ("plates.js", "text/javascript"),
    "/incidents.js": ("incidents.js", "text/javascript"),
}
CLIP_PATH = re.compile(
    r"/clips/([a-z][a-z0-9_]*)/(\d+-\d+(?:[+-]\d+)?)\.(mp4|jpg|large\.jpg)"
)
LIVE_PATH = re.compile(r"/live/([a-z][a-z0-9_]*)\.mp4(?:\?(motion=)?\d+)?")
SPEAKER_PATH = re.compile(r"/api/speaker\?after=(\d{1,15})")
WIFI_PATH = re.compile(r"/api/wifi\?after=(\d{1,15})")
MOTION_PATH = re.compile(r"/api/motion-live\?after=(\d{1,15})")
POLICE_PATH = re.compile(r"/police/(incident|case)-(\d{1,9})(-names)?\.zip")
FONT_PATH = re.compile(r"/fonts/([a-z0-9-]+\.woff2)")
MAX_CLIPS = 200
# The page on the TV asks for news every few seconds while it is open.
TV_SECONDS = 20
CHUNK = 256 * 1024
live = LiveProxy()
motion = MotionLive()
mains_watch = mains.PowerWatch()
updater = update.Updater()
_tv_asked = -math.inf


class RequestError(ValueError):
    """A request the control center cannot carry out, with a reason to show."""


def service_state(name: str) -> str:
    result = subprocess.run(
        ["systemctl", "is-active", name], capture_output=True, text=True
    )
    return result.stdout.strip()


def frigate_state(mode: str) -> str:
    if mode == "lite":
        return "not used"
    try:
        with urllib.request.urlopen("http://127.0.0.1:5000/api/version", timeout=2):
            return "running"
    except urllib.error.HTTPError as error:
        # On a control screen, 401 is the other computer asking to sign in.
        if mode == "screen" and error.code < 500:
            return "running"
    except OSError:
        pass
    if mode == "screen":
        return "not reachable"
    if shutil.which("docker") is None:
        return "downloading"
    images = subprocess.run(
        ["docker", "image", "ls", "-q", "ghcr.io/blakeblackshear/frigate"],
        capture_output=True,
        text=True,
    )
    return "starting" if images.stdout.strip() else "downloading"


def local_address() -> str | None:
    if told := windows.host():
        return told["address"]
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))  # sends nothing, only picks a route
            return probe.getsockname()[0]
        except OSError:
            return None


def idle_seconds() -> int:
    try:
        idle = int(files.IDLE.read_text()) // 1000
    except (OSError, ValueError):
        return 0
    try:
        # An alert turned the screen on, so there is something to look at.
        return min(idle, max(int(time.time() - files.WAKE.stat().st_mtime), 0))
    except OSError:
        return idle


def wifi_alert(now: dict[str, Any]) -> dict[str, Any] | None:
    """The visit to warn about: the open one, or a night visit nobody dismissed."""
    seen = files.read_json(files.WIFI_SEEN, 0)
    logged = files.read_json(files.WIFI_LOG, [])
    nights = [visit for visit in logged if visit.get("night")]
    for visit in (now.get("visit"), *nights[-1:]):
        if visit and visit["start"] > seen:
            return visit
    return None


def protection_alert() -> dict[str, Any] | None:
    """The most serious open or unread attack, blocked signal, copy or lost camera."""
    seen = files.read_json(files.PROTECTION_SEEN, 0)
    unread = [
        event
        for event in files.read_json(files.WIFI_EVENTS, [])
        if event["outcome"] == "alert" and event["start"] > seen
    ]
    order = ("camera", "fake_network", "blocked", "attack")
    return max(unread, key=lambda e: (order.index(e["kind"]), e["start"]), default=None)


def dismiss_protection(_body: dict[str, Any]) -> None:
    files.write_json(files.PROTECTION_SEEN, time.time())


def protection() -> dict[str, Any]:
    wifi = files.load_settings()["wifi"]
    made_here = camera_net.load() or {}
    now = files.read_json(files.PROTECTION_NOW, {})
    return {
        "enabled": wifi["enabled"],
        "state": now.get("state", "starting"),
        "channel": now.get("channel"),
        "cameras": now.get("cameras", []),
        "unconfirmed": now.get("unconfirmed", []),
        "made_here": made_here.get("name") if made_here.get("kind") == "wifi" else None,
        "network": wifi["network"],
        "access_points": wifi["access_points"],
        "keep_days": wifi["keep_days"],
        "events": files.read_json(files.WIFI_EVENTS, [])[::-1],
    }


def save_network(body: dict[str, Any]) -> None:
    """The name of a camera network that a separate router or access point makes."""
    name = str(body.get("network", "")).strip()
    if len(name.encode()) > 32:
        raise RequestError("A network name has at most 32 characters")
    settings = files.load_settings()
    if name != settings["wifi"]["network"]:
        settings["wifi"] |= {"network": name, "access_points": []}
        files.save_settings(settings)
        restart_wifi_watch()


def trust(body: dict[str, Any]) -> None:
    """Mark a transmitter with the camera network's name as your own."""
    address = body.get("address")
    now = files.read_json(files.PROTECTION_NOW, {})
    if address not in {one["address"] for one in now.get("unconfirmed", [])}:
        raise RequestError("That transmitter is no longer heard")
    settings = files.load_settings()
    trusted = {*settings["wifi"]["access_points"], address}
    settings["wifi"]["access_points"] = sorted(trusted)
    files.save_settings(settings)
    restart_wifi_watch()


def distrust(body: dict[str, Any]) -> None:
    settings = files.load_settings()
    kept = [a for a in settings["wifi"]["access_points"] if a != body.get("address")]
    settings["wifi"]["access_points"] = kept
    files.save_settings(settings)
    restart_wifi_watch()


def restart_wifi_watch() -> None:
    subprocess.run(
        ["systemctl", "--no-block", "restart", "secure-home-wifi"], check=True
    )


def dismiss_alert(_body: dict[str, Any]) -> None:
    files.write_json(files.WIFI_SEEN, time.time())


def storage() -> dict[str, float]:
    if files.on_windows():
        return windows.storage()
    disk = shutil.disk_usage(files.DATA)
    return {
        "free_gb": round(disk.free / 1e9, 1),
        "used_percent": round(100 * disk.used / disk.total),
        "missing": False,
    }


def last_wake() -> float:
    """When an alert last asked for the screen and the sound."""
    try:
        return files.WAKE.stat().st_mtime if files.WAKE.stat().st_size else 0
    except OSError:
        return 0


def newest_alert() -> dict[str, Any] | None:
    """The last message with a sound that went to the phones, for the Windows app."""
    if not files.on_windows():
        return None
    sent = files.read_json(phones.FOLDER / "alerts.json", [])
    return next((alert for alert in reversed(sent) if not alert.get("quiet")), None)


def incident_alert() -> dict[str, Any] | None:
    try:
        return incidents_view.alert()
    except sqlite3.Error as error:  # the other alerts must still be shown
        logger.warning("Could not read the incidents: %s", error)
        return None


def status() -> dict[str, Any]:
    files.DASHBOARD.touch()
    # Only one live view can be open, and by itself it opens on the TV.
    return news() | {"tv": time.monotonic() - _tv_asked < TV_SECONDS}


def tv() -> dict[str, Any]:
    """The same for the page on a TV. It can't press buttons, so it needs no more."""
    global _tv_asked
    _tv_asked = time.monotonic()
    may_alert = files.may_alert(files.load_settings(), time.time())
    return news() | {"may_alert": may_alert}


def news() -> dict[str, Any]:
    settings = files.load_settings()
    disk = storage()
    wifi = files.read_json(files.WIFI_NOW, {"state": "starting"})
    bluetooth = bluetooth_view.view() if bluetooth_view else {}
    frigate = frigate_state(settings["mode"])
    alerts = {
        "camera": watch.camera_alert(settings) if frigate == "running" else None,
        "wifi": wifi_alert(wifi),
        "bluetooth": bluetooth.get("alert"),
        "incident": incident_alert(),
        "protection": protection_alert(),
        "power": mains_watch.alert(),
    }
    return {
        "mode": settings["mode"],
        "server": settings["server"],
        "frigate": frigate,
        "reads_clips": files.reads_clips(),
        "address": local_address(),
        "disk_free_gb": disk["free_gb"],
        "disk_used_percent": disk["used_percent"],
        "disk_missing": disk["missing"],
        # Inside the Windows app the sensors for power, Wi-Fi and Bluetooth can't work.
        "windows": files.on_windows(),
        "nas": files.on_nas(),
        # The other computer runs the cameras now. See standby.py.
        "paused": files.PAUSED.exists(),
        "download_percent": windows.progress() if frigate == "downloading" else None,
        "wake": last_wake(),
        "newest_alert": newest_alert(),
        "battery": None if files.is_guest() else mains.battery(),
        "idle_seconds": idle_seconds(),
        "time": time.time(),
        "alerts": {kind: visit for kind, visit in alerts.items() if visit},
        "bluetooth": bluetooth_view is not None,
        "silent": bool(silent and silent.get()),
        "motion_live": motion.offer(),
        "motion_live_enabled": settings["motion_live"],
        "alert_hours": settings["alert_hours"],
        "night": settings["night"],
        "locked": lock.closed(),
    }


health_watch = health.HealthWatch(overview.bridge_status, cameras.list_cameras, storage)


def watch_charts() -> dict[str, Any]:
    return overview.overview() | {"health": health_watch.problems()}


def nearby() -> dict[str, Any]:
    wifi = files.read_json(files.WIFI_NOW, {"state": "starting"})
    enrolled = files.read_json(files.DEVICES, {})
    settings = files.load_settings()
    return {
        "state": wifi["state"],
        "settings": settings["wifi"] | {"night": settings["night"]},
        "visits": files.read_json(files.WIFI_LOG, [])[::-1],
        # Addresses stay on this side. The page works with short numbers instead.
        "devices": [
            {key: value for key, value in device.items() if key != "address"}
            for device in wifi.get("devices", [])
        ],
        "enrolled": sorted(set(enrolled.values()), key=str.lower),
    }


def enroll(body: dict[str, Any]) -> None:
    name = str(body.get("name", "")).strip()
    if not 1 <= len(name) <= 40:
        raise RequestError("Enter the person's name")
    if body.get("agreed") is not True:
        raise RequestError("Only enroll a phone when its owner knows and agrees")
    for device in files.read_json(files.WIFI_NOW, {}).get("devices", []):
        if device["id"] == body.get("id"):
            break
    else:
        raise RequestError("That device is no longer nearby")
    if not device["own_wifi"]:
        raise RequestError("The phone has to be connected to your Wi-Fi first")
    enrolled = files.read_json(files.DEVICES, {})
    enrolled[device["address"]] = name
    files.write_json(files.DEVICES, enrolled)


def forget(body: dict[str, Any]) -> None:
    enrolled = files.read_json(files.DEVICES, {})
    kept = {a: name for a, name in enrolled.items() if name != body.get("name")}
    files.write_json(files.DEVICES, kept)
    EventLog(files.WIFI_EVENTS, 0).forget_person(str(body.get("name")))


def is_clock(text: Any) -> bool:
    return bool(re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(text)))


def save_wifi(body: dict[str, Any]) -> None:
    settings = files.load_settings()
    signal, days = body.get("min_signal"), body.get("keep_days")
    camera = str(body.get("camera", "")).strip()
    place = str(body.get("place", "")).strip()
    night = {"from": body.get("night_from"), "to": body.get("night_to")}
    if not 1 <= len(place) <= 40:
        raise RequestError("Enter where the adapter is")
    if not all(is_clock(clock) for clock in night.values()):
        raise RequestError("Night hours should look like 20:00")
    if type(signal) is not int or not -95 <= signal <= -30:
        raise RequestError("Range must be from -95 to -30")
    if type(days) is not int or not 1 <= days <= 90:
        raise RequestError("Keep the log for 1 to 90 days")
    if camera and not re.fullmatch(r"[A-Za-z0-9_-]+", camera):
        raise RequestError("Use the camera's name exactly as Frigate shows it")
    settings["wifi"] |= {
        "enabled": body.get("enabled") is True,
        "min_signal": signal,
        "keep_days": days,
        "camera": camera,
        "place": place,
    }
    settings["night"] = night
    files.save_settings(settings)
    restart_wifi_watch()


def set_motion_live(body: dict[str, Any]) -> None:
    if type(body.get("enabled")) is not bool:
        raise RequestError("Choose on or off")
    files.save_settings(files.load_settings() | {"motion_live": body["enabled"]})


def set_alert_hours(body: dict[str, Any]) -> None:
    """When what the cameras see raises an alert."""
    settings = files.load_settings()
    hours = settings["alert_hours"] | {"when": body.get("when")}
    if hours["when"] not in ("night", "always", "hours"):
        raise RequestError("Choose when to alert")
    if hours["when"] == "hours":
        hours |= {"from": body.get("from"), "to": body.get("to")}
        if not (is_clock(hours["from"]) and is_clock(hours["to"])):
            raise RequestError("Hours should look like 20:00")
        if hours["from"] == hours["to"]:
            raise RequestError("Choose two different times, or alerts day and night")
    files.save_settings(settings | {"alert_hours": hours})


def clips() -> list[dict[str, Any]]:
    return watch.clips()[:MAX_CLIPS]


def add_camera(body: dict[str, Any]) -> None:
    cameras.add_camera(
        str(body.get("name", "")).strip(),
        str(body.get("host", "")).strip(),
        str(body.get("password", "")),
        files.load_settings()["mode"],
    )


def quality() -> dict[str, Any]:
    """Picture quality of each Tapo camera, and what its last recording was like."""
    settings = files.load_settings()
    health = overview.camera_health()
    can_lighten = cameras.can_lighten(settings["mode"])
    return {
        "cameras": {
            name: {
                "quality": chosen,
                "recording": health.get(name, {}).get("recording"),
                "battery": health.get(name, {}).get("battery"),
                "failures": health.get(name, {}).get("failures", 0),
                "online": health.get(name, {}).get("online"),
            }
            for name, chosen in cameras.qualities().items()
        },
        "light_video": settings["light_video"] if can_lighten else None,
    }


def set_quality(body: dict[str, Any]) -> None:
    cameras.set_quality(
        str(body.get("name")), str(body.get("quality")), files.load_settings()["mode"]
    )


def set_light_video(body: dict[str, Any]) -> None:
    if type(body.get("enabled")) is not bool:
        raise RequestError("Choose on or off")
    cameras.set_light_video(body["enabled"])


def camera_network() -> dict[str, Any]:
    settings = camera_net.load()
    if settings is None:
        off = camera_net.aside()
        shown = off and {"name": off["name"], "by_owner": off.get("by_owner", False)}
        return {"kind": "none", "connected": [], "off": shown}
    shown = {key: settings[key] for key in ("kind", "name", "password", "internet")}
    if lock.closed():
        shown["password"] = None
    return shown | {
        "state": service_state("secure-home-camera-net"),
        "connected": camera_net.connected(),
        "address": camera_net.ROUTER,
        "used_by": on_camera_network(),
    }


def on_camera_network() -> list[str]:
    hosts = cameras.list_cameras()
    return [name for name, host in hosts.items() if camera_net.is_inside(host)]


def switch_camera_network(body: dict[str, Any]) -> None:
    """Turn the camera Wi-Fi off when every camera uses the router, or on again."""
    enabled = body.get("enabled")
    if type(enabled) is not bool:
        raise RequestError("Choose on or off")
    if enabled == (camera_net.load() is not None):
        return
    if enabled:
        router_wifi.turn_cameras_on()
        return
    if on_camera_network() and body.get("agree") is not True:
        raise RequestError("Agree first that the cameras on it stop recording")
    camera_net.put_aside(by_owner=True)


def set_camera_internet(body: dict[str, Any]) -> None:
    camera_net.set_internet(body.get("allowed") is True)


def connected_phones() -> dict[str, Any]:
    seen = phones.view()
    # With the code, anyone at the screen could connect a phone of their own.
    return seen | {"code": None} if lock.closed() else seen


def test_alert(_body: dict[str, Any]) -> None:
    """The same way a real one goes: the screen, its sound, and the phones."""
    if silent and silent.get():
        raise RequestError("Silent mode is on, so no alert would come")
    files.wake(time.time())
    alerts.send("Test alert", "If you hear this, alerts reach this phone.")


def remove_camera(body: dict[str, Any]) -> None:
    cameras.remove_camera(str(body.get("name")), files.load_settings()["mode"])


def power(body: dict[str, Any]) -> None:
    if files.is_guest():
        raise RequestError(f"Do that on the {files.computer()} itself")
    action = body.get("action")
    if action == "setup":
        (files.ETC / "ready").unlink(missing_ok=True)
        action = "reboot"
    if action not in ("reboot", "poweroff"):
        raise RequestError("Unknown action")
    subprocess.run(["systemctl", "--no-block", action], check=True)


def live_problem() -> dict[str, str | None]:
    """Why the last live view did not start. A video player can't show this itself."""
    return {"problem": live.problem}


def on_windows_only(action: Any) -> Any:
    """Hide a request on every other computer."""

    def run(*body: dict[str, Any]) -> Any:
        if not files.on_windows():
            raise RequestError("This is only for the Windows app")
        try:
            return action(*body)
        except ValueError as error:
            raise RequestError(str(error)) from None

    return run


def on_laptop_only(action: Any) -> Any:
    """Elsewhere, Windows or the TrueNAS looks after the network."""

    def run(*body: dict[str, Any]) -> Any:
        if files.is_guest():
            raise RequestError(f"The {files.computer()} looks after its network itself")
        return action(*body)

    return run


def on_nas_only(action: Any) -> Any:
    def run(*body: dict[str, Any]) -> Any:
        if not files.on_nas():
            raise RequestError("This is only for the TrueNAS")
        return action(*body)

    return run


def where_wifi_is(action: Any) -> Any:
    """The laptop has a Wi-Fi of its own, and the Windows app lends the PC's."""

    def run(*body: dict[str, Any]) -> Any:
        if files.on_nas():
            raise RequestError("The TrueNAS has no Wi-Fi to set up a camera with")
        return action(*body)

    return run


READ = {
    "/api/ai": on_windows_only(windows.ai),
    "/api/live": live_problem,
    "/api/status": status,
    "/api/tv": tv,
    "/api/nearby": nearby,
    "/api/nearby/map": nearby_map.view,
    "/api/protection": protection,
    "/api/clips": clips,
    "/api/watch": watch.summary,
    "/api/overview": watch_charts,
    "/api/health": health_watch.view,
    "/api/vehicles": watch.vehicles,
    "/api/cameras": cameras.list_cameras,
    "/api/cameras/quality": quality,
    "/api/camera-network": camera_network,
    "/api/router-wifi": on_laptop_only(router_wifi.view),
    "/api/first-setup": where_wifi_is(first_setup.view),
    "/api/incidents": incidents_view.view,
    "/api/phones": connected_phones,
    "/api/away": away.view,
    "/api/lock": lock.view,
    "/api/copies": copies.view,
    "/api/reader": reader.view,
    "/api/nas-cameras": on_laptop_only(handover.view),
    "/api/standby": on_windows_only(standby.view),
    "/api/cases": cases.view,
    "/api/plates": plates_view.view,
    "/api/sounds": sounds.view,
    "/api/update": updater.view,
}
BLUETOOTH = "/api/bluetooth"
PLATES = "/api/plates"
INCIDENTS = "/api/incidents"
CASES = "/api/cases"
CHANGE = {
    "/api/nearby/enroll": enroll,
    "/api/nearby/forget": forget,
    "/api/nearby/seen": dismiss_alert,
    "/api/nearby/settings": save_wifi,
    "/api/protection/network": save_network,
    "/api/protection/trust": trust,
    "/api/protection/distrust": distrust,
    "/api/power/seen": mains_watch.dismiss,
    "/api/protection/seen": dismiss_protection,
    "/api/watch/seen": watch.dismiss_camera_alerts,
    "/api/cameras/add": add_camera,
    "/api/cameras/remove": remove_camera,
    "/api/cameras/quality": set_quality,
    "/api/cameras/light-video": set_light_video,
    "/api/camera-network/internet": set_camera_internet,
    "/api/camera-network/switch": on_laptop_only(switch_camera_network),
    "/api/router-wifi/connect": on_laptop_only(router_wifi.connect),
    "/api/router-wifi/disconnect": on_laptop_only(router_wifi.disconnect),
    "/api/first-setup/look": where_wifi_is(first_setup.look),
    "/api/first-setup/start": where_wifi_is(first_setup.set_up),
    "/api/first-setup/finish": where_wifi_is(first_setup.finish),
    "/api/motion-live": set_motion_live,
    "/api/alert-hours": set_alert_hours,
    "/api/alert-test": test_alert,
    "/api/away/start": away.start,
    "/api/away/stop": away.stop,
    "/api/lock/open": lock.open,
    "/api/lock/close": lock.close,
    "/api/lock/set": lock.set,
    "/api/lock/forgot": lock.forgot,
    "/api/phones/code": phones.make_code,
    "/api/phones/remove": phones.remove,
    "/api/copies/connect": copies.connect,
    "/api/copies/disconnect": copies.disconnect,
    "/api/reader/connect": reader.connect,
    "/api/nas-cameras/connect": on_laptop_only(handover.connect),
    "/api/nas-cameras/disconnect": on_laptop_only(handover.disconnect),
    "/api/standby/connect": on_windows_only(standby.connect),
    "/api/standby/disconnect": on_windows_only(standby.disconnect),
    "/api/standby/cameras": on_nas_only(cameras.take_over),
    "/api/reader/disconnect": reader.disconnect,
    "/api/power": power,
    "/api/ai": on_windows_only(windows.set_ai),
    "/api/sounds/play": sounds.play,
    "/api/sounds/stop": sounds.stop,
    "/api/speaker/done": on_windows_only(lambda body: sounds.speaker.done(body)),
    "/api/wifi/done": on_windows_only(windows_wifi.orders.done),
    "/api/update/look": updater.look,
    "/api/update/install": updater.install,
}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30

    def do_GET(self) -> None:
        if not self._from_this_computer():
            return
        page = PAGES.get(self.path)
        if page and (WEB / page[0]).exists():
            self._send(200, (WEB / page[0]).read_bytes(), page[1])
        elif self.path == "/api/find-cameras":
            try:
                self._send_json(200, windows.find_cameras(windows.search_networks()))
            except ValueError as error:
                self._send_json(503, {"error": str(error)})
        elif self.path in READ:
            try:
                answer = READ[self.path]()
            except RequestError as error:
                self._send_json(404, {"error": str(error)})
                return
            self._send_json(200, answer)
        elif self.path == BLUETOOTH and bluetooth_view:
            self._send_json(200, bluetooth_view.view())
        elif self.path.startswith(f"{PLATES}/"):
            if found := plates_view.detail(self.path.removeprefix(f"{PLATES}/")):
                self._send_json(200, found)
            else:
                self._send_json(404, {"error": "Nothing is saved about this plate"})
        elif photo := plates_view.file(self.path):
            if photo.exists():
                self._send(200, photo.read_bytes(), "image/jpeg", keep=True)
            else:
                self._send_json(404, {"error": "No picture"})
        elif self.path.startswith("/frigate/"):
            self._send_from_frigate()
        elif self.path.startswith(f"{INCIDENTS}/"):
            self._send_incident(self.path.removeprefix(f"{INCIDENTS}/"))
        elif path := incidents_view.file(self.path.removesuffix(".jpg")):
            if self.path.endswith(".jpg"):
                self._send_still(path)
                return
            self._send_clip(path)
        elif (match := POLICE_PATH.fullmatch(self.path)) and files.on_nas():
            self._send_police_copy(match[1], int(match[2]), bool(match[3]))
        elif match := CLIP_PATH.fullmatch(self.path):
            clip = files.CLIPS / match[1] / "played" / f"{match[2]}.mp4"
            if match[3] == "mp4":
                self._send_clip(clip)
            else:
                self._send_still(clip, large=match[3] == "large.jpg")
        elif match := LIVE_PATH.fullmatch(self.path):
            self._send_live(match[1], by_itself=bool(match[2]))
        elif (match := SPEAKER_PATH.fullmatch(self.path)) and files.on_windows():
            # Answers when the Windows app should play or stop a sound.
            order = sounds.speaker.next(int(match[1]))
            with contextlib.suppress(ConnectionError):  # the app was closed
                self._send_json(200, order)
        elif (match := WIFI_PATH.fullmatch(self.path)) and files.on_windows():
            # Answers when the Windows app should do something with the PC's Wi-Fi.
            order = windows_wifi.orders.next(int(match[1]))
            with contextlib.suppress(ConnectionError):  # the app was closed
                self._send_json(200, order)
        elif match := MOTION_PATH.fullmatch(self.path):
            # Answers when a camera notices movement, so the page needs no hurry.
            offer = motion.next_offer(int(match[1]), WAIT_SECONDS)
            with contextlib.suppress(ConnectionError):  # the page was closed
                self._send_json(200, {"motion_live": offer})
        elif (match := FONT_PATH.fullmatch(self.path)) and (
            font := WEB / "fonts" / match[1]
        ).exists():
            self._send(200, font.read_bytes(), "font/woff2", keep=True)
        else:
            self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(min(length, 65536))
        if not self._from_this_computer():
            return
        # Another page cannot send this type without asking first, and is refused then.
        if self.headers.get("Content-Type") != "application/json":
            self._send_json(415, {"error": "Expected JSON"})
            return
        action = CHANGE.get(self.path)
        if bluetooth_view and self.path.startswith(f"{BLUETOOTH}/"):
            name = self.path.removeprefix(f"{BLUETOOTH}/")
            action = partial(bluetooth_view.act, name)
        if self.path.startswith(f"{INCIDENTS}/"):
            name = self.path.removeprefix(f"{INCIDENTS}/")
            action = partial(incidents_view.act, name)
        if self.path.startswith(f"{PLATES}/"):
            action = partial(plates_view.act, self.path.removeprefix(f"{PLATES}/"))
        if self.path.startswith(f"{CASES}/"):
            action = partial(cases.act, self.path.removeprefix(f"{CASES}/"))
        if action is None:
            self._send_json(404, {"error": "Not found"})
            return
        try:
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise RequestError("Expected an object")
            lock.check(self.path)
            action(body)
        except Locked:
            self._send_json(423, {"error": "Enter the PIN first"})
        except ValueError as error:  # includes unreadable JSON
            self._send_json(400, {"error": str(error)})
        except Exception as error:  # the page must hear about any failure
            logger.exception("Could not carry out %s", self.path)
            text = "That did not work. Try again in a minute"
            if getattr(error, "errno", None) == errno.ENOSPC:
                text = "This computer's storage is full. Delete something first"
            self._send_json(500, {"error": text})
        else:
            self._send_json(200, {})

    def _from_this_computer(self) -> bool:
        if self.headers.get("Host") == f"{ADDRESS[0]}:{ADDRESS[1]}":
            return True
        self._send_json(403, {"error": "Not allowed"})
        return False

    def _send_json(self, code: int, data: Any) -> None:
        self._send(code, json.dumps(data).encode(), "application/json")

    def _send(self, code: int, body: bytes, kind: str, keep: bool = False) -> None:
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "max-age=86400" if keep else "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_from_frigate(self) -> None:
        found = reader.picture(self.path)
        if not found:
            self._send_json(404, {"error": "No picture"})
            return
        answer, kind = found
        with answer, contextlib.suppress(OSError):  # one of the two sides closed
            self.send_response(200)
            self.send_header("Content-Type", kind)
            if length := answer.headers.get("Content-Length"):
                self.send_header("Content-Length", length)
            else:
                self.send_header("Connection", "close")
            self.end_headers()
            shutil.copyfileobj(answer, self.wfile)

    def _send_still(self, clip: Path, large: bool = False) -> None:
        if image := watch.picture(clip, large):
            self._send(200, image, "image/jpeg", keep=True)
        else:
            self._send_json(404, {"error": "No picture"})

    def _send_incident(self, number: str) -> None:
        known = re.fullmatch(r"\d{1,15}", number)
        found = incidents_view.detail(int(number)) if known else None
        if found:
            self._send_json(200, found)
        else:
            self._send_json(404, {"error": "This incident has been deleted"})

    def _send_clip(self, path: Path) -> None:
        """Send a video, or the part of it the player asks for."""
        try:
            file = path.open("rb")
        except FileNotFoundError:
            self._send_json(404, {"error": "This clip has been deleted"})
            return
        with file:
            size = path.stat().st_size
            start, end = 0, size - 1
            wanted = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
            if wanted:
                start = int(wanted[1])
                end = min(int(wanted[2] or end), end)
                if start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
            self.send_response(206 if wanted else 200)
            kind = {".webp": "image/webp", ".zip": "application/zip"}
            self.send_header("Content-Type", kind.get(path.suffix, "video/mp4"))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            if wanted:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            file.seek(start)
            left = end - start + 1
            try:
                while left and (chunk := file.read(min(CHUNK, left))):
                    self.wfile.write(chunk)
                    left -= len(chunk)
            except ConnectionError:
                pass  # the player skipped ahead or closed

    def _send_police_copy(self, kind: str, number: int, names: bool) -> None:
        try:
            with (
                incidents_store.Store() as store,
                incidents_export.packed(store, kind, number, names) as path,
            ):
                self._send_clip(path)
        except ValueError as error:
            self._send_json(400, {"error": str(error)})

    def _send_live(self, camera: str, by_itself: bool) -> None:
        if camera not in cameras.list_cameras():
            self._send_json(404, {"error": "There is no camera with that name"})
            return
        started = False

        def write(chunk: bytes) -> None:
            nonlocal started
            if not started:
                started = True
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")  # the length is not known
                self.end_headers()
            self.wfile.write(chunk)

        try:
            live.watch(camera, write, by_itself)
        except LiveError as error:
            self._send_json(503, {"error": str(error)})
            return
        if not started:
            self._send_json(502, {"error": "The camera sent no video"})

    def log_message(self, format: str, *args: Any) -> None:
        pass


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    threading.Thread(target=motion.run, daemon=True).start()
    threading.Thread(target=health_watch.run, daemon=True).start()
    threading.Thread(target=moved.run, daemon=True).start()
    if files.on_windows():
        threading.Thread(target=standby.run, daemon=True).start()
    if not files.is_guest():
        threading.Thread(target=mains_watch.run, daemon=True).start()
        threading.Thread(target=give_back, daemon=True).start()
        threading.Thread(target=handover.run, daemon=True).start()
    ThreadingHTTPServer(ADDRESS, Handler).serve_forever()


if __name__ == "__main__":
    main()
