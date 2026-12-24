"""What the control center shows and changes for the Bluetooth sensor.

view() answers GET /api/bluetooth. act() answers POST /api/bluetooth/<action>
and raises ValueError with a message for the person when something is wrong.
Addresses stay on this side: the page gets a temporary id instead.
"""

import time

from . import bluetooth_store as store
from . import silent
from .bluetooth_tracker import distance

STALE_SECONDS = 180


def view() -> dict:
    if not store.DATABASE.parent.is_dir():  # the sensor has never started
        return {"state": "stopped", "silent": silent.get(), "alert": None}
    state = store.read_state()
    if time.time() - state.get("updated", 0) > STALE_SECONDS:
        state = {"state": "stopped"}
    live = [
        {key: value for key, value in device.items() if key != "address"}
        | {"ends": device["address"][-5:]}
        for device in state.get("live", [])
    ]
    live.sort(key=lambda device: -device["rssi"])
    database = store.connect()
    try:
        events = database.execute(
            "SELECT id, kind, name, started, ended, peak, zone, count, outcome,"
            " camera, camera_event, incident FROM events ORDER BY started DESC LIMIT 100"
        ).fetchall()
        devices = database.execute(
            "SELECT rowid AS id, kind, name, zone FROM devices ORDER BY kind DESC, name"
        ).fetchall()
        alert = database.execute(
            "SELECT id, kind, zone, peak, count, started, outcome FROM events"
            " WHERE outcome = 'alert' AND dismissed = 0"
            " AND kind IN ('unknown', 'private') ORDER BY started DESC LIMIT 1"
        ).fetchone()
    finally:
        database.close()
    return {
        "state": state["state"],
        "problem": state.get("problem"),
        "learned": state.get("learned", 0),
        "zones": state.get("zones", []),
        "silent": silent.get(),
        "alert": _banner(alert),
        "keep_days": store.settings()["keep_days"],
        "live": live,
        "events": [dict(row) | {"distance": distance(row["peak"])} for row in events],
        "devices": [dict(row) for row in devices],
    }


def _banner(row) -> dict | None:
    if row is None:
        return None
    return {
        "sensor": "bluetooth",
        "id": row["id"],
        "kind": "unknown",
        "place": row["zone"],
        "zone": row["zone"],
        "distance": distance(row["peak"]),
        "count": row["count"],
        "start": row["started"],
        "started": row["started"],
        "outcome": row["outcome"],
    }


def act(action: str, data: dict) -> dict:
    actions = {
        "silent": _silent,
        "seen": _seen,
        "enroll": _enroll,
        "remove": _remove,
        "save": _save,
        "learn": _learn,
    }
    if action not in actions or not isinstance(data, dict):
        raise ValueError("Unknown action")
    database = store.connect()
    try:
        actions[action](database, data)
    finally:
        database.close()
    return {"ok": True}


def _text(data: dict, key: str, message: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(message)
    return value.strip()[:80]


def _silent(_, data: dict) -> None:
    if not isinstance(data.get("silent"), bool):
        raise ValueError("Say whether silent mode is on or off")  # noqa: TRY004
    silent.set(data["silent"])


def _seen(database, _) -> None:
    database.execute("UPDATE events SET dismissed = 1 WHERE dismissed = 0")


def _enroll(database, data: dict) -> None:
    name = _text(data, "name", "Enter a name")
    kind = data.get("kind")
    if kind not in ("worker", "equipment"):
        raise ValueError("Choose a person's device or equipment")
    if kind == "worker" and data.get("agreed") is not True:
        raise ValueError("Enroll a person's device only if they know and agree")
    live = store.read_state().get("live", [])
    device = next((d for d in live if d["id"] == data.get("id")), None)
    if device is None:
        raise ValueError("That device is out of range. Bring it closer and try again")
    database.execute(
        "INSERT OR REPLACE INTO devices VALUES (?, ?, ?, ?, ?)",
        (device["address"], kind, name, device["zone"], device["rssi"]),
    )


def _remove(database, data: dict) -> None:
    database.execute("DELETE FROM devices WHERE rowid = ?", (data.get("id"),))


def _save(database, data: dict) -> None:
    incident = _text(data, "incident", "Enter the report number or incident date")
    changed = database.execute(
        "UPDATE events SET incident = ? WHERE id = ?", (incident, data.get("id"))
    ).rowcount
    if not changed:
        raise ValueError("That entry has already been deleted")


def _learn(database, _) -> None:
    """Forget the equipment and learn again. Enrolled people stay."""
    database.execute("BEGIN IMMEDIATE")
    database.execute("DELETE FROM devices WHERE kind = 'equipment'")
    database.execute("DELETE FROM learning")
    store.set_meta(database, "learned_seconds", 0)
    store.set_meta(database, "learned_windows", {})
    store.set_meta(database, "private_counts", {})
    store.set_meta(database, "learn_round", time.time())
    database.execute("COMMIT")
