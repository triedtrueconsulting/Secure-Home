"""One case file for each visit: what all sensors noticed together, in a few lines.

It is worked out from the signals of one incident each time it is shown, so it is
deleted with them. People the owner enrolled are named. Everyone else stays unknown:
their pictures, vehicle and nearby signals are only listed for this visit, and
nothing here is compared with another one.
"""

import time
from collections.abc import Callable
from typing import Any

from .incidents_score import Signal, most_at_once
from .incidents_store import plain_plate

NEAREST = ("near", "medium", "far")
CLOSEST = {"near": "close by", "medium": "a medium distance away", "far": "far away"}
HOW = {
    "person": "face or name on camera",
    "vehicle": "vehicle on camera",
    "device": "phone or tag nearby",
}
MAX_LISTED = 5


def rows(signals: list[Signal], names: bool, now: float) -> list[dict[str, str]]:
    """The case file as headings with a text, leaving out what nobody noticed.

    Args:
        signals: Everything in the incident, with the place of each filled in
        names: Whether to name the people and vehicles the owner knows
        now: The time, for what is still going on
    """
    signals = sorted(signals, key=lambda s: s.start)
    parts: dict[str, Callable[[], str]] = {
        "People": lambda: _people(signals, now),
        "Vehicles": lambda: _vehicles(signals),
        "Phones and devices": lambda: _devices(signals, now),
        "Known to you": lambda: _known(signals, names),
        "Descriptions": lambda: _descriptions(signals),
        "Other signs": lambda: _other(signals),
        "Order of places": lambda: _route(signals),
    }
    found = ((what, text()) for what, text in parts.items())
    return [{"what": what, "text": text} for what, text in found if text]


def _unknown(signals: list[Signal], kind: str) -> list[Signal]:
    return [s for s in signals if s.kind == kind and not s.known]


def clock(moment: float) -> str:
    return time.strftime("%I:%M %p", time.localtime(moment)).lstrip("0")


def _between(signals: list[Signal], now: float) -> str:
    first = clock(min(s.start for s in signals))
    if any(s.end is None for s in signals):
        return f"from {first}, still going on"
    last = clock(max(s.end or now for s in signals))
    return f"at {first}" if first == last else f"from {first} to {last}"


def _places(signals: list[Signal]) -> str:
    places = list(dict.fromkeys(s.place for s in signals if s.place))
    return f" at {' and '.join(places)}" if places else ""


def _people(signals: list[Signal], now: float) -> str:
    people = _unknown(signals, "person")
    if not people:
        return ""
    most = most_at_once(people, now)
    who = "Unknown person" if most < 2 else f"At least {most} unknown people"
    text = f"{who}{_places(people)}, {_between(people, now)}."
    if most < 2 and len(people) > 1:
        text += (
            f" Seen {len(people)} times, which can be one person or different people."
        )
    return text


def _vehicles(signals: list[Signal]) -> str:
    by_plate: dict[str, list[Signal]] = {}
    unread = []
    for signal in _unknown(signals, "vehicle"):
        if plate := signal.data.get("plate"):
            by_plate.setdefault(plain_plate(plate), []).append(signal)
        else:
            unread.append(signal)
    lines = []
    for seen in by_plate.values():
        plate = seen[0].data["plate"]
        lines.append(f"{looks(seen) or 'Vehicle'}, plate {plate},{_places(seen)}")
    if unread:
        count = f" (seen {len(unread)} times)" if len(unread) > 1 else ""
        what = looks(unread) if len(unread) == 1 else ""
        lines.append(f"{what or 'Vehicle'}, plate not read,{_places(unread)}{count}")
    return " ".join(f"{line.rstrip(',')}." for line in lines)


def looks(seen: list[Signal]) -> str:
    """The most frequent answer for each detail. One bad night picture can be wrong."""
    words = []
    for key in ("color", "make", "model", "type"):
        answers = [str(s.data[key]) for s in seen if s.data.get(key)]
        if answers:
            words.append(max(answers, key=answers.count).replace("_", " "))
    text = " ".join(words)
    trailers = {s.data.get("trailer") for s in seen}
    if "livestock" in trailers:
        text = f"{text or 'vehicle'} with a livestock trailer"
    elif "other" in trailers:
        text = f"{text or 'vehicle'} with a trailer"
    return text[:1].upper() + text[1:]


