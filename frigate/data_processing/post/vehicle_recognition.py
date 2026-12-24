"""Post processor that records vehicle color, make, model, and type using GenAI."""

import logging
import queue
import threading
from typing import Any

import cv2
import numpy as np

from frigate.comms.inter_process import InterProcessRequestor
from frigate.config import FrigateConfig
from frigate.const import UPDATE_EVENT_VEHICLE
from frigate.data_processing.types import PostProcessDataEnum
from frigate.genai.manager import GenAIClientManager
from frigate.models import Event
from frigate.util.file import load_event_snapshot_image
from frigate.util.vehicle import is_infrared

from ..post.api import PostProcessorApi
from ..types import DataProcessorMetrics

logger = logging.getLogger(__name__)

# Local models handle one request at a time, so a busy gate waits in line here
# instead of timing out at the provider
MAX_QUEUED_VEHICLES = 100

# Share of the box size added on each side, so a trailer or badge at the edge
# of the detection is not cut off
CROP_PADDING = 0.2


class VehicleRecognitionProcessor(PostProcessorApi):
    def __init__(
        self,
        config: FrigateConfig,
        requestor: InterProcessRequestor,
        metrics: DataProcessorMetrics,
        genai_manager: GenAIClientManager,
    ):
        super().__init__(config, metrics, None)
        self.requestor = requestor
        self.genai_manager = genai_manager
        self.pending: queue.Queue[tuple[str, str, bytes, bool]] = queue.Queue(
            MAX_QUEUED_VEHICLES
        )

        if genai_manager.description_client is None:
            logger.warning(
                "Vehicle recognition needs a GenAI provider with the descriptions role. Vehicles will be logged without color, make, or model"
            )

        threading.Thread(
            target=self._run, name="vehicle_recognition", daemon=True
        ).start()

    def process_data(
        self, data: dict[str, Any], data_type: PostProcessDataEnum
    ) -> None:
        """Queue a finished vehicle event for recognition."""
        if data_type != PostProcessDataEnum.tracked_object:
            return

        event: Event = data["event"]
        camera: str = data["camera"]
        camera_config = self.config.cameras[camera].vehicle_recognition

        if (
            not camera_config.enabled
            or event.label not in self.config.vehicle_recognition.objects
        ):
            return

        if camera_config.required_zones and not (
            set(event.zones) & set(camera_config.required_zones)
        ):
            return

        if self.genai_manager.description_client is None:
            return

        image = self._load_image(event, data["thumbnail"])

        if image is None:
            logger.warning("No image available to recognize vehicle %s", event.id)
            return

        jpg, infrared = image

        try:
            self.pending.put_nowait((str(event.id), camera, jpg, infrared))
        except queue.Full:
            logger.warning(
                "Vehicle recognition is behind, skipping vehicle %s", event.id
            )

    def handle_request(self, topic: str, request_data: dict[str, Any]) -> None:
        return None

    def _load_image(
        self, event: Event, thumbnail: bytes | None
    ) -> tuple[bytes, bool] | None:
        """Return a JPEG of the vehicle and whether it was taken in infrared."""
        frame, _ = load_event_snapshot_image(event)

        if frame is not None:
            # judge infrared on the whole frame, since a gray vehicle on its own
            # looks the same as an infrared image
            infrared = is_infrared(frame)
            frame = self._crop(frame, event.data.get("box"))  # type: ignore[attr-defined]
        elif thumbnail:
            frame = cv2.imdecode(
                np.frombuffer(thumbnail, dtype=np.uint8), cv2.IMREAD_COLOR
            )

            if frame is None:
                return None  # type: ignore[unreachable]

            infrared = is_infrared(frame)
        else:
            return None

        success, jpg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 95])
        return (jpg.tobytes(), infrared) if success else None

    @staticmethod
    def _crop(frame: np.ndarray, box: list[float] | None) -> np.ndarray:
        """Crop to the relative [x, y, width, height] box plus padding."""
        if not box:
            return frame

        height, width = frame.shape[:2]
        x, y, w, h = box
        x1 = max(0, int((x - w * CROP_PADDING) * width))
        y1 = max(0, int((y - h * CROP_PADDING) * height))
        x2 = min(width, int((x + w * (1 + CROP_PADDING)) * width))
        y2 = min(height, int((y + h * (1 + CROP_PADDING)) * height))

        if x2 <= x1 or y2 <= y1:
            return frame

        return frame[y1:y2, x1:x2]

    def _run(self) -> None:
        """Recognize queued vehicles one at a time."""
        while True:
            event_id, camera, jpg, infrared = self.pending.get()

            try:
                self._recognize(event_id, camera, jpg, infrared)
            except Exception:
                # one bad response must not stop recognition of later vehicles
                logger.exception("Failed to recognize vehicle %s", event_id)

    def _recognize(
        self, event_id: str, camera: str, jpg: bytes, infrared: bool
    ) -> None:
        client = self.genai_manager.description_client

        if client is None:
            return

        metadata = client.generate_vehicle_metadata(jpg, infrared)

        if metadata is None:
            logger.warning("No vehicle details returned for %s", event_id)
            return

        vehicle = metadata.model_dump()

        # models tend to guess a color from the brightness of an infrared image
        if infrared:
            vehicle["color"] = "unknown"

        if vehicle["make"] == "unknown":
            vehicle["model"] = "unknown"
            vehicle["confidence"] = 0.0

        vehicle["infrared"] = infrared

        self.requestor.send_data(
            UPDATE_EVENT_VEHICLE,
            {"id": event_id, "camera": camera, "vehicle": vehicle},
        )
