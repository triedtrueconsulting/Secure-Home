"""Tests for vehicle color, make, model, and type recognition."""

import json
import sys
import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import cv2
import numpy as np
from playhouse.sqlite_ext import SqliteExtDatabase

for mod in [
    "tflite_runtime",
    "tflite_runtime.interpreter",
    "ai_edge_litert",
    "ai_edge_litert.interpreter",
]:
    if mod not in sys.modules:
        sys.modules[mod] = MagicMock()

# imported first to avoid the circular import between it and the processors
from frigate.comms.dispatcher import Dispatcher  # noqa: E402
from frigate.config import FrigateConfig  # noqa: E402
from frigate.const import UPDATE_EVENT_VEHICLE  # noqa: E402
from frigate.data_processing.post.types import VehicleMetadata  # noqa: E402
from frigate.embeddings.maintainer import (  # noqa: E402
    PostProcessDataEnum,
    VehicleRecognitionProcessor,
)
from frigate.genai import GenAIClient  # noqa: E402
from frigate.models import Event  # noqa: E402
from frigate.util.vehicle import is_infrared, match_known_plate  # noqa: E402

PROCESSOR = "frigate.data_processing.post.vehicle_recognition"

ANSWER = {
    "color": "white",
    "type": "pickup",
    "make": "Ford",
    "model": "F-150",
    "trailer": "livestock",
    "confidence": 0.8,
}


def day_frame() -> np.ndarray:
    """A gray vehicle in front of grass."""
    frame = np.full((720, 1280, 3), (60, 140, 90), dtype=np.uint8)
    frame[200:500, 400:900] = (128, 128, 128)
    return frame


def infrared_frame(tint=(0, 0, 0)) -> np.ndarray:
    gradient = np.tile(np.linspace(20, 220, 1280, dtype=np.uint8), (720, 1))
    frame = cv2.merge([gradient] * 3).astype(np.int16) + np.array(tint)
    frame = np.clip(frame, 0, 255).astype(np.uint8)
    cv2.putText(frame, "GATE 02:14", (10, 40), 0, 1, (0, 255, 255), 2)
    return frame


class TestInfrared(unittest.TestCase):
    def test_infrared(self):
        self.assertTrue(is_infrared(infrared_frame()))
        self.assertTrue(is_infrared(infrared_frame(tint=(12, 0, 10))))

    def test_daylight(self):
        self.assertFalse(is_infrared(day_frame()))


class TestKnownPlate(unittest.TestCase):
    def test_match(self):
        plates = {"Bad": ["("], "Truck": ["ABC123"], "Hands": ["WK[0-9]{4}"]}
        self.assertEqual(match_known_plate("ABC123", plates, 0), "Truck")
        self.assertEqual(match_known_plate("ABC128", plates, 1), "Truck")
        self.assertEqual(match_known_plate("WK0042", plates, 0), "Hands")
        self.assertIsNone(match_known_plate("ABC128", plates, 0))
        self.assertIsNone(match_known_plate("ABC123", None, 1))


class TestVehicleMetadata(unittest.TestCase):
    def test_off_list_answers_are_unknown(self):
        result = VehicleMetadata.model_validate(
            {
                **ANSWER,
                "color": "Grey",
                "type": "spaceship",
                "make": " N/A ",
                "model": "x" * 200,
                "confidence": 85,
            }
        )
        self.assertEqual(result.color, "gray")
        self.assertEqual(result.type, "unknown")
        self.assertEqual(result.make, "unknown")
        self.assertEqual(len(result.model), 40)
        self.assertEqual(result.confidence, 0.85)

    def test_client_parses_fenced_json_and_rejects_garbage(self):
        client = GenAIClient(MagicMock())
        fenced = f"```json\n{json.dumps(ANSWER)}\n```"
        with patch.object(client, "_send", return_value=fenced) as send:
            self.assertEqual(client.generate_vehicle_metadata(b"", True).make, "Ford")
            self.assertIn("infrared", send.call_args.args[0])
        with patch.object(client, "_send", return_value="A white truck"):
            self.assertIsNone(client.generate_vehicle_metadata(b"", False))


