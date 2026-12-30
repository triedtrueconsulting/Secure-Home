"""Case files the owner opens about trespass and theft on their own land.

The owner decides which incidents belong to a case. Nothing here compares faces,
or links people by their phones: only a license plate is ever matched by itself.
view() answers GET /api/cases and act() answers POST /api/cases/<action>.
"""

import datetime
import re
import sqlite3
import time
from collections.abc import Callable
from typing import Any

from . import files, incidents_export, incidents_profile, incidents_view
from . import incidents_store as stores
from .incidents_score import Signal
from .incidents_store import VISIT_SECONDS, Store, plain_plate

KINDS = ("vehicle", "person", "other")
REVIEW_DAYS = 90
MAX_RECENT = 60
MAX_VISITS = 6
TEXTS = {"name": 80, "plate": 15, "look": 500, "losses": 500, "police": 80}
TEXTS["note"] = 2000


def view() -> dict[str, Any]:
    chosen = stores.settings()
    shared = {
        "kept_days": chosen["kept_days"],
        "reads_plates": files.way_to_run(chosen["all"]) != "lite",
    }
    if not (stores.FOLDER / "incidents.db").exists():
        return shared | {
            "cases": [],
            "repeats": [],
            "recent": [],
            "visits": [],
            "drives": [],
        }
    now = time.time()
    with Store() as store:
        cases = [_case(store, row, chosen, now) for row in _rows(store)]
        recent = store.database.execute(
            "SELECT * FROM incidents WHERE level != 'low' OR saved = 1"
            " ORDER BY start DESC LIMIT ?",
            (MAX_RECENT,),
        ).fetchall()
        return shared | {
            "cases": cases,
            "repeats": _repeats(store, chosen, cases),
            "recent": [_incident(store, row, chosen, now) for row in recent],
            "visits": _visits(store, recent, cases, chosen, now),
            "drives": [
                {"id": drive["path"], "name": drive["name"]}
                for drive in incidents_export.drives()
            ],
        }


def _rows(store: Store) -> list[sqlite3.Row]:
    return store.database.execute(
        "SELECT * FROM cases ORDER BY closed IS NOT NULL, opened DESC"
    ).fetchall()


def _case(
    store: Store, row: sqlite3.Row, chosen: dict[str, Any], now: float
) -> dict[str, Any]:
    linked = store.database.execute(
        "SELECT incidents.* FROM incidents JOIN case_incidents"
        " ON incidents.id = incident WHERE case_id = ? ORDER BY start DESC",
        (row["id"],),
    ).fetchall()
    incidents = [
        _incident(store, one, chosen, now) | _profile(store, one["id"], chosen, now)
        for one in linked
    ]
    own = {store.joined_plate(plate) for one in incidents for plate in one["plates"]}
    if row["plate"]:
        own.add(store.joined_plate(row["plate"]))
    return dict(row) | {
        "suggested": _suggested(store, own, {one["id"] for one in linked}),
        "review_due": row["closed"] is None and row["review"] < now,
        "incidents": incidents,
    }


def _incident(
    store: Store, row: sqlite3.Row, chosen: dict[str, Any], now: float
) -> dict[str, Any]:
    """An incident in short, with the picture that shows most."""
    kept = {
        item["file"]: item
        for item in store.database.execute(
            "SELECT * FROM evidence WHERE incident = ? AND copied IS NOT NULL",
            (row["id"],),
        )
    }
    seen = [s for s in store.signals(row["id"], now) if s.opens]
    summary = incidents_view.summary(store, row, chosen)
    return {key: summary[key] for key in ("id", "start", "end", "title", "name")} | {
        "level": summary["level"],
        "places": summary["places"],
        "entry": next((_place(s, chosen) for s in seen if _place(s, chosen)), None),
        "vehicle": any(s.kind == "vehicle" for s in seen),
        "plates": sorted({s.data["plate"] for s in seen if s.data.get("plate")}),
        "picture": _picture(row["id"], seen, kept, chosen),
    }


def _profile(
    store: Store, incident: int, chosen: dict[str, Any], now: float
) -> dict[str, Any]:
    signals = incidents_export.placed_signals(store, incident, chosen, now)
    return {"profile": incidents_profile.rows(signals, True, now)}


def _suggested(store: Store, own: set[str], linked: set[int]) -> dict[int, str]:
    """Other incidents with a plate of this case. Only the owner can add them."""
    return {
        incident: signal.data["plate"]
        for incident, signal in store.unfamiliar_vehicles()
        if incident not in linked and store.joined_plate(signal.data["plate"]) in own
    }


