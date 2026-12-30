"""How a visit is scored. Fixed rules with points, so every score can be explained.

The score rates the situation: what was noticed, when, where, and how much of it
came together. It never looks at who somebody is or what they look like. A high
score means "check the cameras now", not that anyone has done something wrong.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

# Things this far apart in time still belong to the same moment.
MOMENT_SECONDS = 15 * 60
# Only the first part of a long stay says when it began. A parked truck or a phone
# left in a shed would otherwise join everything that happens that day.
REACH_SECONDS = 30 * 60
GROUP = 3

HIGH = 60
CHECK = 35

POINTS = {
    "person": 25,
    "group": 10,
    "unfamiliar_vehicle": 15,
    "unread_vehicle": 10,
    "case_vehicle": 45,
    "repeat_vehicle": 20,
    "livestock_trailer": 15,
    "other_trailer": 10,
    "device": 10,
    "closer": 10,
    "unusual": 5,
    "motion": 10,
    "equipment": 10,
    "attack": 30,
    "wifi_trouble": 15,
    "camera_quiet": 10,
    "night": 25,
    "guarded": 20,
    "two_kinds": 10,
    "three_kinds": 20,
    "known": -15,
}

# Shown on the page, so the owner can see the rules without reading this file.
RULES = [
    ("An unknown person on camera", POINTS["person"]),
    (f"{GROUP} or more people on one camera at once", POINTS["group"]),
    ("A vehicle with an unfamiliar plate", POINTS["unfamiliar_vehicle"]),
    ("A vehicle whose plate could not be read", POINTS["unread_vehicle"]),
    ("Its plate is in one of your open cases", POINTS["case_vehicle"]),
    ("Its unfamiliar plate was here before", POINTS["repeat_vehicle"]),
    ("It pulls a livestock trailer", POINTS["livestock_trailer"]),
    ("It pulls another trailer", POINTS["other_trailer"]),
    ("An unknown phone or device nearby", POINTS["device"]),
    ("The unknown device came closer", POINTS["closer"]),
    ("More unknown devices than usual at that hour", POINTS["unusual"]),
    ("Movement on camera, with nobody recognized in it", POINTS["motion"]),
    ("Tracked equipment that went quiet or moved", POINTS["equipment"]),
    ("Forged or flooding Wi-Fi signals", POINTS["attack"]),
    ("The camera Wi-Fi was blocked or copied", POINTS["wifi_trouble"]),
    ("A camera went quiet while something else happened", POINTS["camera_quiet"]),
    ("At night", POINTS["night"]),
    ("A place you marked as valuable", POINTS["guarded"]),
    ("Two kinds of signal within 15 minutes", POINTS["two_kinds"]),
    ("Three kinds of signal within 15 minutes", POINTS["three_kinds"]),
    ("Someone or something you know was there too", POINTS["known"]),
]


@dataclass
class Signal:
    """One thing one sensor noticed, in the same form for every sensor."""

    key: str
    source: str  # camera, tapo, wifi or bluetooth
    # person, vehicle, device, motion, equipment or radio (someone interfering with
    # the Wi-Fi) can start an incident. animal, offline and marker cannot.
    kind: str
    start: float
    end: float | None = None  # None while it is still going on
    camera: str | None = None
    place: str = ""
    known: str | None = None  # name of an enrolled person or listed vehicle
    # The start as the sensor gave it, and why it was changed
    reported_start: float | None = None
    correction: str | None = None
    data: dict[str, Any] = field(default_factory=dict)

    @property
    def opens(self) -> bool:
        """Whether this can start an incident. The rest is only shown beside one."""
        return not self.known and self.kind in (
            "person",
            "vehicle",
            "device",
            "motion",
            "equipment",
            "radio",
        )

    def reach(self, now: float) -> float:
        end = now if self.end is None else self.end
        return max(self.start, min(end, self.start + REACH_SECONDS))


@dataclass
class Reason:
    points: int
    text: str
    signals: list[str]


@dataclass
class Score:
    points: int
    reasons: list[Reason]
    night: bool = False

    @property
    def level(self) -> str:
        if self.points >= HIGH:
            return "high"
        return "check" if self.points >= CHECK else "low"


def score(
    signals: list[Signal],
    is_night: Callable[[float], bool],
    guarded: set[str],
    now: float,
) -> Score:
    """Score every moment of an incident and return the most serious one.

    A moment is what happened within 15 minutes of one signal. This way a quiet
    afternoon in the same incident neither adds to a night visit nor hides it.
    """
    best = Score(0, [])
    for anchor in signals:
        if not anchor.opens:
            continue
        first, last = anchor.start - MOMENT_SECONDS, anchor.start + MOMENT_SECONDS
        moment = [
            s
            for s in signals
            if s.start <= last and (s.reach(now) if s.opens else s.end or now) >= first
        ]
        found = _score_moment(moment, is_night(anchor.start), guarded, now)
        if found.points > best.points or not best.reasons:
            best = found
    return best


def _score_moment(
    moment: list[Signal], night: bool, guarded: set[str], now: float
) -> Score:
    reasons: list[Reason] = []

    def add(name: str, text: str, because: list[Signal]) -> None:
        reasons.append(Reason(POINTS[name], text, [s.key for s in because]))

    opening = [s for s in moment if s.opens]
    of_kind = {
        kind: [s for s in opening if s.kind == kind]
        for kind in ("person", "vehicle", "device", "motion", "equipment", "radio")
    }
    people, vehicles, devices = (of_kind[k] for k in ("person", "vehicle", "device"))

    if people:
        add("person", "Unknown person on camera", people)
        if (together := most_at_once(people, now)) >= GROUP:
            add("group", f"{together} people on one camera at once", people)
    if vehicles:
        unfamiliar = [v for v in vehicles if v.data.get("plate")]
        if unfamiliar:
            add("unfamiliar_vehicle", "Vehicle with an unfamiliar plate", unfamiliar)
        else:
            add("unread_vehicle", "Vehicle, plate not read", vehicles)
        in_case = [v for v in vehicles if v.data.get("case")]
        repeat = [v for v in vehicles if v.data.get("repeat")]
        if in_case:
            name = in_case[0].data["case"]
            add("case_vehicle", f"Its plate is in your case {name}", in_case)
        elif repeat:
            add("repeat_vehicle", "This unfamiliar plate was here before", repeat)
        livestock = [v for v in vehicles if v.data.get("trailer") == "livestock"]
        other = [v for v in vehicles if v.data.get("trailer") == "other"]
        if livestock:
            add("livestock_trailer", "Pulling a livestock trailer", livestock)
        elif other:
            add("other_trailer", "Pulling a trailer", other)
    if devices:
        # Counted once: one phone can be heard by both sensors, and as several signals.
        add("device", "Unknown phone or device nearby", devices)
        if closer := [d for d in devices if d.data.get("closer")]:
            add("closer", "The unknown device came closer", closer)
        if unusual := [d for d in devices if d.data.get("unusual")]:
            add("unusual", "More unknown devices than usual at that hour", unusual)
    # Movement says nothing new once a person or vehicle has been recognized.
    motion = [] if people or vehicles else of_kind["motion"]
    if motion:
        add("motion", "Movement on camera, not yet checked", motion)
    if of_kind["equipment"]:
        add("equipment", "Equipment went quiet or moved", of_kind["equipment"])
    radio = of_kind["radio"]
    attacks = [s for s in radio if s.data.get("what") == "attack"]
    if attacks:
        add("attack", "Forged or flooding Wi-Fi signals", attacks)
    elif radio:
        add("wifi_trouble", "The camera Wi-Fi was blocked or copied", radio)
    quiet = [s for s in moment if s.kind == "offline" and s.camera]
    if quiet and opening:
        add("camera_quiet", "A camera went quiet at the same time", quiet)

    kinds = [group for group in (people, vehicles, devices, motion, radio) if group]
    # Movement by itself is mostly animals, wind and rain. It gets no extra points
    # until another sensor agrees, or every pen would raise an alarm every night.
    if opening and kinds != [motion]:
        if night:
            add("night", "At night", opening)
        kept = [s for s in opening if s.place in guarded]
        if kept:
            places = " and ".join(sorted({s.place for s in kept}))
            add("guarded", f"You marked {places} as valuable", kept)
        if len(kinds) >= 3:
            add("three_kinds", "Three kinds of signal together", sum(kinds, []))
        elif len(kinds) == 2:
            add("two_kinds", "Two kinds of signal together", sum(kinds, []))
        familiar = [s for s in moment if s.known or s.data.get("enrolled")]
        if familiar:
            names = sorted(
                {s.known for s in familiar if s.known}
                | {name for s in familiar for name in s.data.get("enrolled", [])}
            )
            who = (
                f"{' and '.join(names)} was there too"
                if len(names) == 1
                else (f"{', '.join(names)} were there too")
            )
            keys = [s.key for s in familiar]
            if night and kept:
                # A worker's tag or truck must not be able to hide a visit to the pen.
                note = f"{who}. No points off at night at a place you marked"
                reasons.append(Reason(0, note, keys))
            else:
                reasons.append(Reason(POINTS["known"], who, keys))

    total = sum(reason.points for reason in reasons)
    return Score(max(0, min(100, total)), reasons, night)


def most_at_once(people: list[Signal], now: float) -> int:
    """The most people one camera followed at the same moment.

    Frigate starts over when it loses sight of someone, so adding up everyone
    would count the same person several times.
    """
    most = 0
    for person in people:
        most = max(
            most,
            sum(
                other.camera == person.camera
                and other.start <= person.start
                and (now if other.end is None else other.end) >= person.start
                for other in people
            ),
        )
    return most


def title(signals: list[Signal]) -> str:
    """What was noticed, in a few words, such as "Unknown person and vehicle"."""
    kinds = {s.kind for s in signals if s.opens}
    names = [
        word
        for kind, word in (
            ("person", "person"),
            ("vehicle", "vehicle"),
            ("device", "device"),
        )
        if kind in kinds
    ]
    if names:
        listed = (
            names[0]
            if len(names) == 1
            else (f"{', '.join(names[:-1])} and {names[-1]}")
        )
        return f"Unknown {listed}"
    if "radio" in kinds:
        return "Wi-Fi interference"
    return "Equipment went quiet or moved" if "equipment" in kinds else "Movement"
