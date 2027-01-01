"""Reads the plates and faces in the clips that this TrueNAS recorded.

Started by command/reader.py in a container of its own, with the lowest priority, a limit
of its own for memory, and clips that it can only read. So it may be slow or fail without
the cameras, the recordings or the alerts noticing. It takes one finished clip at a time,
the newest first, and writes what it found into files. The camera program picks them up
there (usb-os/secure_home/clip_reads.py), as if they came from Frigate.

The reading itself is Frigate's own code. Nobody is looked up anywhere: a name only comes
from the photos that the owner added on the PC, and everyone else stays unknown.
"""

import hashlib
import json
import logging
import os
import re
import sys
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

HERE = Path(__file__).parent
CLIPS = Path("/srv/secure-home/clips")
READS = Path("/reads")
KNOWN = Path("/known")
MODELS = Path("/code/models")

LOOK_SECONDS = 5
# A tool for the page to see that this still runs
TELL_SECONDS = 30
PICTURES_PER_SECOND = 3
# Older ones would keep newer ones waiting, for something nobody asks about any more.
OLDEST_SECONDS = 2 * 86400
KEEP_SECONDS = 30 * 86400
PARKED_SECONDS = 12 * 3600
PARKED_OVERLAP = 0.85
MOST_TRIES = 2
MIN_LOOKS = 2
MIN_SCORE = 0.5
MAX_EVENTS = 20
# A vehicle whose plate never shows is not searched for it forever.
MAX_PLATE_TRIES = 30
# A plate or face in something smaller than this is too small to read.
MIN_WIDTH = {"person": 60, "car": 120, "motorcycle": 60}
CLIP = re.compile(r"(\d{9,11})-(\d{9,11})(?:[+-]\d+)?")
PICTURE_HEIGHT = 480

logger = logging.getLogger("reader")


def write(path: Path, data: bytes) -> None:
    temporary = path.with_name(path.name + ".part")
    temporary.write_bytes(data)
    temporary.replace(path)


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def tell(state: str, **more: Any) -> None:
    told = {"state": state, "at": time.time()} | more
    write(READS / "state.json", json.dumps(told).encode())


def get_models() -> None:
    """Each one once, and only if it is exactly the one that was tested."""
    for name, model in json.loads((HERE / "models.json").read_text()).items():
        path = MODELS / name
        if path.exists():
            continue
        logger.info("Downloading %s", name)
        path.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(model["url"], timeout=60) as answer:
            data = answer.read(100_000_000)
        if hashlib.sha256(data).hexdigest() != model["sha256"]:
            raise ValueError(f"{name} is not the one that belongs to this app")
        write(path, data)


class Answers:
    """Takes what Frigate's code would send to its other programs."""

    def __init__(self) -> None:
        self.names: dict[str, tuple[str, float]] = {}
        self.plates: dict[str, tuple[str, float]] = {}

    def publish(self, data: tuple, kind: str) -> None:
        if kind == "sub_label":
            self.names[data[0]] = data[1:]
        elif kind == "attribute" and data[1] == "recognized_license_plate":
            self.plates[data[0]] = data[2:]

    def send_data(self, *_: Any) -> None: ...