def _visits(
    store: Store,
    recent: list[sqlite3.Row],
    cases: list[dict[str, Any]],
    chosen: dict[str, Any],
    now: float,
) -> list[dict[str, Any]]:
    """The newest visits that are in no case yet, each with what all sensors noticed."""
    linked = {one["id"] for case in cases for one in case["incidents"]}
    found = []
    for row in [row for row in recent if row["id"] not in linked][:MAX_VISITS]:
        signals = store.signals(row["id"], now)
        found.append(
            _incident(store, row, chosen, now)
            | _profile(store, row["id"], chosen, now)
            | {
                "saved": bool(row["saved"]),
                "start_case": incidents_profile.suggestion(signals),
                "matches": [
                    {"id": case["id"], "name": case["name"]}
                    | {"plate": case["suggested"][row["id"]]}
                    for case in cases
                    if row["id"] in case["suggested"] and not case["closed"]
                ],
            }
        )
    return found


def _place(signal: Signal, chosen: dict[str, Any]) -> str:
    if signal.camera:
        return stores.place_of(chosen, signal.camera)
    return signal.place


def _picture(
    incident: int, seen: list[Signal], kept: dict[str, Any], chosen: dict[str, Any]
) -> str | None:
    order = {"vehicle": 0, "person": 1}
    for signal in sorted(seen, key=lambda s: order.get(s.kind, 2)):
        line = incidents_view.line(signal, incident, kept, chosen)
        if line["picture"]:
            return line["picture"]
        if signal.data.get("clip"):
            return f"{line['video']}.jpg"
    return None