def _devices(signals: list[Signal], now: float) -> str:
    devices = _unknown(signals, "device")
    if not devices:
        return ""
    count = max(s.data.get("count") or 1 for s in devices)
    sensors = {"wifi": "Wi-Fi", "bluetooth": "Bluetooth"}
    by = " and ".join(name for key, name in sensors.items() if _has(devices, key))
    text = f"Unknown signals heard by {by or 'a sensor'}, {_between(devices, now)}"
    heard = {s.data.get("distance") for s in devices}
    if nearest := next((d for d in NEAREST if d in heard), None):
        text += f". The strongest was {CLOSEST[nearest]}"
    if count > 1:
        text += f". Up to {count} signals, but one phone can count as several"
    text += "."
    seen = _unknown(signals, "person") + _unknown(signals, "vehicle")
    if any(_together(device, one, now) for device in devices for one in seen):
        text += (
            " Heard while a camera saw someone or a vehicle."
            " That doesn't prove it was theirs."
        )
    notes = [note for s in devices for note in s.data.get("notes") or []]
    for note in list(dict.fromkeys(notes))[:MAX_LISTED]:
        text += f" {note.rstrip('.')}."
    return text


def _has(signals: list[Signal], source: str) -> bool:
    return any(s.source == source for s in signals)


def _together(one: Signal, other: Signal, now: float) -> bool:
    first_end = now if one.end is None else one.end
    other_end = now if other.end is None else other.end
    return one.start <= other_end and other.start <= first_end


def _known(signals: list[Signal], names: bool) -> str:
    """Everyone the owner enrolled, with each way in which they were recognized."""
    found: dict[str, list[str]] = {}
    for signal in signals:
        if signal.known and signal.kind in HOW:
            found.setdefault(signal.known, []).append(HOW[signal.kind])
        for name in signal.data.get("enrolled") or []:
            found.setdefault(name, []).append(HOW["device"])
    if not names:
        if not found:
            return ""
        return f"{len(found)} known to the owner {'was' if len(found) == 1 else 'were'} there too."
    return " ".join(
        f"{name}: {' and '.join(dict.fromkeys(ways))}." for name, ways in found.items()
    )


def _descriptions(signals: list[Signal]) -> str:
    """What an optional picture-describing model wrote about somebody unknown."""
    seen = _unknown(signals, "person") + _unknown(signals, "vehicle")
    texts = [s.data["description"] for s in seen if s.data.get("description")]
    if not texts:
        return ""
    listed = " ".join(dict.fromkeys(texts[:MAX_LISTED]))
    return f"{listed} (Written by software from the pictures. It can be wrong.)"


def _other(signals: list[Signal]) -> str:
    told = []
    for signal in signals:
        if signal.kind == "equipment":
            change = "went quiet" if signal.data.get("what") == "missing" else "moved"
            told.append(f"{signal.data.get('name') or 'Equipment'} {change}")
        elif signal.kind == "radio" or (signal.kind == "offline" and signal.camera):
            told.append(signal.data.get("title") or "A camera went quiet")
    if not told and not any(
        s.opens and s.kind in ("person", "vehicle", "device") for s in signals
    ):
        moved = _unknown(signals, "motion")
        told = [f"Movement{_places(moved)}, nobody recognized in it"] if moved else []
    return " ".join(f"{one.rstrip('.')}." for one in dict.fromkeys(told))


def _route(signals: list[Signal]) -> str:
    """Where cameras noticed something, in order. Devices have no exact place."""
    order: list[str] = []
    for signal in signals:
        if signal.opens and signal.camera and signal.place:
            if not order or order[-1] != signal.place:
                order.append(signal.place)
    return f"{', then '.join(order)}." if len(order) > 1 else ""


def suggestion(signals: list[Signal]) -> dict[str, Any]:
    """What a new case about this visit can start with. The owner still checks it."""
    read = [s for s in _unknown(signals, "vehicle") if s.data.get("plate")]
    if not read:
        vehicle = _unknown(signals, "vehicle") and not _unknown(signals, "person")
        return {"kind": "vehicle" if vehicle else "person", "plate": "", "look": ""}
    first = read[0].data["plate"]
    same = [s for s in read if plain_plate(s.data["plate"]) == plain_plate(first)]
    return {"kind": "vehicle", "plate": first, "look": looks(same)}
