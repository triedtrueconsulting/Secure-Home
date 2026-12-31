import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from secure_home import cameras, files, first_setup, windows, windows_wifi
from secure_home.windows_wifi import NO_APP, Orders, Passage, WifiError

CAMERA = {
    "name": "Tapo_Cam_12AB",
    "bssid": "02:00:00:00:12:ab",
    "signal": -41,
    "open": True,
}
ROUTER = {
    "name": "Hidden home",
    "bssid": "02:00:00:00:00:01",
    "signal": -50,
    "open": False,
}
FARTHER = ROUTER | {"bssid": "02:00:00:00:00:02", "signal": -70}


class App(threading.Thread):
    """Like windows/app/src/wifi.js: asks, does it, and says how it went."""

    def __init__(self, orders, answers):
        super().__init__(daemon=True)
        self.orders, self.answers, self.done = orders, answers, []
        self.start()

    def run(self):
        after = 0
        while True:
            told = self.orders.next(after)
            if told["id"] == after:
                continue
            after = told["id"]
            self.done.append(told["order"])
            answer = self.answers.get(told["order"]["do"], {"result": {}})
            self.orders.done({"id": after} | answer)


class OrdersTest(unittest.TestCase):
    def setUp(self):
        for name, value in (("START_SECONDS", 0.3), ("WAIT_SECONDS", 1)):
            self.enterContext(mock.patch.object(windows_wifi, name, value))
        self.orders = Orders()

    def test_the_answer_of_the_app_comes_back(self):
        app = App(self.orders, {"scan": {"result": {"own": "Home"}}})
        self.assertEqual(self.orders.give("scan", 2, times=3), {"own": "Home"})
        self.assertEqual(app.done, [{"do": "scan", "times": 3}])

    def test_a_problem_is_told(self):
        App(self.orders, {"join": {"problem": "Too far"}})
        with self.assertRaisesRegex(WifiError, "Too far"):
            self.orders.give("join", 2)

    def test_an_order_nobody_heard_does_not_start_later(self):
        with self.assertRaisesRegex(WifiError, NO_APP):
            self.orders.give("join", 2)
        self.assertEqual(self.orders.next(0), {"id": 0, "order": None})

    def test_a_late_answer_is_not_taken_for_the_next_one(self):
        with self.assertRaises(WifiError):
            self.orders.give("scan", 1)
        late = self.orders._id
        self.orders.done({"id": late, "result": {"own": "Late"}})
        App(self.orders, {"scan": {"result": {"own": "New"}}})
        self.assertEqual(self.orders.give("scan", 2), {"own": "New"})


class PassageTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(windows_wifi, "SPARE_SECONDS", 0.5))
        # Both at once, or the second could get the port of the first. On an address of
        # their own, or a connection of another test could take one meanwhile.
        with (
            socket.create_server(("127.0.0.77", 0)) as one,
            socket.create_server(("127.0.0.77", 0)) as other,
        ):
            self.camera, self.waiting = one.getsockname(), other.getsockname()
        self.passage = Passage(self.camera, self.waiting)
        self.addCleanup(self.passage.close)

    def test_both_directions_pass_and_the_end_is_passed_on(self):
        with (
            socket.create_connection(self.waiting) as app,
            socket.create_connection(self.camera) as tool,
        ):
            tool.sendall(b"hello")
            self.assertEqual(app.recv(5), b"hello")
            app.sendall(b"camera")
            self.assertEqual(tool.recv(6), b"camera")
            app.close()
            self.assertEqual(tool.recv(1), b"")

    def test_without_the_app_it_ends(self):
        with socket.create_connection(self.camera, timeout=3) as tool:
            self.assertEqual(tool.recv(1), b"")

    def test_the_ports_are_free_again(self):
        self.passage.close()
        Passage(self.camera, self.waiting).close()


class SetupOnWindowsTest(unittest.TestCase):
    """The whole first setup, with a pretend app and a pretend camera."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        self.orders = Orders()
        self.app = App(
            self.orders,
            {"scan": {"result": {"networks": [ROUTER, FARTHER, CAMERA], "own": "PC"}}},
        )
        self.tool = mock.Mock(side_effect=self.answer)
        self.added = mock.Mock()
        self.found = mock.Mock(
            return_value=[{"id": "02-00-00-00-12-AB", "address": "192.168.1.60"}]
        )
        for patch in (
            (files, "on_windows", lambda: True),
            (files, "TAPO_PASSWORD", base / "tapo.env"),
            (files, "SETTINGS", base / "settings.json"),
            (first_setup, "REPORT", base / "report.json"),
            (first_setup, "tool", self.tool),
            (cameras, "add_camera", self.added),
            (cameras, "list_cameras", dict),
            (windows, "find_cameras", self.found),
            (windows_wifi, "orders", self.orders),
            (windows_wifi, "Passage", mock.Mock()),
            (windows_wifi, "_own", {"name": None}),
        ):
            self.enterContext(mock.patch.object(*patch))
        self.setup = first_setup.FirstSetup()

    def answer(self, action, **more):
        return {
            "look": {"new": True, "networks": 2, "sees": {}},
            "join": {},
            "claim": {"motion": True},
        }[action]

    def wait(self):
        until = time.monotonic() + 5
        while self.setup.view()["step"] != "idle":
            self.assertLess(time.monotonic(), until)
            time.sleep(0.01)
        return self.setup.view()

    def ask(self):
        self.setup.look({})
        self.wait()
        self.setup.look({"bssid": CAMERA["bssid"]})
        return self.wait()

    def start(self):
        self.setup.set_up(
            {
                "camera": CAMERA["bssid"],
                "name": "gate",
                "target": "other",
                "ssid": "Hidden home",
                "wifi_password": "router secret",
                "password": "camera-secret",
            }
        )
        return self.wait()

    def test_a_camera_is_set_up(self):
        asked = self.ask()
        self.assertTrue(asked["can"])
        self.assertEqual(asked["found"][0]["name"], "Tapo_Cam_12AB")
        self.assertEqual(asked["targets"][0]["own"], "PC")
        done = self.start()
        self.assertEqual(done["done"]["address"], "192.168.1.60")
        self.assertEqual(
            [one["do"] for one in self.app.done],
            ["scan", "join", "leave", "scan", "join", "leave"],
        )
        target = self.tool.call_args_list[1].kwargs["target"]
        self.assertEqual(target["bssid"], ROUTER["bssid"])  # the stronger one
        self.assertEqual(self.tool.call_args_list[1].kwargs["host"], windows_wifi.HOST)
        self.assertEqual(self.tool.call_args.kwargs["host"], "192.168.1.60")
        # The networks that the Windows app told are searched.
        self.found.assert_called_with(None)
        self.added.assert_called_once()

    def test_the_pc_gets_its_wifi_back_after_a_problem(self):
        self.ask()
        self.tool.side_effect = ValueError("The camera did not answer")
        self.assertEqual(self.start()["problem"], "The camera did not answer")
        self.assertEqual(self.app.done[-1]["do"], "leave")

    def test_nothing_is_sent_without_the_router(self):
        self.ask()
        self.app.answers["scan"] = {"result": {"networks": [CAMERA]}}
        self.assertTrue(self.start()["problem"])
        self.assertEqual(self.app.done[-1]["do"], "scan")

    def test_the_apps_reason_is_shown(self):
        self.app.answers["scan"] = {"problem": "Plug in a USB Wi-Fi adapter"}
        self.setup.look({})
        self.assertEqual(self.wait()["problem"], "Plug in a USB Wi-Fi adapter")
