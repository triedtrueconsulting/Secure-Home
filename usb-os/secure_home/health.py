"""How healthy everything is, in words: cameras, video on its way, and this computer.

Every few minutes a line is kept for the charts. What needs a person is also sent to
the phones, once, and not at night unless recording is about to stop.
"""

import json
import logging
import threading
import time
from collections.abc import Callable, Iterable
from typing import Any

from . import alerts, clip_reads, copies, files, silent, watch
from . import health_sensors as sensors
from .away import WARN_DAYS, away

logger = logging.getLogger(__name__)

HISTORY = files.STATE / "health.jsonl"
TOLD = files.RUN / "health.json"
LOOK_SECONDS = 60
AGAIN_SECONDS = 15
KEEP_LINE_SECONDS = 600
HISTORY_SECONDS = 7 * 24 * 3600
TRIM_SECONDS = 24 * 3600

# TP-Link's own numbers for the C410, in Celsius: works from -20 to 45, and its
# battery charges from 0 to 45. Its other battery cameras have the same.
# https://www.tp-link.com/uk/products/details/tapo-c410.html
CAMERA_COLDEST, CAMERA_HOTTEST, CHARGE_COLDEST = -20, 45, 0
# The room, according to the manuals of Asus notebooks. A running processor is always
# warmer than the room, so at this reading the room is certainly too cold.
ROOM_COLDEST, ROOM_HOTTEST = 5, 35
# For a processor that doesn't tell its own limit. Many allow a little more.
PROCESSOR_LIMIT = 90
# Processors slow down at their limit, and switch off a little above it.
PROCESSOR_NEAR = 5
DRIVE_LIMIT = 70

LOW_BATTERY = 25
# The bridge stops using a camera below this (min_battery in tapo_bridge/config.py).
EMPTY_BATTERY = 5
FAILED_CHECKS = 3
FAILED_VIDEOS = 3
# A battery's temperature is only read when the camera is awake anyway.
OLD_MINUTES = 24 * 60
WEAK_SIGNAL, FAIR_SIGNAL = -78, -67
PAUSE_SECONDS = 4
SLOW_START_SECONDS = 8
FULL_DISK = 90
WORN_DRIVE = 90
FULL_MEMORY = 93
# Work for three processors waiting for two, for a quarter of an hour
OVERLOADED = 150
SKIPPED_PICTURES = 50

# How long something has to last before it is worth a message, and how long it has to
# be gone before it can be worth another one.
LASTING_SECONDS = 180
GONE_SECONDS = 6 * 3600
FORECAST_SECONDS = 3 * 24 * 3600
FORECAST_LEAST_SECONDS = 24 * 3600

# good is True, False if somebody has to do something, or None for anything between.
Row = dict[str, Any]


def degrees(celsius: int) -> str:
    return f"{celsius} °C ({round(celsius * 9 / 5 + 32)} °F)".replace("-", "−")


def row(name: str, good: bool | None, text: str, **more: Any) -> Row:
    return {"name": name, "good": good, "text": text} | more


def needs(title: str, text: str, urgent: bool = False) -> dict[str, Any]:
    """The message for the phones about something that needs a person."""
    return {"alert": {"title": title, "text": text, "urgent": urgent}}


NO_BRIDGE = row(
    "Connection",
    False,
    "The program that talks to the camera does not answer",
    **needs(
        "The cameras can't be reached",
        "The program that talks to them does not answer. Restart Secure-Home.",
    ),
)


def paused_row() -> Row:
    other = "Windows PC" if files.on_nas() else "TrueNAS"
    return row("Connection", None, f"The {other} runs this camera now")


def readable(name: str) -> str:
    return name.replace("_", " ")


# Cameras


def camera_rows(name: str, camera: dict[str, Any], days_left: float | None) -> list:
    rows = [
        _connection(name, camera),
        _battery(name, camera, days_left),
        _temperature(name, camera),
        _signal(camera.get("camera") or {}),
        _no_video(name, camera) or _video(camera.get("transfers")),
    ]
    warnings = [row("Settings", False, text) for text in camera.get("warnings") or []]
    return [one for one in rows if one] + warnings


def _fresh(camera: dict[str, Any], key: str) -> Any:
    minutes = camera.get("camera_checked_minutes_ago")
    if minutes is None or minutes > OLD_MINUTES:
        return None
    return (camera.get("camera") or {}).get(key)


