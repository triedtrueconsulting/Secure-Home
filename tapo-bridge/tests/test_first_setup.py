import json
import unittest
from unittest.mock import patch

import urllib3

from tapo_bridge import first_setup
from tapo_bridge.first_setup import NEW_PASSWORD, act

from .new_camera import NewCamera

urllib3.disable_warnings()
CAMS = {"ssid": "Cams", "password": "wifi secret"}


class FirstSetupTest(unittest.TestCase):
    def camera(self, **options):
        camera = NewCamera(**options)
        port = camera.server.server_address[1]
        real = first_setup.Tapo

        def tapo(host, *arguments, **more):
            return real(
                host.split(":")[0], *arguments, controlPort=port, isKLAP=False, **more
            )

        self.enterContext(patch.object(first_setup, "Tapo", tapo))
        self.enterContext(patch.object(first_setup, "JOIN_SECONDS", 1))
        self.enterContext(patch.object(first_setup, "ASK_SECONDS", 0.1))
        self.addCleanup(camera.close)
        return camera.start()

    def test_looking_changes_nothing_and_names_no_other_network(self):
        camera = self.camera()
        report = first_setup.look(camera.host, ["Cams", "Hidden"])
        self.assertTrue(report["new"])
        self.assertEqual(report["model"], "C410")
        self.assertEqual(report["networks"], 2)
        self.assertEqual(report["sees"], {"Cams": True, "Hidden": False})
        self.assertNotIn("Far", json.dumps(report))
        self.assertTrue(all(one.startswith(("scan", "get")) for one in camera.log))

    def test_a_login_that_is_not_known_is_reported(self):
        camera = self.camera()
        camera.offers_login = False
        report = first_setup.look(camera.host)
        self.assertFalse(report["new"])
        self.assertEqual(report["scan"], "plain")
        self.assertEqual(report["networks"], 2)

    def test_joins_signed_in_or_plain(self):
        for plain_only in (False, True):
            with self.subTest(plain_only=plain_only):
                camera = self.camera(plain_only=plain_only)
                camera.on_join = lambda network: setattr(camera, "setup_mode", False)
                self.assertNotIn("error", act(self.order(camera)))
                self.assertEqual(camera.joined["ssid"], "Cams")
                self.assertEqual(camera.joined["password"], "wifi secret")
                self.assertEqual(camera.joined["auth"], 4)

    def order(self, camera, **target):
        return {"action": "join", "host": camera.host, "target": CAMS | target}

    def test_a_network_that_the_camera_does_not_see(self):
        camera = self.camera()
        self.assertIn(
            "does not see Nope", act(self.order(camera, ssid="Nope"))["error"]
        )
        self.assertIsNone(camera.joined)

    def test_a_hidden_network_is_described_to_the_camera(self):
        camera = self.camera()
        act(self.order(camera, ssid="Nope", bssid="02:00:00:00:00:09"))
        self.assertEqual(camera.joined["bssid"], "02:00:00:00:00:09")
        self.assertEqual((camera.joined["auth"], camera.joined["encryption"]), (4, 3))

    def test_a_refused_network_is_explained(self):
        camera = self.camera()
        answer = act(self.order(camera, password="refused!"))
        self.assertIn("could not join", answer["error"])

    def test_claiming_sets_the_password_and_motion(self):
        camera = self.camera(setup_mode=False)
        answer = act({"action": "claim", "host": camera.host, "new": "my own one"})
        self.assertEqual(answer, {"model": "C410", "battery": 80, "motion": True})
        self.assertEqual((camera.password, camera.motion), ("my own one", "on"))
        self.assertNotIn("wrong password", camera.log)
        # Again, as after a cut connection
        answer = act({"action": "claim", "host": camera.host, "new": "my own one"})
        self.assertNotIn("error", answer)
        self.assertEqual(sum("changeAdmin" in one for one in camera.log), 1)

    def test_a_camera_of_somebody_else_is_left_alone(self):
        camera = self.camera(setup_mode=False)
        camera.password = "theirs"
        answer = act({"action": "claim", "host": camera.host, "new": "my own one"})
        self.assertIn("another password", answer["error"])
        self.assertEqual(camera.log, [])

    def test_the_first_password_is_the_published_one(self):
        camera = self.camera()
        found, kinds = first_setup.which_password(camera.host, ["x", NEW_PASSWORD])
        self.assertEqual((found, kinds), (NEW_PASSWORD, ["3"]))

    def test_nobody_there(self):
        answer = act({"action": "look", "host": "127.0.0.1:9"})
        self.assertIn("did not answer", answer["error"])
