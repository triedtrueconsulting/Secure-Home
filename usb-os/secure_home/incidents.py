"""Joins every sensor's signals into scored incidents: python3 -m secure_home.incidents

It looks at short lists that other parts already keep, every 15 seconds, and
never at video. The page, the saving and the export are in incidents_view.py.
"""

import hashlib
import json
import logging
import os
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

from . import files, plates
from . import incidents_sources as sources
from . import incidents_store as stores
from .clip_reads import ClipReads
from .incidents_score import Signal
from .incidents_store import LEVELS, Store

try:
    # Added by the Bluetooth sensor: the silent switch and alerts to a phone
    from . import alerts, silent
except ImportError:
    alerts = silent = None

logger = logging.getLogger(__name__)

LOOK_SECONDS = 15
# Usually only new events are asked for. Now and then a longer look finds plates
# and vehicle details that were added later, and whatever a restart missed.
RECENT_SECONDS = 15 * 60
LONG_LOOK_SECONDS = 10 * 60
LONG_LOOK_BACK_SECONDS = 24 * 3600
# Older than this, a visit is only logged. Nobody can act on it as an alert.
ALERT_SECONDS = 2 * 3600
LATE_SECONDS = 15 * 60
# On a busy day one incident can last for hours. After this long without anybody new,
# the next person is worth another alert.
PERSON_AGAIN_SECONDS = 30 * 60

MAX_TRIES = 9
# How the picture of a face is named. Most people never show theirs to the camera.
FACE = "-face.webp"
NO_FACE = "no face picture"
FREE_BYTES = 1_000_000_000


class Joiner:
    def __init__(self, store: Store) -> None:
        self.store = store
        on_nas = files.on_nas() and files.way_to_run(files.load_settings()) == "lite"
        self.frigate = ClipReads() if on_nas else sources.Frigate()
        self._last_long_look = -float(LONG_LOOK_SECONDS)
        self._settings_time: float | None = None

    def look(self, now: float) -> None:
        settings = stores.settings()
        since = now - settings["kept_days"] * 86400
        long_look = time.monotonic() - self._last_long_look >= LONG_LOOK_SECONDS
        clips = sources.all_clips(since)
        found = sources.clip_signals(clips, settings)
        found += sources.wifi_signals(since, now)
        found += sources.protection_signals(since)
        try:
            found += sources.bluetooth_signals(since)
        except sqlite3.Error as error:
            logger.warning("Could not read the Bluetooth log: %s", error)
        seen = self._ask_frigate(settings, clips, long_look, now)
        plates.remember(self.store, seen)
        found += plates.Names(self.store).apply(seen)
        # What has gone on for longer than anything is kept, such as a missing pump,
        # was deleted before and must not start a new incident each time.
        found = [s for s in found if not s.opens or s.reach(now) >= since]
        touched = self.store.add(found, now)
        self._rate_again_after_changes(now)
        for incident in sorted(touched):
            self.alert(incident, now)
        if long_look:
            self.store.delete_old(now, settings["kept_days"])
            plates.tidy(self.store, now, settings)
            if self.store.get("frigate") == "running":
                try:
                    plates.read_past(self.store, self.frigate, settings, now)
                except (OSError, ValueError, KeyError) as error:
                    logger.warning("Could not read past visits yet: %s", error)
            self._last_long_look = time.monotonic()

    def _ask_frigate(
        self,
        settings: dict[str, Any],
        clips: dict[str, list[dict[str, Any]]],
        long_look: bool,
        now: float,
    ) -> list[Signal]:
        if not files.reads_plates(settings["all"]):
            self.store.put("frigate", "not used")
            self.store.put("frigate_clock", None)
            return []
        kept = settings["kept_days"] * 86400
        back = min(LONG_LOOK_BACK_SECONDS, kept) if long_look else RECENT_SECONDS
        try:
            events = self.frigate.events(now - back)
            if long_look:
                self.store.put("frigate_clock", self.frigate.clock_error(now))
            self.store.put("cameras", self._cameras(events))
            self.store.put("frigate", "running")
        except sources.SignInError as error:
            self.store.put("frigate", str(error))
            return []
        except (OSError, ValueError, KeyError) as error:
            logger.info("Frigate did not answer: %s", error)
            self.store.put("frigate", "not reachable")
            return []
        return sources.event_signals(events, clips, settings, now)

    def _cameras(self, events: list[dict[str, Any]]) -> list[str]:
        """Cameras seen so far, so the page can offer them for naming."""
        return sorted({*self.store.get("cameras", []), *(e["camera"] for e in events)})

    def _rate_again_after_changes(self, now: float) -> None:
        try:
            changed = files.SETTINGS.stat().st_mtime
        except FileNotFoundError:
            changed = 0.0
        if self._settings_time not in (None, changed):
            self.store.rate_all(now)
        self._settings_time = changed

    # Alerts

    def alert(self, incident: int, now: float) -> None:
        """Send an alert when an incident first matters, gets worse, or somebody comes.

        By day an unknown person scores too little to matter, because it is often a
        visitor. The owner chose the alert hours, so within them a person always counts.
        """
        row = self.store.incident(incident)
        signals = [s for s in self.store.signals(incident, now) if s.opens]
        in_hours = files.may_alert(files.load_settings(), row["end"])
        came = max((s.start for s in signals if s.kind == "person"), default=None)
        level = LEVELS[row["level"]]
        if came is not None and in_hours:
            level = max(level, LEVELS["check"])
        told = self.store.get("person_alerted", 0)
        if told > now:  # from before the clock was set back
            told = 0
        somebody_new = came is not None and came - told >= PERSON_AGAIN_SECONDS
        if level <= row["alerted"] and not (level and somebody_new):
            if row["level"] == "low" and in_hours:
                self._only_animals(row, now)
            return
        if level < LEVELS["high"] and not in_hours:
            return  # outside the alert hours this is only listed
        self.store.database.execute(
            "UPDATE incidents SET alerted = max(alerted, ?) WHERE id = ?",
            (level, incident),
        )
        if came is not None:
            self.store.put("person_alerted", max(came, told))
        if now - row["end"] > ALERT_SECONDS:
            return
        # The sensors send their own alert for what only they noticed.
        if row["level"] == "check" and all(
            s.source in ("wifi", "bluetooth") for s in signals
        ):
            return
        if silent and silent.get():
            return
        files.wake(now)
        if alerts:
            # The camera that saw the person matters more than one that saw movement.
            seen = sorted(signals, key=lambda s: s.kind != "person")
            alerts.send(
                *message(row, signals, now),
                urgent=row["level"] == "high",
                camera=next((s.camera for s in seen if s.camera), None),
            )

    def _only_animals(self, row: sqlite3.Row, now: float) -> None:
        """Say without a sound that the movement was animals, once for each incident."""
        if row["id"] == self.store.get("animals_told") or silent and silent.get():
            return
        signals = self.store.signals(row["id"], now)
        moved = [s for s in signals if s.opens]
        animals = [s for s in signals if s.kind == "animal"]
        if not animals or {s.kind for s in moved} != {"motion"}:
            return
        self.store.put("animals_told", row["id"])
        if alerts and now - row["end"] <= LATE_SECONDS:
            places = ", ".join(dict.fromkeys(s.place for s in animals))
            names = " and ".join(sorted({s.data["label"] for s in animals}))
            alerts.send(
                f"Only animals at {places}",
                f"The camera recognized: {names}. No person was recognized.",
                quiet=True,
                camera=animals[0].camera,
            )