def _connection(name: str, camera: dict[str, Any]) -> Row:
    """Whether it is there. The bridge finds that out without waking it, if it can."""
    online, silent = camera.get("online"), camera.get("silent_minutes") or 0
    failures = camera.get("failed_checks_in_a_row", 0)
    if online is False or (online is None and failures >= FAILED_CHECKS):
        since = f"Offline. Last heard from {_ago(silent)}" if silent else "Offline"
        text = f"{since}. Its battery may be empty, or it lost the Wi-Fi"
        title = f"The {readable(name)} camera is offline"
        more = (
            "It records nothing now. Its battery may be empty, or it lost the Wi-Fi. "
            "Secure-Home keeps trying, and goes on by itself when it is back."
        )
        # At night too. Nobody else would notice that it records nothing.
        return row("Connection", False, text, **needs(title, more, urgent=True))
    if failures >= FAILED_CHECKS:
        text = "Online, but signing in fails. Check its password"
        title = f"The {readable(name)} camera refuses the connection"
        more = "It is online, but signing in fails, so it records nothing now."
        return row("Connection", False, text, **needs(title, more))
    if online:
        return row("Connection", True, f"Online, answered {_ago(silent)}")
    minutes = camera.get("camera_checked_minutes_ago")
    if minutes is None:
        return row("Connection", None, "Not reached yet since the last start")
    return row("Connection", True, f"Last checked {_ago(minutes)}")


def _battery(name: str, camera: dict[str, Any], days_left: float | None) -> Row | None:
    percent = camera.get("battery")
    if percent is None:
        return None
    level = {"level": percent, "unit": "full"}
    cold = _too_cold_to_charge(camera)
    if percent <= LOW_BATTERY:
        advice = (
            "It is too cold to charge outside. Bring it indoors, and let it "
            "warm up before you charge it"
            if cold
            else "Charge it, and check that the solar panel is clean and in the sun"
        )
        title = f"The {readable(name)} camera's battery is low: {percent}%"
        text = f"Below {EMPTY_BATTERY}% it stops recording. {advice}."
        return row("Battery", False, f"Low. {advice}", **needs(title, text), **level)
    if days_left is not None:
        days = "day" if days_left < 1.5 else "days"
        text = (
            f"Falling. About {max(round(days_left), 1)} {days} until it stops recording"
        )
        return row("Battery", None, text, **level)
    charging = _fresh(camera, "battery_charging")
    text = {True: "Charging", False: "Not charging at the last check"}.get(
        charging, "Good"
    )
    return row("Battery", True, text, **level)


def _too_cold_to_charge(camera: dict[str, Any]) -> bool:
    now = _fresh(camera, "battery_temperature")
    return now is not None and now < CHARGE_COLDEST


def _temperature(name: str, camera: dict[str, Any]) -> Row | None:
    now = _fresh(camera, "battery_temperature")
    overheated = _fresh(camera, "battery_overheated")
    if now is None and not overheated:
        return None
    measured = _ago(camera["camera_checked_minutes_ago"])
    shown = f"{degrees(now)}, {measured}" if now is not None else measured
    title = f"The {readable(name)} camera is too "
    if overheated or now > CAMERA_HOTTEST:
        text = (
            f"Its battery stops charging above {degrees(CAMERA_HOTTEST)}, and the "
            "camera may switch off. Give it shade"
        )
        hot = needs(f"{title}hot", f"{shown}. {text}.")
        return row("Temperature", False, f"{shown}. {text}", **hot)
    if now < CAMERA_COLDEST:
        text = (
            f"It is made for {degrees(CAMERA_COLDEST)} and warmer, and may switch off "
            "until it warms up"
        )
        cold = needs(f"{title}cold", f"{shown}. {text}.")
        return row("Temperature", False, f"{shown}. {text}", **cold)
    if now < CHARGE_COLDEST:
        text = "Too cold to charge, so the solar panel does nothing until it thaws"
        return row("Temperature", None, f"{shown}. {text}")
    return row("Temperature", True, shown)


def _signal(state: dict[str, Any]) -> Row | None:
    signal = state.get("wifi_signal_dbm")
    if signal is None:
        return None
    shown = f"{signal} dBm".replace("-", "−")
    if signal <= WEAK_SIGNAL:
        return row("Wi-Fi signal", None, f"Weak ({shown}). Video may break off")
    word = "Fair" if signal <= FAIR_SIGNAL else "Strong"
    return row("Wi-Fi signal", True, f"{word} ({shown})")


