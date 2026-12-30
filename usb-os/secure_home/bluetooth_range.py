"""Turns signal strength into a rough distance.

Without a walk test, only three bands are given. A walk test measures a phone at
known distances from one sensor, which allows a range in feet for that sensor.
"""

import math
from dataclasses import dataclass

NEAR_DBM = -65
MEDIUM_DBM = -78
NEAR_FEET = 15
MEDIUM_FEET = 50
MIN_POINTS = 3
DEVICE_SPREAD_DB = 6  # phones differ, and pockets and bodies block signal


@dataclass(frozen=True)
class Fit:
    """rssi = at_one_foot - slope * log10(feet)"""

    at_one_foot: float
    slope: float
    spread: float
    farthest: float

    def feet(self, rssi: float) -> float:
        return 10 ** ((self.at_one_foot - rssi) / self.slope)


# What the three bands assume, for a sensor that wasn't walked. Phones, walls and pockets
# move a signal by 10 dB easily, which makes the distance 2.5 times larger or smaller.
TYPICAL = Fit(at_one_foot=-35.7, slope=24.9, spread=10, farthest=150)
CLOSEST_FEET = 3


def estimate(rssi: float, fitted: Fit = TYPICAL) -> dict[str, int]:
    """The likely distance in feet, and the range that it could really be."""
    limit = fitted.farthest * 2  # don't guess far past what is known

    def rounded(level: float) -> int:
        feet = min(limit, max(CLOSEST_FEET, fitted.feet(level)))
        return round(feet) if feet < 10 else _tidy(feet)

    return {
        "likely": rounded(rssi),
        "low": rounded(rssi + fitted.spread),
        "high": rounded(rssi - fitted.spread),
        "limit": round(limit),
    }


def fit(points: list[tuple[float, float]]) -> Fit | None:
    """Fit (feet, dBm) points, or None if they can't give a distance."""
    if len(points) < MIN_POINTS:
        return None
    x = [math.log10(feet) for feet, _ in points]
    y = [rssi for _, rssi in points]
    if max(x) - min(x) < math.log10(3):  # too close together to compare
        return None
    x_mean, y_mean = sum(x) / len(x), sum(y) / len(y)
    slope = -sum((a - x_mean) * (b - y_mean) for a, b in zip(x, y, strict=True))
    slope /= sum((a - x_mean) ** 2 for a in x)
    if not 10 <= slope <= 60:  # real signals fade within these limits
        return None
    start = y_mean + slope * x_mean
    errors = [b - (start - slope * a) for a, b in zip(x, y, strict=True)]
    noise = sum(e * e for e in errors) / len(errors)
    spread = math.sqrt(DEVICE_SPREAD_DB**2 + noise)
    return Fit(start, slope, spread, max(feet for feet, _ in points))


def distance(rssi: int | None, fitted: Fit | None = None) -> str | None:
    """near, medium or far. Every sensor uses the same three words."""
    if rssi is None:
        return None
    if fitted:
        feet = fitted.feet(rssi)
        if feet <= NEAR_FEET:
            return "near"
        return "medium" if feet <= MEDIUM_FEET else "far"
    if rssi >= NEAR_DBM:
        return "near"
    return "medium" if rssi >= MEDIUM_DBM else "far"


def _tidy(feet: float) -> int:
    step = 5 if feet < 50 else 10 if feet < 100 else 50
    return max(5, round(feet / step) * step)


def feet_text(rssi: int | None, fitted: Fit | None) -> str | None:
    """A range in feet such as "15 to 60 ft", once a sensor has been walked."""
    if rssi is None or fitted is None:
        return None
    low = _tidy(fitted.feet(rssi + fitted.spread))
    high = _tidy(fitted.feet(rssi - fitted.spread))
    limit = _tidy(fitted.farthest * 2)  # don't guess far past what was measured
    if low >= limit:
        return f"over {limit} ft"
    if high > limit:
        return f"over {low} ft"
    return f"up to {high} ft" if low <= 5 else f"{low} to {high} ft"