def message(row: sqlite3.Row, signals: list[Signal], now: float) -> tuple[str, str]:
    """The phone alert. It names no people, because it leaves the property."""
    # Movement elsewhere, such as cattle, must not hide where the person is.
    telling = [s for s in signals if s.kind != "motion"] or signals
    telling.sort(key=lambda s: s.kind != "person")
    places = list(dict.fromkeys(s.place for s in telling if s.place))
    where = f" at {', '.join(places[:3])}" if places else ""
    heading = f"{row['title']}{where}"
    if row["level"] == "high":
        heading = f"HIGH: {heading}"
    if row["level"] == "low":
        came = max(s.start for s in telling)
        text = f"Seen at {time.strftime('%H:%M', time.localtime(came))}."
    else:
        started = time.strftime("%H:%M", time.localtime(row["start"]))
        text = f"Started {started}. Score {row['score']} of 100."
    if now - row["end"] > LATE_SECONDS:
        text += " This arrived late. They may have left."
    reasons = [r["text"] for r in json.loads(row["reasons"]) if r["points"] > 0]
    advice = "Check the cameras. Call the police, do not go out."
    if row["level"] == "low":  # a person by day, who can simply be a visitor
        advice = "Check the cameras before you go out."
    text += f"\n{'. '.join(reasons)}.\n{advice}"
    return heading, text


# Keeping the files of saved incidents


def folder_of(incident: int) -> Path:
    return stores.FOLDER / "evidence" / str(incident)