class Reader:
    def __init__(self) -> None:
        import frigate.const

        frigate.const.MODEL_CACHE_DIR = str(MODELS)
        frigate.const.FACE_DIR = str(KNOWN / "faces")
        import cv2
        from find import Finder
        from frigate.config.classification import PlateReaderEnum
        from frigate.data_processing.common.license_plate import mixin
        from frigate.data_processing.common.license_plate.model import (
            LicensePlateModelRunner,
        )
        from frigate.data_processing.real_time.face import FaceRealTimeProcessor
        from frigate.data_processing.real_time.license_plate import (
            LicensePlateRealTimeProcessor,
        )

        cv2.setNumThreads(1)
        self.answers = Answers()
        mixin.EventMetadataPublisher = lambda: self.answers
        self.cameras: dict[str, Any] = {}
        # The same as on the PC (usb-os/secure_home/windows.py), but for the smaller
        # model for faces. The large one needs about a second for each look here.
        self.plate_settings = SimpleNamespace(
            enabled=True,
            min_area=500,
            detection_threshold=0.7,
            recognition_threshold=0.9,
            min_plate_length=4,
            characters="ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
            format=None,
            match_distance=1,
            known_plates={},
            enhancement=0,
            debug_save_plates=False,
            replace_rules=[],
        )
        self.face_settings = SimpleNamespace(
            enabled=True,
            model_size="small",
            unknown_score=0.8,
            detection_threshold=0.7,
            recognition_threshold=0.9,
            min_area=750,
            min_faces=3,
            save_attempts=0,
            blur_confidence_filter=True,
            device="CPU",
        )
        settings = SimpleNamespace(
            lpr=self.plate_settings,
            face_recognition=self.face_settings,
            objects=SimpleNamespace(all_objects=["person", "car"]),
            model=SimpleNamespace(
                attributes_map=frigate.const.DEFAULT_ATTRIBUTE_LABEL_MAP
            ),
            cameras=self.cameras,
        )
        nothing = SimpleNamespace(value=0.0)
        speeds = SimpleNamespace(
            alpr_speed=nothing,
            alpr_pps=nothing,
            yolov9_lpr_speed=nothing,
            yolov9_lpr_pps=nothing,
            face_rec_speed=nothing,
            face_rec_fps=nothing,
        )
        self.finder = Finder(MODELS / "yolox_tiny.onnx")
        runner = LicensePlateModelRunner(
            self.answers, device="CPU", reader=PlateReaderEnum.plate
        )
        self.plates = LicensePlateRealTimeProcessor(
            settings, self.answers, self.answers, speeds, runner, {}
        )
        self.plates._save_plate_photo = self._save_plate
        self.faces = FaceRealTimeProcessor(settings, self.answers, self.answers, speeds)
        self.faces.write_face_attempt = self._save_face
        # Without anybody to compare with, the picture of a face is still worth keeping.
        self._library_ready = self.faces.recognizer.is_ready
        self.faces.recognizer.is_ready = lambda: True
        self._face_sizes: dict[str, int] = {}
        self._known: Any = None
        self.parked: dict[str, list] = read_json(READS / "parked.json", {})

    # What the owner told the PC

    def learn(self) -> None:
        """Use the names of plates and faces as they are now."""
        told = KNOWN / "known.json"
        changed = told.stat().st_mtime_ns if told.exists() else 0
        if changed == self._known:
            return
        self._known = changed
        known = read_json(told, {})
        self.plate_settings.known_plates = known.get("plates", {})
        self.plate_settings.enabled = known.get("read_plates", True)
        self.face_settings.enabled = known.get("name_faces", True)
        recognizer = self.faces.recognizer
        recognizer.clear()
        if not (KNOWN / "faces").is_dir():
            return
        until = time.monotonic() + 300
        while time.monotonic() < until:
            recognizer.build()
            if recognizer.model_builder_queue is None:
                break
        logger.info("Knows the faces of %d people", len(recognizer.mean_embs))

    # Pictures

    def _save_plate(self, number: str, _camera: str, photo: Any) -> None:
        self._save(f"{number}-plate.jpg", photo)

    def _save_face(self, face: Any, number: str, *_: Any) -> None:
        size = face.shape[0] * face.shape[1]
        if size > self._face_sizes.get(number, 0):
            self._face_sizes[number] = size
            self._save(f"{number}-face.webp", face)

    @staticmethod
    def _save(name: str, picture: Any) -> None:
        import cv2

        ending = Path(name).suffix
        quality = {
            ".webp": [cv2.IMWRITE_WEBP_QUALITY, 85],
            ".jpg": [cv2.IMWRITE_JPEG_QUALITY, 88],
        }
        done, data = cv2.imencode(ending, picture, quality[ending])
        if done:
            write(READS / "pictures" / name, data.tobytes())

    # Reading

    def read(self, camera: str, path: Path) -> list[dict[str, Any]]:
        """Everything that was in one clip, as Frigate would list it."""
        from find import VEHICLES, Follower

        start, end = (int(part) for part in CLIP.fullmatch(path.stem).groups()[:2])
        follower = Follower()
        best: dict[int, tuple[float, bytes, Any]] = {}
        tries: dict[int, int] = {}
        key = hashlib.sha256(f"{camera}/{path.stem}".encode()).hexdigest()
        numbers: dict[int, str] = {}
        parked = [
            tuple(box)
            for box, seen in self.parked.get(camera, [])
            if abs(seen - start) < PARKED_SECONDS
        ]
        for moment, picture, colors in self._pictures(camera, path, follower):
            for track, found in follower.follow(self.finder.find(picture), moment):
                number = numbers.setdefault(
                    track.number,
                    f"{start + track.first:.6f}-{key[track.number % 50 :][:6]}",
                )
                if self._is_parked(track, parked):
                    continue
                self._keep_best(best, track, found, picture)
                label, wide = found.label, found.box[2] - found.box[0]
                if wide < MIN_WIDTH.get(label, 1 << 30):
                    continue
                about = {
                    "camera": camera,
                    "id": number,
                    "label": label,
                    "box": found.box,
                    "position_changes": 1,
                    "stationary": False,
                }
                if label in VEHICLES:
                    tries[track.number] = tries.get(track.number, 0) + 1
                    if tries[track.number] <= MAX_PLATE_TRIES:
                        self.plates.process_frame(about, colors())
                else:
                    name = self.answers.names.get(number)
                    about["sub_label"] = name and name[0]
                    self.faces.process_frame(about, colors())
        try:
            return self._events(camera, path, start, end, follower, numbers, best)
        finally:
            for number in numbers.values():
                self.plates.expire_object(number, camera)
                self.faces.expire_object(number, camera)
                self.answers.names.pop(number, None)
                self.answers.plates.pop(number, None)
                self._face_sizes.pop(number, None)
            self._note_parked(camera, start, follower)

    def _pictures(self, camera: str, path: Path, follower: Any) -> Any:
        """A few pictures a second, without those in which nothing has changed."""
        import cv2
        import numpy as np

        video = cv2.VideoCapture(str(path))
        try:
            due, last, nothing_since = 0.0, None, None
            while video.grab():
                moment = video.get(cv2.CAP_PROP_POS_MSEC) / 1000
                if moment < due:
                    continue
                due = moment + 1 / PICTURES_PER_SECOND - 0.01
                done, picture = video.retrieve()
                if not done:
                    continue
                height, width = (side // 2 * 2 for side in picture.shape[:2])
                picture = picture[:height, :width]
                small = cv2.cvtColor(
                    cv2.resize(picture, (160, 90), interpolation=cv2.INTER_AREA),
                    cv2.COLOR_BGR2GRAY,
                ).astype(np.int16)
                if last is not None and (np.abs(small - last) > 10).sum() < 3:
                    for track in follower.tracks:
                        if track.last == nothing_since:
                            track.last = moment
                    nothing_since = moment
                    continue
                last, nothing_since = small, moment
                if camera not in self.cameras or self.cameras[camera].size != (
                    height,
                    width,
                ):
                    self.cameras[camera] = self._camera(height, width)
                made: list[Any] = []

                def colors(picture: Any = picture, made: list[Any] = made) -> Any:
                    if not made:
                        made.append(cv2.cvtColor(picture, cv2.COLOR_BGR2YUV_I420))
                    return made[0]

                yield moment, picture, colors
        finally:
            video.release()

    def _camera(self, height: int, width: int) -> Any:
        import numpy as np

        return SimpleNamespace(
            size=(height, width),
            lpr=self.plate_settings,
            face_recognition=self.face_settings,
            detect=SimpleNamespace(
                fps=PICTURES_PER_SECOND,
                min_initialized=1,
                stationary=SimpleNamespace(threshold=50),
            ),
            motion=SimpleNamespace(
                rasterized_mask=np.full((height, width), 255, np.uint8)
            ),
            objects=SimpleNamespace(track=["person", "car"]),
        )

    def _is_parked(self, track: Any, parked: list[tuple]) -> bool:
        from find import VEHICLES, overlap

        return (
            track.label in VEHICLES
            and not track.moved
            and any(overlap(track.box, box) > PARKED_OVERLAP for box in parked)
        )

    def _note_parked(self, camera: str, start: int, follower: Any) -> None:
        """So that the same parked vehicle is not read again in every clip."""
        from find import VEHICLES, overlap

        here = [
            (track.box, start)
            for track in follower.tracks
            if track.label in VEHICLES and not track.moved and track.looks >= MIN_LOOKS
        ]
        here += [
            (box, seen)
            for box, seen in self.parked.get(camera, [])
            if abs(seen - start) < PARKED_SECONDS
            and not any(overlap(tuple(box), new) > PARKED_OVERLAP for new, _ in here)
        ]
        self.parked[camera] = here[:50]
        write(READS / "parked.json", json.dumps(self.parked).encode())

    @staticmethod
    def _keep_best(best: dict, track: Any, found: Any, picture: Any) -> None:
        import cv2
        from find import size_of

        worth = size_of(found.box) * found.score
        if worth <= best.get(track.number, (0.0,))[0] * 1.2:
            return
        done, data = cv2.imencode(".jpg", picture, [cv2.IMWRITE_JPEG_QUALITY, 90])
        if done:
            best[track.number] = (worth, data.tobytes(), found.box)

    def _events(
        self,
        camera: str,
        path: Path,
        start: int,
        end: int,
        follower: Any,
        numbers: dict[int, str],
        best: dict,
    ) -> list[dict[str, Any]]:
        from find import VEHICLES

        chosen, animals = [], {}
        for track in follower.tracks:
            if track.looks < MIN_LOOKS or track.score < MIN_SCORE:
                continue
            if track.number not in best:  # parked there before
                continue
            if track.label in VEHICLES or track.label == "person":
                chosen.append(track)
            elif track.label not in animals or track.score > animals[track.label].score:
                animals[track.label] = track  # One says enough about a herd.
        chosen.sort(key=lambda track: -best[track.number][0])
        events = []
        for track in [*chosen, *animals.values()][:MAX_EVENTS]:
            number = numbers[track.number]
            data: dict[str, Any] = {
                "type": "object",
                "top_score": round(track.score, 2),
                "clip": path.name,
            }
            if plate := self.answers.plates.get(number):
                data["recognized_license_plate"] = plate[0]
                data["recognized_license_plate_score"] = round(float(plate[1]), 3)
            name = self.answers.names.get(number)
            self._save_pictures(number, *best[track.number][1:])
            events.append(
                {
                    "id": number,
                    "camera": camera,
                    "label": track.label,
                    "sub_label": name[0] if name else None,
                    "start_time": min(start + track.first, end),
                    "end_time": min(start + track.last, end),
                    "has_snapshot": True,
                    "has_clip": False,
                    "data": data,
                }
            )
        return events

    def _save_pictures(self, number: str, full: bytes, box: tuple) -> None:
        import cv2
        import numpy as np

        picture = cv2.imdecode(np.frombuffer(full, np.uint8), cv2.IMREAD_COLOR)
        self._save(f"{number}.webp", picture)
        height, width = picture.shape[:2]
        # The person or vehicle with some of what is around it
        side = max(box[2] - box[0], box[3] - box[1]) * 0.65
        x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        left, right = max(0, int(x - side * 1.3)), min(width, int(x + side * 1.3))
        top, bottom = max(0, int(y - side)), min(height, int(y + side))
        part = picture[top:bottom, left:right]
        if part.shape[0] > PICTURE_HEIGHT:
            scale = PICTURE_HEIGHT / part.shape[0]
            part = cv2.resize(
                part, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA
            )
        self._save(f"{number}.jpg", part)


# One clip after the other


def result_of(camera: str, clip: Path) -> Path:
    return READS / "done" / camera / f"{clip.stem}.json"


def waiting(now: float) -> list[tuple[int, str, Path]]:
    """Clips that nobody has looked at, the newest first."""
    found = []
    for path in CLIPS.glob("*/played/*.mp4"):
        named = CLIP.fullmatch(path.stem)
        camera = path.parts[-3]
        if not named or now - int(named[2]) > OLDEST_SECONDS:
            continue
        if not result_of(camera, path).exists():
            found.append((int(named[1]), camera, path))
    return sorted(found, reverse=True)


def clean_up(now: float) -> None:
    for folder, kind in (("done", "*/*"), ("pictures", "*")):
        for path in (READS / folder).glob(kind):
            if now - path.stat().st_mtime > KEEP_SECONDS:
                path.unlink(missing_ok=True)


def read_one(reader: Reader, camera: str, path: Path) -> float | None:
    """Returns how long it took for each second of video."""
    result = result_of(camera, path)
    result.parent.mkdir(parents=True, exist_ok=True)
    # A clip that ends this program, such as by needing too much memory, is left out
    # after a second try. It would keep all others waiting.
    trying = result.with_suffix(".trying")
    tries = len(trying.read_bytes()) if trying.exists() else 0
    if tries >= MOST_TRIES:
        write(result, json.dumps({"events": [], "problem": "not readable"}).encode())
        trying.unlink()
        logger.warning("%s of %s could not be read", path.name, camera)
        return None
    trying.write_bytes(b"x" * (tries + 1))
    started = time.monotonic()
    events = reader.read(camera, path)
    took = time.monotonic() - started
    write(result, json.dumps({"events": events, "seconds": round(took, 1)}).encode())
    trying.unlink()
    start, end = (int(part) for part in CLIP.fullmatch(path.stem).groups()[:2])
    logger.info(
        "%s: read a clip of %d seconds in %.0f, found %d",
        camera,
        end - start,
        took,
        len(events),
    )
    return took / max(1, end - start)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    os.nice(19)
    sys.path[:0] = [str(HERE), str(HERE / "lib")]
    for folder in ("done", "pictures"):
        (READS / folder).mkdir(parents=True, exist_ok=True)
    tell("downloading")
    get_models()
    reader = Reader()
    logger.info("Reads plates and faces in new clips")
    speed, told_at, cleaned_at = None, 0.0, 0.0
    while True:
        now = time.time()
        clips = waiting(now)
        if clips or abs(now - told_at) > TELL_SECONDS:
            tell("reading", waiting=len(clips), speed=speed)
            told_at = now
        if abs(now - cleaned_at) > 86400:
            clean_up(now)
            cleaned_at = now
        if not clips:
            time.sleep(LOOK_SECONDS)
            continue
        reader.learn()
        _, camera, path = clips[0]
        try:
            took = read_one(reader, camera, path)
        except FileNotFoundError:  # it just made way for newer ones
            continue
        except Exception:
            logger.exception("Could not read %s of %s", path.name, camera)
            time.sleep(LOOK_SECONDS)
            continue
        if took is not None:
            speed = round(took if speed is None else speed * 0.8 + took * 0.2, 2)


if __name__ == "__main__":
    main()