def _no_video(name: str, camera: dict[str, Any]) -> Row | None:
    """It is there, but what it should show and record does not arrive."""
    if camera.get("online") is False or (
        camera.get("video_failures", 0) < FAILED_VIDEOS
    ):
        return None
    title = f"No video from the {readable(name)} camera"
    more = (
        "It answers, but its video did not start the last few times. Restart the "
        "camera, and check that its Wi-Fi is strong enough."
    )
    reason = camera.get("video_problem") or "unknown reason"
    text = f"Did not start {camera['video_failures']} times in a row: {reason}"
    return row("Video", False, text, **needs(title, more))


def _video(moved: dict[str, Any] | None) -> Row | None:
    if not moved:
        return None
    good, failed, broke = moved["good"], moved["failed"], moved["broke_off"]
    if not good + failed + broke:
        return row("Video", True, "Nothing was sent in the past day")
    megabytes = moved["bytes"] / 1e6
    size = f"{megabytes:.{0 if megabytes >= 10 else 1}f} MB"
    parts = [f"{good} of {good + failed + broke} arrived whole, {size}"]
    if broke:
        parts.append(f"{broke} broke off")
    if failed:
        parts.append(f"{failed} never came")
    if moved["wait_seconds"] is not None:
        parts.append(f"first picture after {moved['wait_seconds']:g} s")
    if (moved["longest_pause"] or 0) >= PAUSE_SECONDS:
        parts.append(f"longest gap {moved['longest_pause']:g} s")
    if moved["clip_mbps"] is not None:
        parts.append(f"clips at {moved['clip_mbps']:g} Mbit/s")
    slow = (moved["wait_seconds"] or 0) > SLOW_START_SECONDS
    gaps = (moved["longest_pause"] or 0) >= PAUSE_SECONDS
    # Recording starts again by itself after a fault, so it is not lost at once.
    fine = not (failed or broke or slow or gaps)
    return row("Video", True if fine else None, ", ".join(parts))


def _ago(minutes: float) -> str:
    if minutes < 2:
        return "just now"
    if minutes < 90:
        return f"{round(minutes)} minutes ago"
    return f"{round(minutes / 60)} hours ago"


def frigate_rows(stats: dict[str, Any] | None, tapo: set[str]) -> dict[str, list[Row]]:
    """Cameras that send their video straight to Frigate, all day long."""
    found = {}
    for name, camera in ((stats or {}).get("cameras") or {}).items():
        if name in tapo:
            continue
        pictures = camera.get("camera_fps") or 0
        wanted = camera.get("expected_fps") or 0
        breaks = camera.get("reconnects_last_hour") or 0
        text = f"{pictures:g} of {wanted:g} pictures a second"
        if breaks:
            text += f", broke off {breaks} times in the past hour"
        if pictures:
            quality = camera.get("connection_quality", "excellent")
            one = row("Video", True if quality in ("excellent", "fair") else None, text)
        else:
            title = f"The {readable(name)} camera sends no video"
            more = "Nothing is recorded from it. Check its power and its connection."
            one = row("Video", False, "No video arrives", **needs(title, more))
        found[name] = [one]
    return found


# This computer


def computer_rows(
    storage: dict[str, Any], stats: dict[str, Any] | None, now: float
) -> list[Row]:
    windows = files.on_windows()
    rows = [_processor(), _drive(), _storage(storage), _memory(), _work(), _ai(stats)]
    rows.append(_reads())
    if windows:
        text = "Windows does not pass on temperatures. The PC looks after its own"
        rows[0] = row("Temperature", None, text)
    broken = sensors.broken_programs()
    if broken:
        names = ", ".join(broken)
        title = "A part of Secure-Home is not running"
        more = needs(title, f"It is: {names}. Restart this {files.computer()}.")
        rows.append(row("Programs", False, f"Not running: {names}", **more))
    else:
        since = sensors.running_since(now)
        text = "All running"
        if since:
            text += f". Started {_ago((now - since) / 60)}"
        rows.append(row("Programs", True, text))
    return [one for one in rows if one]


def _processor() -> Row | None:
    found = sensors.processor()
    if not found:
        return None
    now, limit = found["now"], found["limit"] or PROCESSOR_LIMIT
    shown = f"Processor at {degrees(now)}"
    its = f"its limit is {degrees(limit)}"
    if not found["limit"]:
        its = f"most have a limit near {degrees(limit)}"
    if now >= limit - PROCESSOR_NEAR:
        text = f"{shown}, and {its}"
        more = "Move it out of the sun and clear its air vents, or it will switch off."
        hot = needs(f"The {files.computer()} is too hot", f"{text}. {more}", True)
        return row("Temperature", False, f"{text}. {more}", **hot)
    if now <= ROOM_COLDEST:
        text = (
            f"{shown}, so the room is below {degrees(ROOM_COLDEST)}. That is colder "
            "than this computer is made for"
        )
        cold = needs(f"The {files.computer()} is too cold", f"{text}.")
        return row("Temperature", False, text, **cold)
    return row("Temperature", True, f"{shown}, and {its}")


