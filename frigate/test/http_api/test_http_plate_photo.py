"""Tests for the license plate close-up kept with an event."""

import tempfile
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np

import frigate.embeddings  # noqa: F401  (must load before the plate reader)
from frigate.data_processing.common.license_plate.mixin import (
    LicensePlateProcessingMixin,
)
from frigate.models import Event, Recordings, ReviewSegment
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp
from frigate.util import file as file_util


class TestHttpPlatePhoto(BaseTestHttp):
    def setUp(self):
        super().setUp([Event, Recordings, ReviewSegment])
        self.app = self.create_app()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        thumbs = patch.object(file_util, "THUMB_DIR", folder.name)
        thumbs.start()
        self.addCleanup(thumbs.stop)
        self.reader = LicensePlateProcessingMixin.__new__(LicensePlateProcessingMixin)
        self.reader.camera_current_cars = {}
        self.reader.detected_license_plates = {
            id: {"camera": "front_door", "photo": np.full((40, 120, 3), 200, np.uint8)}
            for id in ("saved", "never-saved")
        }

    def test_photo_is_kept_served_and_deleted_with_its_event(self):
        super().insert_mock_event("saved")
        event = Event.get_by_id("saved")
        self.reader.lpr_expire("saved", "front_door")

        with AuthTestClient(self.app) as client:
            response = client.get("/events/saved/plate.jpg")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["content-type"], "image/jpeg")
            image = cv2.imdecode(np.frombuffer(response.content, np.uint8), 1)
            self.assertEqual(image.shape, (40, 120, 3))

            file_util.delete_event_plate(event)
            response = client.get("/events/saved/plate.jpg")
            self.assertEqual(response.status_code, 404)

    def test_no_photo_without_an_event(self):
        self.reader.lpr_expire("never-saved", "front_door")
        path = file_util.get_event_plate_path("front_door", "never-saved")
        self.assertFalse(path.exists())
        file_util.delete_event_plate(SimpleNamespace(camera="x", id="missing"))
        with AuthTestClient(self.app) as client:
            response = client.get("/events/never-saved/plate.jpg")
            self.assertEqual(response.status_code, 404)

    def test_photo_needs_access_to_the_camera(self):
        super().insert_mock_event("saved")
        self.reader.lpr_expire("saved", "front_door")
        self.minimal_config["auth"] = {"roles": {"yard": ["back_door"]}}
        self.minimal_config["cameras"]["back_door"] = self.minimal_config["cameras"][
            "front_door"
        ]
        app = self.create_app(enforce_default_admin=True)
        with AuthTestClient(app) as client:
            response = client.get(
                "/events/saved/plate.jpg",
                headers={"remote-user": "guest", "remote-role": "yard"},
            )
            self.assertEqual(response.status_code, 403)
