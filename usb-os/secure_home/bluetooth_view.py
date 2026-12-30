"""What the control center shows and changes for the Bluetooth sensor.

view() answers GET /api/bluetooth. act() answers POST /api/bluetooth/<action>
and raises ValueError with a message for the person when something is wrong.
Addresses stay on this side: the page gets a temporary id instead.
"""

import time

from . import bluetooth_phones as phones
from . import bluetooth_store as store
from . import alerts, silent
from .bluetooth_pair import pairing
from .bluetooth_range import MIN_POINTS, distance, feet_text

STALE_SECONDS = 180
WALK_DELAY = 30  # time to reach the spot
WALK_SECONDS = 45


def view() -> dict:
    if not store.DATABASE.parent.is_dir():  # the sensor has never started
        return {
            "state": "stopped",
            "silent": silent.get(),
            "alert": None,
            "pairing": pairing.status(),
        }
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
        database.execute("BEGIN")  # so that everything shown is from one moment
        events = database.execute(
            "SELECT id, kind, name, started, ended, peak, zone, count, outcome,"
            " camera, camera_event, incident, closer, unusual FROM events ORDER BY started DESC LIMIT 100"
        ).fetchall()
        devices = database.execute(
            "SELECT rowid AS id, kind, name, zone FROM devices ORDER BY kind DESC, name"
        ).fetchall()
        alert = database.execute(
            "SELECT id, kind, zone, peak, count, started, outcome FROM events"
            " WHERE outcome = 'alert' AND dismissed = 0"
            " AND kind IN ('unknown', 'private') ORDER BY started DESC LIMIT 1"
        ).fetchone()
        fits = store.fits(database)
        points = database.execute("SELECT * FROM ranges ORDER BY zone, feet").fetchall()
        walk = store.get_meta(database, "walk", None)
        walk_result = store.get_meta(database, "walk_result", None)
    finally:
        database.close()
    for zone in state.get("zones", []):
        zone["points"] = [p["feet"] for p in points if p["zone"] == zone["name"]]
        zone["measured"] = zone["name"] in fits
    return {
        "state": state["state"],
        "problem": state.get("problem"),
        "learned": state.get("learned", 0),
        "zones": state.get("zones", []),
        "silent": silent.get(),
        "alert": _banner(alert, fits),
        "pairing": pairing.status(),
        "walk": _walk_progress(walk),
        "walk_result": walk_result,
        "walk_points": MIN_POINTS,
        "keep_days": store.settings()["keep_days"],
        "live": live,
        "events": [dict(row) | _distance(row, fits) for row in events],
        "devices": [
            {"id": phones.PREFIX + key, "kind": "worker", "name": phone["name"]}
            | {"phone": True}
            for key, phone in phones.load().items()
        ]
        + [dict(row) for row in devices],
    }


def _distance(row, fits: dict) -> dict:
    fitted = fits.get(row["zone"])
    return {
        "distance": distance(row["peak"], fitted),
        "feet": feet_text(row["peak"], fitted),
    }


def _walk_progress(walk: dict | None) -> dict | None:
    if walk is None or time.time() > walk["end"] + 60:  # the sensor stopped
        return None
    now = time.time()
    return {
        "zone": walk["zone"],
        "feet": walk["feet"],
        "starts_in": max(0, round(walk["start"] - now)),
        "ends_in": max(0, round(walk["end"] - now)),
    }


def _banner(row, fits: dict) -> dict | None:
    if row is None:
        return None
    return {
        "sensor": "bluetooth",
        "id": row["id"],
        "kind": "unknown",
        "place": row["zone"],
        "zone": row["zone"],
        **_distance(row, fits),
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
        "pair": _pair,
        "pair_code": _pair_code,
        "pair_cancel": lambda *_: pairing.cancel(),
        "walk": _walk,
        "walk_clear": _walk_clear,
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
    if data["silent"] and not silent.get():
        # So that nobody can quietly turn the alarms off at the screen
        alerts.send("Silent mode was turned on", "At the Secure-Home screen, just now")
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
    state = store.read_state()
    found = [*state.get("live", []), *state.get("equipment", [])]
    device = next((d for d in found if d["id"] == data.get("id")), None)
    if device is None:
        raise ValueError("That device is out of range. Bring it closer and try again")
    if kind == "equipment":
        # A better name keeps the learned signal, which shows whether it was moved.
        renamed = database.execute(
            "UPDATE devices SET name = ? WHERE address = ? AND kind = 'equipment'",
            (name, device["address"]),
        )
        if renamed.rowcount:
            return
    database.execute(
        "INSERT OR REPLACE INTO devices VALUES (?, ?, ?, ?, ?)",
        (device["address"], kind, name, device["zone"], device["rssi"]),
    )


def _remove(database, data: dict) -> None:
    """Forget a device, and what the log says about the person carrying it."""
    device = data.get("id")
    if isinstance(device, str) and device.startswith(phones.PREFIX):
        name = phones.remove(device.removeprefix(phones.PREFIX))
        address = device
    else:
        row = database.execute(
            "DELETE FROM devices WHERE rowid = ? RETURNING kind, name, address",
            (device,),
        ).fetchone()
        name = row["name"] if row and row["kind"] == "worker" else None
        address = row["address"] if row else None
    walk = store.get_meta(database, "walk", None)
    if walk and walk["address"] == address:
        store.set_meta(database, "walk", None)
    if name is not None:
        database.execute(
            "DELETE FROM events WHERE kind = 'known' AND name = ? AND incident IS NULL",
            (name,),
        )


def _pair(_, data: dict) -> None:
    name = _text(data, "name", "Enter a name")
    if data.get("agreed") is not True:
        raise ValueError("Enroll a person's device only if they know and agree")
    pairing.start(name)


def _pair_code(_, data: dict) -> None:
    """The codes match (true or false), or the code shown on the phone."""
    value = data.get("code")
    if isinstance(value, str) and value.strip().isdecimal() and len(value.strip()) <= 6:
        value = int(value)
    elif not isinstance(value, bool):
        raise ValueError("Enter the 6 digit code shown on the phone")
    pairing.reply(value)


def _walk(database, data: dict) -> None:
    feet = data.get("feet")
    if (
        isinstance(feet, bool)
        or not isinstance(feet, int | float)
        or not 3 <= feet <= 500
    ):
        raise ValueError("Enter a distance from 3 to 500 feet")
    zones = {z["name"]: z for z in store.read_state().get("zones", [])}
    zone = data.get("zone")
    if zone not in zones or not zones[zone]["online"]:
        raise ValueError("That sensor isn't running")
    device = data.get("id")
    if isinstance(device, str) and device.startswith(phones.PREFIX):
        known = device.removeprefix(phones.PREFIX) in phones.load()
        address = device if known else None
    else:
        row = database.execute(
            "SELECT address FROM devices WHERE rowid = ? AND kind = 'worker'", (device,)
        ).fetchone()
        address = row["address"] if row else None
    if address is None:
        raise ValueError("Choose an enrolled phone or tag to carry")
    start = time.time() + WALK_DELAY
    store.set_meta(database, "walk_result", None)
    store.set_meta(
        database,
        "walk",
        {
            "address": address,
            "zone": zone,
            "feet": feet,
            "start": start,
            "end": start + WALK_SECONDS,
        },
    )


def _walk_clear(database, data: dict) -> None:
    database.execute("DELETE FROM ranges WHERE zone = ?", (data.get("zone"),))
    store.set_meta(database, "walk_result", None)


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