def _drive() -> Row | None:
    found, wear, errors = (
        sensors.drive(),
        sensors.drive_wear(),
        sensors.drive_errors(),
    )
    parts = []
    if found:
        parts.append(degrees(found["now"]))
    if wear is not None:
        parts.append(f"up to {wear}% worn")
    shown = ", ".join(parts)
    trouble = None
    if errors:
        trouble = "Linux found faults on it"
    elif wear is not None and wear >= WORN_DRIVE:
        trouble = "It is nearly worn out"
    if trouble:
        advice = f"{trouble}. Copy what you want to keep, and replace the drive soon"
        title = f"The {files.computer()}'s drive may fail"
        text = f"{shown}. {advice}" if shown else advice
        return row("Drive", False, text, **needs(title, f"{advice}."))
    if found and found["now"] >= (found["limit"] or DRIVE_LIMIT) - PROCESSOR_NEAR:
        return row("Drive", None, f"Hot, {shown}")
    return row("Drive", True, f"No faults{', ' if shown else ''}{shown}")


def _storage(storage: dict[str, Any]) -> Row:
    if storage["missing"]:
        text = "The drive for the recordings is missing"
        return row("Storage", False, text, **needs(text, "Nothing can be recorded."))
    used, text = storage["used_percent"], f"{storage['free_gb']} GB free"
    level = {"level": used, "unit": "used"}
    # The Windows app makes room by deleting the oldest recordings.
    if used >= FULL_DISK and not files.on_windows():
        title = f"The {files.computer()}'s storage is almost full"
        more = needs(title, f"{text}. The oldest clips are deleted to make room.")
        return row("Storage", False, f"{text}. Almost full", **more, **level)
    return row("Storage", True, text, **level)


def _memory() -> Row | None:
    found = sensors.memory()
    if not found:
        return None
    used = found["used_percent"]
    text = f"{found['total_gb']} GB in all"
    if used >= FULL_MEMORY:
        text += ". Almost full, so everything gets slower"
    good = None if used >= FULL_MEMORY else True
    return row("Memory", good, text, level=used, unit="used")


def _work() -> Row:
    busy = sensors.busy_percent()
    if busy >= OVERLOADED:
        text = "More work than it can do. Pictures are skipped and alerts come later"
        return row("Processor", None, text, level=100, unit="busy")
    return row("Processor", True, "Keeping up", level=min(busy, 100), unit="busy")


def _reads() -> Row | None:
    """The reader of plates and faces on a TrueNAS. It may be slow, never in the way."""
    told = clip_reads.state()
    if told is None:
        return None
    name, waiting = "Plates and faces", told["waiting"]
    if told["state"] == "downloading":
        return row(name, None, "Downloading what it needs to read them, once")
    if told["state"] != "reading":
        return row(name, None, "Not read now. Recording and alerts go on without it")
    clips = "1 clip" if waiting == 1 else f"{waiting} clips"
    text = f"Reading, {clips} waiting" if waiting else "Every clip is read"
    return row(name, True, text)


def _ai(stats: dict[str, Any] | None) -> Row | None:
    speeds = [
        detector["inference_speed"]
        for detector in ((stats or {}).get("detectors") or {}).values()
        if detector.get("inference_speed")
    ]
    if not speeds:
        return None
    came, skipped = stats.get("camera_fps") or 0, stats.get("skipped_fps") or 0
    share = round(100 * skipped / came) if came else 0
    text = f"{max(speeds):.0f} ms for each picture, {share}% skipped"
    return row(
        "Person and car search", True if share < SKIPPED_PICTURES else None, text
    )


