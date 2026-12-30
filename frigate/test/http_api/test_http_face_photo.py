"""Tests for the face picture of an event."""

import tempfile
from pathlib import Path
from unittest.mock import patch

from frigate.models import Event, Recordings, ReviewSegment
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp
from frigate.util import file as file_util


class TestHttpFacePhoto(BaseTestHttp):
    def setUp(self):
        super().setUp([Event, Recordings, ReviewSegment])
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        faces = patch.object(file_util, "FACE_DIR", folder.name)
        faces.start()
        self.addCleanup(faces.stop)
        self.recent = Path(folder.name) / "train"
        self.recent.mkdir()
        super().insert_mock_event("1.5-abc")
        super().insert_mock_event("1.5-other")

    def test_the_largest_picture_of_the_event_is_served(self):
        (self.recent / "1.5-abc-2.0-unknown-0.0.webp").write_bytes(b"small")
        (self.recent / "1.5-abc-3.0-unknown-0.0.webp").write_bytes(b"the largest")
        (self.recent / "1.5-abcd-3.0-unknown-0.0.webp").write_bytes(b"x" * 50)
        with AuthTestClient(self.create_app()) as client:
            response = client.get("/events/1.5-abc/face.webp")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, b"the largest")
            for without in ("1.5-other", "1.5-abcd", "*"):
                response = client.get(f"/events/{without}/face.webp")
                self.assertEqual(response.status_code, 404)

    def test_picture_needs_access_to_the_camera(self):
        (self.recent / "1.5-abc-2.0-unknown-0.0.webp").write_bytes(b"face")
        self.minimal_config["auth"] = {"roles": {"yard": ["back_door"]}}
        self.minimal_config["cameras"]["back_door"] = self.minimal_config["cameras"][
            "front_door"
        ]
        app = self.create_app(enforce_default_admin=True)
        with AuthTestClient(app) as client:
            response = client.get(
                "/events/1.5-abc/face.webp",
                headers={"remote-user": "guest", "remote-role": "yard"},
            )
            self.assertEqual(response.status_code, 403)
