"""Finds people, vehicles and animals in the pictures of a clip, and follows them."""

from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np
from frigate.detectors.detection_runners import BaseModelRunner

SIZE = 416
SURE = 0.4
OVERLAP = 0.45
# Numbers in the COCO data set, and Frigate's names
LABELS = {
    0: "person",
    2: "car",
    3: "motorcycle",
    5: "car",  # a bus or truck. Large pickups are often called one.
    7: "car",
    16: "dog",
    17: "horse",
    18: "sheep",
    19: "cow",
}
VEHICLES = {"car", "motorcycle"}

Box = tuple[int, int, int, int]


@dataclass
class Found:
    label: str
    score: float
    box: Box


class Finder:
    """YOLOX-Tiny. Small, because plates and faces are only readable up close anyway."""

    def __init__(self, model: Path) -> None:
        self._runner = BaseModelRunner(str(model))
        self._input = self._runner.get_input_names()[0]
        places, strides = [], []
        for stride in (8, 16, 32):
            count = SIZE // stride
            x, y = np.meshgrid(np.arange(count), np.arange(count))
            places.append(np.stack([x, y], 2).reshape(-1, 2))
            strides.append(np.full((count * count, 1), stride))
        self._places, self._strides = np.concatenate(places), np.concatenate(strides)

    def find(self, picture: np.ndarray) -> list[Found]:
        height, width = picture.shape[:2]
        scale = SIZE / max(height, width)
        small = cv2.resize(
            picture,
            (round(width * scale), round(height * scale)),
            interpolation=cv2.INTER_AREA,
        )
        square = np.full((SIZE, SIZE, 3), 114, np.uint8)
        square[: small.shape[0], : small.shape[1]] = small
        data = square.transpose(2, 0, 1)[np.newaxis].astype(np.float32)
        found = self._runner.run({self._input: data})[0][0]
        scores = found[:, 4:5] * found[:, 5:]
        kinds = scores.argmax(1)
        best = scores.max(1)
        keep = (best >= SURE) & np.isin(kinds, list(LABELS))
        if not keep.any():
            return []
        kinds, best = kinds[keep], best[keep]
        center = (found[keep, :2] + self._places[keep]) * self._strides[keep]
        size = np.exp(found[keep, 2:4]) * self._strides[keep]
        corner = (center - size / 2) / scale
        size /= scale
        boxes = np.hstack([corner, size])
        vehicles = np.array([LABELS[kind] in VEHICLES for kind in kinds])
        results = []
        # A car that is also called a truck is still one vehicle.
        for group in (vehicles, ~vehicles):
            chosen = np.flatnonzero(group)
            kept = cv2.dnn.NMSBoxes(
                boxes[chosen].tolist(), best[chosen].tolist(), SURE, OVERLAP
            )
            for one in chosen[np.array(kept, dtype=int).reshape(-1)]:
                left, top, wide, high = boxes[one]
                results.append(
                    Found(
                        LABELS[int(kinds[one])],
                        float(best[one]),
                        (
                            max(0, int(left)),
                            max(0, int(top)),
                            min(width, int(left + wide)),
                            min(height, int(top + high)),
                        ),
                    )
                )
        return results


def overlap(one: Box, other: Box) -> float:
    wide = min(one[2], other[2]) - max(one[0], other[0])
    high = min(one[3], other[3]) - max(one[1], other[1])
    if wide <= 0 or high <= 0:
        return 0.0
    both = wide * high
    return both / (size_of(one) + size_of(other) - both)


def size_of(box: Box) -> int:
    return (box[2] - box[0]) * (box[3] - box[1])


@dataclass(eq=False)
class Track:
    """One person, vehicle or animal while it is in the clip."""

    number: int
    label: str
    first: float
    last: float
    box: Box
    first_box: Box
    step: tuple[float, float] = (0.0, 0.0)
    looks: int = 1
    score: float = 0.0
    moved: bool = False
    labels: dict[str, float] = field(default_factory=dict)


class Follower:
    """Connects what is found in one picture with what was there before.

    There are only a few pictures a second, so a fast car may not overlap with itself.
    That is why the distance counts, from where it should be by now.
    """

    FORGET_SECONDS = 3.0

    def __init__(self) -> None:
        self.tracks: list[Track] = []

    def follow(self, found: list[Found], moment: float) -> list[tuple[Track, Found]]:
        here = [t for t in self.tracks if moment - t.last <= self.FORGET_SECONDS]
        pairs = []
        for track in here:
            for number, one in enumerate(found):
                if (track.label in VEHICLES) != (one.label in VEHICLES):
                    continue
                if track.label not in VEHICLES and track.label != one.label:
                    continue
                pairs.append((self._distance(track, one.box), track, number))
        pairs.sort(key=lambda pair: pair[0])
        matched: dict[int, Track] = {}
        for distance, track, number in pairs:
            if distance > 1:
                break
            if number not in matched and track not in matched.values():
                matched[number] = track
        result = []
        for number, one in enumerate(found):
            track = matched.get(number)
            if track is None:
                track = Track(
                    len(self.tracks), one.label, moment, moment, one.box, one.box
                )
                self.tracks.append(track)
            else:
                self._note(track, one, moment)
            track.score = max(track.score, one.score)
            track.labels[one.label] = track.labels.get(one.label, 0) + one.score
            track.label = max(track.labels, key=track.labels.__getitem__)
            result.append((track, one))
        return result

    @staticmethod
    def _distance(track: Track, box: Box) -> float:
        """Below 1 it can be the same one."""
        if overlap(track.box, box) > 0.3:
            return 0.0
        size = max(box[2] - box[0], box[3] - box[1], 1)
        was = max(track.box[2] - track.box[0], track.box[3] - track.box[1], 1)
        if not 0.5 < size / was < 2:
            return 2.0
        away = [
            abs((box[i] + box[i + 2]) - (track.box[i] + track.box[i + 2])) / 2
            for i in (0, 1)
        ]
        ahead = [
            abs(
                (box[i] + box[i + 2]) / 2
                - (track.box[i] + track.box[i + 2]) / 2
                - track.step[i]
            )
            for i in (0, 1)
        ]
        return 0.01 + min(max(away), max(ahead)) / size

    @staticmethod
    def _note(track: Track, one: Found, moment: float) -> None:
        track.step = tuple(
            (one.box[i] + one.box[i + 2] - track.box[i] - track.box[i + 2]) / 2
            for i in (0, 1)
        )
        track.box, track.last = one.box, moment
        track.looks += 1
        if overlap(track.first_box, one.box) < 0.7:
            track.moved = True
