"""Tests for the vehicle log APIs."""

import csv
import io

from frigate.models import Event, Recordings, ReviewSegment
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

FORD = {
    "color": "white",
    "make": "Ford",
    "model": "F-150",
    "type": "pickup",
    "trailer": "livestock",
    "confidence": 0.8,
    "infrared": False,
}


class TestHttpVehicles(BaseTestHttp):
    def setUp(self):
        super().setUp([Event, Recordings, ReviewSegment])
        self.minimal_config["vehicle_recognition"] = {"enabled": True}
        self.minimal_config["lpr"] = {
            "enabled": True,
            "known_plates": {"Farm truck": ["ABC123"], "Hands": ["WK[0-9]{4}"]},
        }
        self.app = self.create_app()

    def add(self, id: str, start_time: float, label="car", zones=None, **data):
        super().insert_mock_event(id, start_time=start_time, data=data)
        Event.update(label=label, zones=zones or []).where(Event.id == id).execute()

    def get(self, **params):
        with AuthTestClient(self.app) as client:
            response = client.get("/vehicles", params=params)
            self.assertEqual(response.status_code, 200)
            return response.json()

    def ids(self, **params):
        return [v["id"] for v in self.get(**params)]

    def test_entry_combines_plate_and_details(self):
        self.add(
            "a",
            100,
            type="object",
            recognized_license_plate="XYZ789",
            recognized_license_plate_score=0.95,
            vehicle=FORD,
        )
        entry = self.get()[0]
        self.assertEqual(entry["plate"], "XYZ789")
        self.assertEqual(entry["status"], "unfamiliar")
        self.assertEqual((entry["make"], entry["model"]), ("Ford", "F-150"))
        self.assertEqual(entry["trailer"], "livestock")

    def test_status_and_filter(self):
        self.add("known", 1, recognized_license_plate="ABC123")
        self.add("misread", 2, recognized_license_plate="ABC128")
        self.add("regex", 3, recognized_license_plate="WK0042")
        self.add("stranger", 4, recognized_license_plate="XYZ789")
        self.add("none", 5, vehicle=FORD)
        self.assertEqual(self.ids(status="known"), ["regex", "misread", "known"])
        self.assertEqual(self.ids(status="unfamiliar"), ["stranger"])
        self.assertEqual(self.ids(status="no_plate"), ["none"])

    def test_unknown_details_are_null(self):
        self.add("a", 1, vehicle={**FORD, "color": "unknown", "infrared": True})
        entry = self.get()[0]
        self.assertIsNone(entry["color"])
        self.assertTrue(entry["infrared"])

    def test_only_vehicles_are_listed(self):
        self.add("person", 1, label="person")
        self.add("plate_cam", 2, label="license_plate", type="api")
        self.assertEqual(self.ids(), ["plate_cam"])

    def test_search_words_and_plate_punctuation(self):
        self.add("a", 1, recognized_license_plate="XYZ 789", vehicle=FORD)
        self.add("b", 2, vehicle={**FORD, "color": "red"})
        self.assertEqual(self.ids(search="white ford"), ["a"])
        self.assertEqual(self.ids(search="xyz-789"), ["a"])
        self.assertEqual(self.ids(search="f150"), ["b", "a"])
        self.assertEqual(self.ids(search="toyota"), [])

    def test_time_range_and_limit(self):
        for i in range(1, 6):
            self.add(str(i), i)
        self.assertEqual(self.ids(limit=2), ["5", "4"])
        self.assertEqual(self.ids(after=1, before=4), ["3", "2"])

    def test_required_zones(self):
        camera = self.minimal_config["cameras"]["front_door"]
        camera["zones"] = {"gate": {"coordinates": "0,0,1,0,1,1,0,1"}}
        camera["vehicle_recognition"] = {"required_zones": ["gate"]}
        self.app = self.create_app()
        self.add("road", 1, type="object")
        self.add("gate", 2, zones=["gate"], type="object")
        self.assertEqual(self.ids(), ["gate"])

    def test_disabled_and_disallowed_cameras_are_left_out(self):
        self.add("a", 1)
        self.assertEqual(self.ids(cameras="other"), [])
        self.minimal_config["cameras"]["front_door"]["vehicle_recognition"] = {
            "enabled": False
        }
        self.app = self.create_app()
        self.assertEqual(self.ids(), [])

    def test_csv(self):
        self.add(
            "a", 0, recognized_license_plate="=1+1", vehicle={**FORD, "make": "@x"}
        )
        with AuthTestClient(self.app) as client:
            response = client.get(
                "/vehicles/export.csv", params={"timezone": "America/Chicago"}
            )
            bad = client.get("/vehicles/export.csv", params={"timezone": "../x"})
        row = next(csv.DictReader(io.StringIO(response.text)))
        self.assertEqual(row["time"], "1969-12-31T18:00:00-06:00")
        self.assertEqual(row["plate"], "'=1+1")
        self.assertEqual(row["make"], "'@x")
        self.assertEqual(bad.status_code, 400)