def away_rows(state: dict[str, Any]) -> list[Row]:
    """Reaching this laptop from away. Nothing to say while the owner has it off."""
    if state["state"] in ("off", "missing", "starting") or state.get("new"):
        return []
    name, days = "From away", state.get("days_left")
    if state["state"] != "on":
        title = "Phones can't reach the laptop from away"
        text = "Sign in to Tailscale again on the System page of the laptop."
        return [row(name, False, "Not signed in to Tailscale", **needs(title, text))]
    if days is not None and days <= WARN_DAYS:
        title = "Alerts away from home will stop soon"
        text = (
            f"The laptop's sign-in to Tailscale ends in {max(days, 0)} days. On"
            " Tailscale's website, turn off key expiry for this laptop."
        )
        return [row(name, False, f"Ends in {max(days, 0)} days", **needs(title, text))]
    if not state["online"]:
        return [row(name, None, "No internet, so only phones here get alerts")]
    return [row(name, True, "Phones reach it through Tailscale")]


def copies_rows(state: dict[str, Any]) -> list[Row]:
    if not state["host"]:
        return []
    speed = f". The last one went at {state['mbps']:g} Mbit/s" if state["mbps"] else ""
    waiting = state["waiting"]
    if state["problem"]:  # copies.py sends its own message about this
        left = f". Clips waiting: {waiting}" if waiting else ""
        return [row("Clips", False, f"{state['problem']}{left}")]
    if waiting is None:
        return [row("Clips", None, "Starting")]
    if waiting:
        return [row("Clips", True, f"Copying, {waiting} waiting{speed}")]
    rows = [row("Clips", True, f"All copied{speed}")]
    if state["missed"]:
        text = f"{state['missed']} were deleted here before they were copied"
        rows.append(row("Lost", None, text))
    return rows


# History, for the charts and the forecast


