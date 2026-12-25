"""Helpers for the vehicle log."""

import logging
import re

import cv2
import numpy as np
from rapidfuzz.distance import Levenshtein

logger = logging.getLogger(__name__)

# How far a pixel's color may be from the frame's overall tint, and the share of
# pixels that may exceed it, for the frame to count as infrared. The allowance
# covers a colored timestamp or logo that the camera draws on the image.
INFRARED_MAX_COLOR_OFFSET = 8
INFRARED_MAX_COLORED_SHARE = 0.02


def is_infrared(frame: np.ndarray) -> bool:
    """Return whether a BGR frame has no real color, as in infrared night vision."""
    small = cv2.resize(frame, (160, 90), interpolation=cv2.INTER_AREA)
    chroma = cv2.cvtColor(small, cv2.COLOR_BGR2YCrCb)[:, :, 1:].astype(np.int16)

    # some cameras give infrared images an even tint, so compare with the median
    offset = np.abs(chroma - np.median(chroma, axis=(0, 1))).max(axis=2)
    return bool(
        np.mean(offset > INFRARED_MAX_COLOR_OFFSET) < INFRARED_MAX_COLORED_SHARE
    )


def _distance(one: str, other: str) -> int:
    """Count the characters that differ between two plates."""
    return Levenshtein.distance(*(re.sub(r"[ -]", "", p) for p in (one, other)))


def match_known_plate(
    plate: str, known_plates: dict[str, list[str]] | None, match_distance: int
) -> str | None:
    """Return the name for a plate, using the same rules as plate recognition.

    Spaces and dashes don't count as a difference, because they are not always read.
    """
    for name, patterns in (known_plates or {}).items():
        for pattern in patterns:
            try:
                if re.fullmatch(pattern, plate):
                    return name
            except re.error:
                logger.error("Invalid regex in known plates for %s", name)

            if _distance(pattern, plate) <= match_distance:
                return name

    return None