def wanted_files(signals: list[Signal]) -> dict[str, tuple[str, str]]:
    """File name: (signal, where it comes from) for everything worth keeping."""
    wanted: dict[str, tuple[str, str]] = {}
    for signal in signals:
        if signal.known:
            continue
        data = signal.data
        # A clip on this computer is better than Frigate's recording of its replay.
        if clip := data.get("clip"):
            wanted.setdefault(
                f"{signal.camera}-{clip}", (signal.key, f"tapo/{signal.camera}/{clip}")
            )
        if signal.source != "camera" or signal.end is None:
            continue
        event = data["event"]
        if data.get("snapshot"):
            wanted[f"{signal.camera}-{event}.webp"] = (
                signal.key,
                f"events/{event}/snapshot-clean.webp",
            )
        if signal.kind == "person":
            wanted[f"{signal.camera}-{event}{FACE}"] = (
                signal.key,
                f"events/{event}/face.webp",
            )
        if data.get("video") and not clip:
            wanted[f"{signal.camera}-{event}.mp4"] = (
                signal.key,
                f"events/{event}/clip.mp4",
            )
    return wanted


def evidence_of(store: Store, incident: int) -> list[sqlite3.Row]:
    """The files of a kept incident, without faces that were never seen."""
    return store.database.execute(
        "SELECT * FROM evidence WHERE incident = ? AND ifnull(problem, '') != ?"
        " ORDER BY file",
        (incident, NO_FACE),
    ).fetchall()


class Keeper:
    """Copies the files of saved incidents, before the originals are deleted."""

    def __init__(self, store: Store, frigate: sources.Frigate) -> None:
        self.store = store
        self.frigate = frigate

    def keep(self, now: float) -> None:
        database = self.store.database
        saved = database.execute("SELECT id FROM incidents WHERE saved = 1").fetchall()
        for row in saved:
            wanted = wanted_files(self.store.signals(row["id"], now))
            database.executemany(
                "INSERT OR IGNORE INTO evidence (incident, file, signal, origin)"
                " VALUES (?, ?, ?, ?)",
                [(row["id"], name, *rest) for name, rest in wanted.items()],
            )
        waiting = database.execute(
            "SELECT * FROM evidence WHERE copied IS NULL AND tries < ? AND next_try <= ?",
            (MAX_TRIES, now),
        ).fetchall()
        for item in waiting:
            self._copy(item, now)
        self._delete_released({str(row["id"]) for row in saved})

    def _copy(self, item: sqlite3.Row, now: float) -> None:
        target = folder_of(item["incident"]) / item["file"]
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".part")
        problem = None
        try:
            if shutil.disk_usage(target.parent).free < FREE_BYTES:
                raise OSError("this computer's storage is nearly full")
            digest, size = hashlib.sha256(), 0
            with self._open(item["origin"]) as original, partial.open("wb") as copy:
                while chunk := original.read(1 << 18):
                    copy.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
                copy.flush()
                os.fsync(copy.fileno())
            if not size:
                raise OSError("the file was empty")
            partial.replace(target)
        except (OSError, ValueError) as error:
            partial.unlink(missing_ok=True)
            problem = str(error)
            if item["file"].endswith(FACE) and getattr(error, "code", None) == 404:
                self.store.database.execute(
                    "UPDATE evidence SET tries = ?, problem = ?"
                    " WHERE incident = ? AND file = ?",
                    (MAX_TRIES, NO_FACE, item["incident"], item["file"]),
                )
                return
        if problem is None:
            change = "copied = ?, size = ?, sha256 = ?, problem = NULL"
            values: tuple = (now, size, digest.hexdigest())
        else:
            logger.warning("Could not copy %s yet: %s", item["file"], problem)
            change = "tries = tries + 1, next_try = ?, problem = ?"
            values = (now + 60 * 2 ** item["tries"], problem)
        self.store.database.execute(
            f"UPDATE evidence SET {change} WHERE incident = ? AND file = ?",
            (*values, item["incident"], item["file"]),
        )

    def _open(self, origin: str) -> Any:
        if origin.startswith("tapo/"):
            _, camera, name = origin.split("/")
            return (files.CLIPS / camera / "played" / name).open("rb")
        return self.frigate.open(origin)

    def _delete_released(self, saved: set[str]) -> None:
        """Remove the files of incidents that are no longer kept."""
        for folder in (stores.FOLDER / "evidence").glob("*"):
            if folder.name not in saved:
                shutil.rmtree(folder)
                self.store.database.execute(
                    "DELETE FROM evidence WHERE incident = ?", (folder.name,)
                )


def main() -> None:
    from .reports import Reporter  # it needs this file itself

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    with Store() as store:
        joiner = Joiner(store)
        keeper = Keeper(store, joiner.frigate)
        reporter = Reporter(store)
        while True:
            try:
                now = time.time()
                joiner.look(now)
                keeper.keep(now)
                reporter.look(now, time.monotonic())
                plates.keep_photos(store, joiner.frigate, now)
            except (OSError, sqlite3.Error) as error:
                logger.warning("Will try again: %s", error)
            # One unreadable record must not stop everything else from being joined.
            except Exception:
                logger.exception("Will try again")
            time.sleep(LOOK_SECONDS)


if __name__ == "__main__":
    main()