def _repeats(
    store: Store, chosen: dict[str, Any], cases: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Unfamiliar plates that came on more than one occasion, while the log lasts."""
    kept = {
        item["file"]: item
        for item in store.database.execute(
            "SELECT * FROM evidence WHERE copied IS NOT NULL"
        )
    }
    visits: dict[str, dict[int, Signal]] = {}
    for incident, signal in store.unfamiliar_vehicles():
        plate = plain_plate(signal.data["plate"])
        visits.setdefault(plate, {}).setdefault(incident, signal)
    watched = {store.joined_plate(c["plate"]): c["id"] for c in cases if c["plate"]}
    found = []
    for plate, by_incident in visits.items():
        signals: list[Signal] = []
        for signal in sorted(by_incident.values(), key=lambda s: s.start):
            if not signals or signal.start - signals[-1].start > VISIT_SECONDS:
                signals.append(signal)
        if len(signals) < 2:
            continue
        latest = signals[-1]
        incident = next(i for i, s in by_incident.items() if s is latest)
        looks = [latest.data.get(key) for key in ("color", "make", "model", "type")]
        found.append(
            {
                "plate": latest.data["plate"],
                "looks": " ".join(str(look) for look in looks if look),
                "trailer": latest.data.get("trailer") in ("livestock", "other"),
                "visits": [s.start for s in signals],
                "places": list(dict.fromkeys(_place(s, chosen) for s in signals)),
                "incidents": list(by_incident),
                "picture": _picture(incident, [latest], kept, chosen),
                "case": watched.get(plate),
            }
        )
    return sorted(found, key=lambda one: (-len(one["visits"]), -one["visits"][-1]))


# Changes


def act(action: str, body: dict[str, Any]) -> None:
    actions: dict[str, Callable[[Store, dict[str, Any]], None]] = {
        "open": _open,
        "save": _save,
        "link": _link,
        "unlink": _unlink,
        "close": _close,
        "review": _review,
        "delete": _delete,
    }
    if action not in actions and action != "copy":
        raise ValueError("Unknown action")
    if not (stores.FOLDER / "incidents.db").exists():
        raise ValueError("Incidents are still starting. Try again in a minute")
    with Store() as store:
        if action == "copy":  # can take minutes, and must not hold up new incidents
            _copy(store, body)
            return
        with store.changing():
            actions[action](store, body)
        if action in ("open", "save", "close", "delete"):
            store.rate_all(time.time())  # its plate may count now, or no longer


def _texts(body: dict[str, Any]) -> dict[str, str]:
    values = {}
    for key, longest in TEXTS.items():
        value = body.get(key, "")
        if not isinstance(value, str) or len(value) > longest:
            raise ValueError(f"Keep each entry short, up to {longest} characters here")
        values[key] = value.strip()
    if not values["name"]:
        raise ValueError("Give the case a short name")
    if values["plate"] and not re.search(r"[A-Za-z0-9]", values["plate"]):
        raise ValueError("Enter the plate as letters and numbers")
    values["plate"] = values["plate"].upper()
    return values


def _review_time(body: dict[str, Any]) -> float:
    try:
        day = datetime.date.fromisoformat(str(body.get("review")))
    except ValueError:
        raise ValueError("Choose a day to look at this case again") from None
    moment = datetime.datetime.combine(day, datetime.time(12)).timestamp()
    if moment < time.time():
        raise ValueError("Choose a day that has not passed yet")
    return moment


def _open(store: Store, body: dict[str, Any]) -> None:
    kind = body.get("kind")
    if kind not in KINDS:
        raise ValueError("Choose what the case is about")
    values = _texts(body) | {"kind": kind, "opened": time.time()}
    values["review"] = time.time() + REVIEW_DAYS * 86400
    names = ", ".join(values)
    marks = ", ".join("?" * len(values))
    case = store.database.execute(
        f"INSERT INTO cases ({names}) VALUES ({marks})", tuple(values.values())
    ).lastrowid
    incidents = body.get("incidents", [])
    if not isinstance(incidents, list):
        raise ValueError("Choose the incidents again")
    for incident in incidents:
        _add(store, case, incident)


def _change(store: Store, body: dict[str, Any], change: str, *values: Any) -> None:
    done = store.database.execute(
        f"UPDATE cases SET {change} WHERE id = ?", (*values, body.get("id"))
    )
    if not done.rowcount:
        raise ValueError("That case has been deleted")


def _save(store: Store, body: dict[str, Any]) -> None:
    values = _texts(body) | {"review": _review_time(body)}
    change = ", ".join(f"{name} = ?" for name in values)
    _change(store, body, change, *values.values())


def _close(store: Store, body: dict[str, Any]) -> None:
    closed = time.time() if body.get("closed") is True else None
    _change(store, body, "closed = ?", closed)


def _review(store: Store, body: dict[str, Any]) -> None:
    _change(store, body, "review = ?", time.time() + REVIEW_DAYS * 86400)


def _add(store: Store, case: Any, incident: Any) -> None:
    row = store.incident(incident)
    if row is None:
        raise ValueError("That incident has been deleted, or joined to another one")
    # Its pictures and clips have to stay for as long as the case needs them.
    store.database.execute(
        "INSERT OR IGNORE INTO case_incidents VALUES (?, ?, ?)",
        (case, incident, not row["saved"]),
    )
    store.database.execute("UPDATE incidents SET saved = 1 WHERE id = ?", (incident,))


def _link(store: Store, body: dict[str, Any]) -> None:
    _change(store, body, "closed = closed")  # only to check that it exists
    _add(store, body.get("id"), body.get("incident"))


def _unlink(store: Store, body: dict[str, Any]) -> None:
    _drop(store, body.get("id"), body.get("incident"))


def _drop(store: Store, case: Any, incident: Any) -> None:
    """Take an incident out. If only cases kept it, its files go after the last one."""
    row = store.database.execute(
        "DELETE FROM case_incidents WHERE case_id = ? AND incident = ?"
        " RETURNING kept_by_case",
        (case, incident),
    ).fetchone()
    if row is None or not row["kept_by_case"]:
        return
    others = store.database.execute(
        "UPDATE case_incidents SET kept_by_case = 1 WHERE incident = ?", (incident,)
    )
    if not others.rowcount:
        store.database.execute(
            "UPDATE incidents SET saved = 0 WHERE id = ?", (incident,)
        )


def _delete(store: Store, body: dict[str, Any]) -> None:
    linked = store.database.execute(
        "SELECT incident FROM case_incidents WHERE case_id = ?", (body.get("id"),)
    ).fetchall()
    for row in linked:
        _drop(store, body.get("id"), row["incident"])
    store.database.execute("DELETE FROM cases WHERE id = ?", (body.get("id"),))


def _copy(store: Store, body: dict[str, Any]) -> None:
    row = store.database.execute(
        "SELECT * FROM cases WHERE id = ?", (body.get("id"),)
    ).fetchone()
    if row is None:
        raise ValueError("That case has been deleted")
    linked = store.database.execute(
        "SELECT incidents.* FROM incidents JOIN case_incidents"
        " ON incidents.id = incident WHERE case_id = ? ORDER BY start",
        (row["id"],),
    ).fetchall()
    incidents_export.copy_case(
        store, row, linked, str(body.get("drive")), body.get("names") is True
    )