class TestProcessor(unittest.TestCase):
    def setUp(self):
        self.config = FrigateConfig(
            **{
                "mqtt": {"enabled": False},
                "vehicle_recognition": {"enabled": True},
                "cameras": {
                    "gate": {
                        "ffmpeg": {
                            "inputs": [{"path": "rtsp://x/1", "roles": ["detect"]}]
                        },
                        "zones": {"drive": {"coordinates": "0,0,1,0,1,1,0,1"}},
                        "vehicle_recognition": {"required_zones": ["drive"]},
                    }
                },
            }
        )
        self.requestor = MagicMock()
        self.manager = MagicMock()
        self.client = self.manager.description_client
        self.client.generate_vehicle_metadata.return_value = VehicleMetadata(**ANSWER)
        self.processor = VehicleRecognitionProcessor(
            self.config, self.requestor, MagicMock(), self.manager
        )

    def process(self, frame, label="car", zones=("drive",), thumbnail=None):
        event = SimpleNamespace(
            id="1.2-abc",
            label=label,
            zones=list(zones),
            data={"box": [0.3, 0.3, 0.4, 0.4]},
        )
        with patch(
            f"{PROCESSOR}.load_event_snapshot_image", return_value=(frame, True)
        ):
            self.processor.process_data(
                {"event": event, "camera": "gate", "thumbnail": thumbnail},
                PostProcessDataEnum.tracked_object,
            )

    def wait_for_result(self) -> dict:
        deadline = time.monotonic() + 5
        while not self.requestor.send_data.called and time.monotonic() < deadline:
            time.sleep(0.01)
        topic, payload = self.requestor.send_data.call_args.args
        self.assertEqual(topic, UPDATE_EVENT_VEHICLE)
        return payload["vehicle"]

    def test_daylight_vehicle(self):
        self.process(day_frame())
        self.assertEqual(self.wait_for_result(), {**ANSWER, "infrared": False})
        jpg, _ = self.client.generate_vehicle_metadata.call_args.args
        crop = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(crop.shape[:2], (403, 717))

    def test_infrared_color_is_never_kept(self):
        self.process(infrared_frame())
        result = self.wait_for_result()
        self.assertEqual(result["color"], "unknown")
        self.assertTrue(result["infrared"])
        self.assertEqual(result["make"], "Ford")

    def test_model_is_dropped_without_a_make(self):
        self.client.generate_vehicle_metadata.return_value = VehicleMetadata(
            **{**ANSWER, "make": "unknown"}
        )
        self.process(day_frame())
        result = self.wait_for_result()
        self.assertEqual((result["model"], result["confidence"]), ("unknown", 0.0))

    def test_failure_does_not_stop_later_vehicles(self):
        self.client.generate_vehicle_metadata.side_effect = [
            RuntimeError("offline"),
            VehicleMetadata(**ANSWER),
        ]
        with self.assertLogs(PROCESSOR, level="ERROR"):
            self.process(day_frame())
            self.process(day_frame())
            self.wait_for_result()

    def test_skipped(self):
        self.process(day_frame(), label="person")
        self.process(day_frame(), zones=())
        with self.assertLogs(PROCESSOR, level="WARNING"):
            self.process(None)
        self.assertTrue(self.processor.pending.empty())
        self.client.generate_vehicle_metadata.assert_not_called()


class TestSave(unittest.TestCase):
    def test_other_event_data_is_kept(self):
        db = SqliteExtDatabase(":memory:")
        with db.bind_ctx([Event]):
            db.create_tables([Event])
            Event.insert(
                id="1",
                label="car",
                camera="gate",
                start_time=1,
                end_time=2,
                top_score=1,
                score=1,
                false_positive=False,
                zones=[],
                thumbnail="",
                region=[],
                box=[],
                area=0,
                plus_id="",
                model_hash="",
                detector_type="",
                model_type="",
                data={"recognized_license_plate": "ABC123"},
            ).execute()
            # the activity managers open sockets that nothing answers in tests
            with (
                patch("frigate.comms.dispatcher.CameraActivityManager"),
                patch("frigate.comms.dispatcher.AudioActivityManager"),
            ):
                dispatcher = Dispatcher(
                    MagicMock(), MagicMock(), MagicMock(), MagicMock(), []
                )
            dispatcher.publish = MagicMock()
            dispatcher._receive(
                UPDATE_EVENT_VEHICLE, {"id": "1", "camera": "gate", "vehicle": ANSWER}
            )
            self.assertEqual(
                Event.get().data,
                {"recognized_license_plate": "ABC123", "vehicle": ANSWER},
            )
            message = json.loads(dispatcher.publish.call_args.args[1])
            self.assertEqual(
                (message["type"], message["body_type"]), ("vehicle", "pickup")
            )


class TestConfig(unittest.TestCase):
    def config(self, vehicle, camera):
        return FrigateConfig(
            **{
                "mqtt": {"enabled": False},
                "vehicle_recognition": vehicle,
                "cameras": {
                    "gate": {
                        "ffmpeg": {
                            "inputs": [{"path": "rtsp://x/1", "roles": ["detect"]}]
                        },
                        "vehicle_recognition": camera,
                    }
                },
            }
        )

    def test_camera_inherits_and_overrides(self):
        on = {"enabled": True, "objects": ["car"]}
        self.assertTrue(self.config(on, {}).cameras["gate"].vehicle_recognition.enabled)
        self.assertFalse(
            self.config(on, {"enabled": False})
            .cameras["gate"]
            .vehicle_recognition.enabled
        )

    def test_invalid(self):
        with self.assertRaises(ValueError):
            self.config({}, {"enabled": True})
        with self.assertRaises(ValueError):
            self.config({"enabled": True}, {"required_zones": ["nowhere"]})