class History:
    """One short line every ten minutes. It survives a restart and an update."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._lines = self._load()
        self._trimmed = 0.0

    @staticmethod
    def _load() -> list[dict[str, Any]]:
        try:
            text = HISTORY.read_text(errors="replace")
        except FileNotFoundError:
            return []
        lines = []
        for line in text.splitlines():
            try:
                one = json.loads(line)
                if all(len(values) == 2 for values in one["cameras"].values()):
                    lines.append(one | {"t": int(one["t"])})
            except (ValueError, KeyError, TypeError, AttributeError):
                continue  # half a line, from a power cut
        return lines

    def add(self, line: dict[str, Any]) -> None:
        with self._lock:
            now = line["t"]
            oldest = now - HISTORY_SECONDS
            # Later ones stay, because then it is the clock that is wrong.
            self._lines = [one for one in self._lines if one["t"] > oldest]
            self._lines.append(line)
            try:
                if now - self._trimmed >= TRIM_SECONDS or now < self._trimmed:
                    text = "".join(f"{json.dumps(one)}\n" for one in self._lines)
                    files.write_text(HISTORY, text)
                    self._trimmed = now
                else:
                    with HISTORY.open("a") as file:
                        file.write(f"{json.dumps(line)}\n")
            except OSError as error:
                logger.warning("Could not save the health history: %s", error)

    def lines(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._lines)

    def camera(self, name: str) -> list[tuple[float, int | None, int | None]]:
        """When, how full the battery was, and how warm it was."""
        return [
            (line["t"], *line["cameras"][name])
            for line in self.lines()
            if name in line["cameras"]
        ]

    def days_left(self, name: str, now: float) -> float | None:
        """Until the battery is too low to record, if it falls as in the past days.

        None while it holds, or when there is less than a day to go by.
        """
        known = [
            (t, percent)
            for t, percent, _ in self.camera(name)
            if percent is not None and now - FORECAST_SECONDS < t <= now
        ]
        if not known or known[-1][0] - known[0][0] < FORECAST_LEAST_SECONDS:
            return None
        (start, before), (end, after) = known[0], known[-1]
        lost = before - after
        # A little up and down is normal with a solar panel.
        if lost < 3:
            return None
        return max(after - EMPTY_BATTERY, 0) / (lost / ((end - start) / 86400))


# Putting it together


class HealthWatch:
    def __init__(
        self,
        bridge: Callable[[], dict[str, Any] | None],
        cameras: Callable[[], Iterable[str]],
        storage: Callable[[], dict[str, Any]],
    ) -> None:
        self._bridge = bridge
        self._cameras = cameras
        self._storage = storage
        self._history: History | None = None
        self._told: dict[str, dict[str, Any]] = files.read_json(TOLD, {})
        self._kept_at = 0.0
        self._hottest: int | None = None
        self._latest: dict[str, Any] | None = None

    @property
    def history(self) -> History:
        if self._history is None:
            self._history = History()
        return self._history

    def run(self) -> None:
        while True:
            bridge = None
            try:
                bridge = self.look(time.time())
            # One odd answer from a device must not end the watching.
            except Exception:
                logger.exception("Could not check the health")
            # Right after a start it only needs a few seconds more.
            time.sleep(AGAIN_SECONDS if bridge is None else LOOK_SECONDS)

    def look(self, now: float) -> dict[str, Any] | None:
        """Check everything once. Returns what the bridge said, or None."""
        bridge = self._bridge()
        self._latest = self._judge(bridge, now)
        self._keep(bridge or {}, now)
        self._tell(self._latest, now)
        return bridge

    def _judge(self, bridge: dict[str, Any] | None, now: float) -> dict[str, Any]:
        full = files.load_settings()["mode"] == "full"
        stats = watch.ask_frigate("stats") if full else None
        cameras = {
            name: camera_rows(name, camera, self.history.days_left(name, now))
            for name, camera in (bridge or {}).items()
        }
        if files.PAUSED.exists():
            cameras = {name: [paused_row()] for name in self._cameras()}
        elif bridge is None:
            cameras = {name: [NO_BRIDGE] for name in self._cameras()}
        cameras |= frigate_rows(stats, set(cameras))
        return {
            "time": now,
            "cameras": cameras,
            "computer": computer_rows(self._storage(), stats, now)
            + away_rows(away.view()),
            "copies": copies_rows(copies.view()),
        }

    def _keep(self, bridge: dict[str, Any], now: float) -> None:
        processor = sensors.processor()
        if processor:
            self._hottest = max(self._hottest or -100, processor["now"])
        if 0 <= now - self._kept_at < KEEP_LINE_SECONDS:
            return
        self._kept_at = now
        line = {"t": round(now), "cpu": self._hottest, "cameras": {}}
        for name, camera in bridge.items():
            minutes = camera.get("camera_checked_minutes_ago")
            fresh = minutes is not None and minutes * 60 <= KEEP_LINE_SECONDS
            heat = (camera.get("camera") or {}).get("battery_temperature")
            line["cameras"][name] = [camera.get("battery"), heat if fresh else None]
        self._hottest = None
        self.history.add(line)

    def _tell(self, latest: dict[str, Any], now: float) -> None:
        """Say each thing once, when it has lasted and somebody can do something."""
        before = json.dumps(self._told)
        for key, message in _messages(latest).items():
            known = self._told.setdefault(key, {"first": now, "told": False})
            known["last"] = now
            known["first"] = min(known["first"], now)  # the clock was set back
            lasted = now - known["first"] >= LASTING_SECONDS
            if known["told"] or not lasted or silent.get():
                continue
            if alerts.night(now) and not message["urgent"]:
                continue
            known["told"] = True
            logger.info("%s", message["title"])
            if message["urgent"]:
                alerts.wake()
            alerts.send(
                message["title"],
                message["text"],
                urgent=message["urgent"],
                camera=key.partition("/")[0] or None,
            )
        for key, known in list(self._told.items()):
            gone = now - known["last"]
            # What was never said needs no pause, and a corrected clock starts over.
            if gone > (GONE_SECONDS if known["told"] else LOOK_SECONDS * 2) or gone < 0:
                del self._told[key]
        if json.dumps(self._told) != before:
            try:
                files.write_json(TOLD, self._told)
            except OSError as error:
                logger.warning("Could not save what was said: %s", error)

    def problems(self) -> dict[str, list[str]]:
        """What needs somebody, for the check on the Watch page."""
        latest = self._latest or {"cameras": {}, "computer": []}
        parts = {**latest["cameras"], "": latest["computer"]}
        return {
            part: [
                f"{one['name']}: {one['text']}" for one in rows if one["good"] is False
            ]
            for part, rows in parts.items()
        }

    def view(self) -> dict[str, Any]:
        """Everything the Health page shows."""
        latest = self._latest or {"time": None, "cameras": {}, "computer": []}
        history = self.history
        return latest | {
            "history": {name: history.camera(name) for name in latest["cameras"]},
            "processor": [
                (line["t"], line.get("cpu"))
                for line in history.lines()
                if line.get("cpu") is not None
            ],
            "limits": {
                "camera": [CAMERA_COLDEST, CAMERA_HOTTEST],
                "charge": [CHARGE_COLDEST, CAMERA_HOTTEST],
                # What is known is about laptops.
                "room": None if files.is_guest() else [ROOM_COLDEST, ROOM_HOTTEST],
            },
        }


def _messages(latest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    parts = {**latest["cameras"], "": latest["computer"]}
    return {
        f"{part}/{one['name']}": one["alert"]
        for part, rows in parts.items()
        for one in rows
        if "alert" in one
    }
