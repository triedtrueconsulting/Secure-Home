"""What differs inside the Windows app, without Windows."""

import asyncio
import contextlib
import json
import re
import subprocess
import tempfile
import time
import unittest
from collections import namedtuple
from pathlib import Path
from unittest import mock

import yaml

from secure_home import (
    cameras,
    control,
    files,
    incidents_export,
    moved,
    windows,
    windows_download,
    windows_link,
)

TOLD = {
    "address": "192.168.1.20",
    "away": "100.101.102.103",
    "networks": ["192.168.1.0/24"],
    "storage": "/mnt/d/Secure-Home/Recordings",
    "max_gb": 500,
    "keep_free_gb": 40,
}
Disk = namedtuple("Disk", "total used free")


class WindowsCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        for target, name, value in (
            (files, "ETC", self.base),
            (files, "WINDOWS", self.base / "windows.json"),
            (files, "SETTINGS", self.base / "settings.json"),
            (files, "TAPO_CONFIG", self.base / "tapo.yml"),
            (files, "TAPO_PASSWORD", self.base / "tapo.env"),
            (files, "FRIGATE_CONFIG", self.base / "frigate" / "config.yml"),
            (files.shutil, "chown", mock.Mock()),
            (windows, "HOST", self.base / "windows.json"),
            (windows, "FRIGATE_ENV", self.base / "frigate.env"),
            (windows, "PROGRESS", self.base / "download.json"),
            (windows, "_recorded", {"gb": 0.0, "again": 0.0}),
        ):
            self.patch(target, name, value)

    def patch(self, target, name, value):
        patch = mock.patch.object(target, name, value)
        patch.start()
        self.addCleanup(patch.stop)
        return value


class TakeOverTest(WindowsCase):
    """The list of cameras that a TrueNAS gets from the PC it stands by for."""

    LIST = {
        "cameras": {"gate": {"host": "192.168.1.50", "quality": "full"}},
        "password": 'a "pass"',
        "night": {"from": "21:00", "to": "06:00"},
        "alert_hours": {"when": "always", "from": "06:00", "to": "22:00"},
    }

    def setUp(self):
        super().setUp()
        self.patch(files, "CAMERA_IDS", self.base / "ids.json")
        self.patch(files, "NAS", self.base / "nas.json").write_text("{}")
        files.write_json(files.SETTINGS, {"mode": "lite"})
        self.restarted = self.patch(cameras, "_restart", mock.Mock())
        self.patch(cameras.camera_net, "reserve", mock.Mock())

    def test_runs_what_the_pc_runs(self):
        cameras.take_over(self.LIST)
        self.assertEqual(cameras.list_cameras(), {"gate": "192.168.1.50"})
        self.assertEqual(cameras.saved_password(), 'a "pass"')
        self.assertEqual(files.load_settings()["alert_hours"]["when"], "always")
        self.assertEqual(self.restarted.call_count, 1)
        cameras.take_over(self.LIST)  # nothing new, so a recording is not disturbed
        self.assertEqual(self.restarted.call_count, 1)
        cameras.take_over(self.LIST | {"cameras": {}})
        self.assertEqual(cameras.list_cameras(), {})

    def test_refuses_what_could_be_something_else(self):
        for wrong in (
            {"cameras": {"gate": {"host": "evil.example", "quality": "full"}}},
            {"cameras": {"../x": {"host": "192.168.1.50", "quality": "full"}}},
            {"cameras": {"gate": {"host": "192.168.1.50", "quality": "x"}}},
            {"cameras": "gate"},
            {"password": "a\nb"},
            {"night": {"from": "25:00", "to": "06:00"}},
            {"alert_hours": {"when": "x", "from": "06:00", "to": "22:00"}},
        ):
            with self.subTest(wrong), self.assertRaises(cameras.CameraError):
                cameras.take_over(self.LIST | wrong)
        self.assertEqual(self.restarted.call_count, 0)


class HostTest(WindowsCase):
    def test_says_when_the_cameras_are_let_go(self):
        """Before the PC sleeps, the Windows program waits for this answer."""
        standby = self.patch(windows_link, "standby", mock.Mock())
        said = self.patch(windows_link, "say", mock.Mock())
        windows_link.apply({"leaving": True})
        standby.leave.assert_called_once_with()
        said.assert_called_once_with(event="left")
        standby.stay.assert_not_called()
        windows_link.apply({"lan": False})
        standby.note_lan.assert_called_once_with(False)
        standby.stay.assert_not_called()
        # Anything else means that the PC is awake.
        windows_link.apply({"awake": True})
        standby.stay.assert_called_once_with()

    def test_reads_what_windows_says(self):
        self.assertEqual(windows_link.read_host(TOLD | {"zone": "x"}), TOLD)
        offline = windows_link.read_host(TOLD | {"address": None, "networks": []})
        self.assertIsNone(offline["address"])
        older = {key: value for key, value in TOLD.items() if key != "away"}
        self.assertIsNone(windows_link.read_host(older)["away"])

    def test_refuses_what_it_cannot_use(self):
        for wrong in (
            {"address": "192.168.1.300"},
            {"away": "192.168.1.20"},
            {"away": "farm"},
            {"networks": ["8.8.8.0/24"]},
            {"networks": ["10.0.0.0/8"]},
            {"storage": "/etc"},
            {"storage": "/mnt/d/../../etc"},
            {"storage": "/mnt/d/it's"},
            {"storage": "/mnt/d/a\nMAX_GB=1"},
            {"max_gb": 1},
            {"max_gb": "many"},
            {"keep_free_gb": -1},
        ):
            with self.subTest(wrong), self.assertRaises(windows_link.HostError):
                windows_link.read_host(TOLD | wrong)
        with self.assertRaises(windows_link.HostError):
            windows_link.read_host({"storage": TOLD["storage"]})

    def test_restarts_only_what_a_change_matters_to(self):
        ran = self.patch(windows_link.subprocess, "run", mock.Mock())
        self.patch(windows_link, "set_zone", lambda _zone: False)
        windows_link.apply(TOLD)
        windows_link.apply(TOLD | {"address": "192.168.1.21"})
        ran.assert_not_called()
        self.assertEqual(windows.host()["address"], "192.168.1.21")
        windows_link.apply(TOLD | {"max_gb": 300})
        self.assertIn("secure-home-frigate", ran.call_args.args[0])
        self.assertIn("MAX_GB='300'", windows.FRIGATE_ENV.read_text())

    def test_first_start_happens_once(self):
        ran = self.patch(windows_link.subprocess, "run", mock.Mock())
        windows_link.first_start()
        windows_link.first_start()
        self.assertEqual(ran.call_count, 1)
        settings = files.load_settings()
        self.assertEqual(settings["mode"], "full")
        self.assertFalse(settings["wifi"]["enabled"])

    def test_time_zone(self):
        local = self.base / "localtime"
        self.assertFalse(windows_link.set_zone("../../etc/passwd", local))
        self.assertFalse(windows_link.set_zone("Mars/Base", local))
        self.assertTrue(windows_link.set_zone("America/Chicago", local))
        self.assertFalse(windows_link.set_zone("America/Chicago", local))

    def test_clock_only_jumps_when_it_is_off(self):
        setting = self.patch(windows_link.time, "clock_settime", mock.Mock())
        windows_link.set_clock(time.time() + 0.2)
        setting.assert_not_called()
        windows_link.set_clock(time.time() + 3600)
        setting.assert_called_once()


class DoorTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        async def echo(reader, writer):
            writer.write(b"heard " + await reader.read())
            writer.close()

        inner = await asyncio.start_server(echo, "127.0.0.1", 0)
        self.addAsyncCleanup(self.close, inner)
        place = {b"control": inner.sockets[0].getsockname()}
        patch = mock.patch.object(windows_link, "PLACES", place)
        patch.start()
        self.addCleanup(patch.stop)
        door = windows_link.Door("secret")
        self.server = await asyncio.start_server(door.enter, "127.0.0.1", 0)
        self.addAsyncCleanup(self.close, self.server)

    async def close(self, server):
        server.close()

    async def call(self, data):
        reader, writer = await asyncio.open_connection(
            *self.server.sockets[0].getsockname()
        )
        writer.write(data)
        writer.write_eof()
        answer = b""
        with contextlib.suppress(ConnectionError):
            answer = await asyncio.wait_for(reader.read(), 5)
        writer.close()
        return answer

    async def test_only_the_key_opens_it(self):
        self.assertEqual(await self.call(b"secret control\nhello"), b"heard hello")
        for wrong in (
            b"wrong control\nhello",
            b"control\nhello",
            b"secret other\nhello",
            b"secret\n",
            b"GET / HTTP/1.1\r\n\r\n",
            b"\xff\xfe\n",
            b"x" * 200_000,
        ):
            with self.subTest(wrong[:20]):
                self.assertEqual(await self.call(wrong), b"")


class InternetTest(unittest.TestCase):
    def test_the_app_hears_each_time_there_is_none(self):
        waited = []

        def sleep(seconds):
            waited.append(seconds)
            if len(waited) == 3:
                raise InterruptedError

        with (
            mock.patch.object(
                windows_link, "gets_out", side_effect=[False, False, True]
            ),
            mock.patch.object(windows_link.time, "sleep", sleep),
            mock.patch.object(windows_link, "say") as say,
            self.assertRaises(InterruptedError),
        ):
            windows_link.watch_internet()
        self.assertEqual(say.mock_calls, [mock.call(event="offline")] * 2)
        self.assertEqual(waited, [30, 30, 600])

    def test_a_blocked_network_is_noticed(self):
        with mock.patch.object(
            windows_link.socket, "create_connection", side_effect=TimeoutError
        ):
            self.assertFalse(windows_link.gets_out())


class StorageTest(WindowsCase):
    def setUp(self):
        super().setUp()
        windows.save_host(TOLD)
        self.mounted = True
        self.patch(windows.os.path, "ismount", lambda _path: self.mounted)
        self.free = 900e9
        self.patch(windows.shutil, "disk_usage", lambda _path: Disk(1e12, 1, self.free))
        self.usage = {"driveway": {"usage": 100e9 / 2**20}, "yard": {"usage": None}}
        self.patch(windows.watch, "ask_frigate", lambda _path: self.usage)

    def test_the_limit_counts_when_the_drive_has_more(self):
        space = windows.storage()
        self.assertEqual(space["free_gb"], 400)
        self.assertEqual(space["used_percent"], 20)
        self.assertFalse(space["missing"])

    def test_the_drive_counts_when_it_has_less(self):
        self.free = 60e9
        self.assertEqual(windows.storage()["free_gb"], 20)
        self.free = 10e9
        self.assertEqual(windows.storage()["free_gb"], 0)

    def test_works_while_frigate_starts(self):
        self.usage = None
        self.assertEqual(windows.storage()["free_gb"], 500)

    def test_says_when_the_drive_is_gone(self):
        self.mounted = False
        self.assertTrue(windows.storage()["missing"])
        self.assertEqual(incidents_export.drives(), [])

    def test_police_copies_go_next_to_the_recordings(self):
        self.assertEqual(
            incidents_export.drives()[0]["path"], "/mnt/d/Secure-Home/For the police"
        )


class SettingsTest(WindowsCase):
    def setUp(self):
        super().setUp()
        windows.save_host(TOLD)
        self.ran = self.patch(windows.subprocess, "run", mock.Mock())
        cameras.ensure_frigate_config()

    def saved(self):
        return yaml.safe_load(files.FRIGATE_CONFIG.read_text())

    def test_starts_with_plates_and_faces(self):
        self.assertEqual(
            windows.ai(), {"plates": True, "faces": True, "vehicles": False}
        )

    def test_describing_vehicles_adds_and_removes_its_model(self):
        windows.set_ai({"part": "vehicles", "enabled": True})
        saved = self.saved()
        self.assertTrue(windows.ai()["vehicles"])
        self.assertEqual(saved["genai"]["vehicles"]["model"], windows.VISION_MODEL)
        windows.set_ai({"part": "vehicles", "enabled": False})
        self.assertNotIn("genai", self.saved())
        self.assertIn("secure-home-frigate", self.ran.call_args.args[0])
        self.assertIn("# Made by Secure-Home", files.FRIGATE_CONFIG.read_text())

    def test_refuses_other_parts(self):
        for body in ({}, {"part": "mqtt", "enabled": True}, {"part": "faces"}):
            with self.subTest(body), self.assertRaises(ValueError):
                windows.set_ai(body)

    def test_a_camera_gets_the_larger_picture_and_no_gray_recordings(self):
        self.patch(cameras, "core_count", lambda: 8)
        cameras.add_camera("driveway", "192.168.1.50", "secret", "full")
        bridge = yaml.safe_load(files.TAPO_CONFIG.read_text())
        self.assertEqual((bridge["width"], bridge["fps"]), (1920, 5))
        self.assertEqual(bridge["max_gb"], windows.CLIPS_GB)
        camera = self.saved()["cameras"]["driveway"]
        self.assertEqual(camera["detect"]["width"], 1920)
        self.assertEqual(camera["record"]["continuous"]["days"], 0)

    def test_a_smaller_video_and_back(self):
        self.patch(cameras, "core_count", lambda: 8)
        files.save_settings(files.load_settings() | {"mode": "full"})
        cameras.add_camera("driveway", "192.168.1.50", "secret", "full")
        cameras.add_camera("gate", "192.168.1.51", "", "full")
        chosen = self.saved()
        chosen["cameras"]["gate"]["detect"] |= {"width": 960, "height": 540}
        files.FRIGATE_CONFIG.write_text(yaml.safe_dump(chosen))
        for enabled, video, detect in ((True, 1280, 1280), (False, 1920, 1920)):
            control.CHANGE["/api/cameras/light-video"]({"enabled": enabled})
            self.assertIs(control.quality()["light_video"], enabled)
            bridge = yaml.safe_load(files.TAPO_CONFIG.read_text())
            self.assertEqual(bridge["width"], video)
            self.assertEqual(bridge["max_gb"], windows.CLIPS_GB)
            found = self.saved()["cameras"]
            self.assertEqual(found["driveway"]["detect"]["width"], detect)
            # Chosen by the owner
            self.assertEqual(found["gate"]["detect"]["width"], 960)

    def test_an_older_installation_is_brought_up_to_date_once(self):
        self.patch(cameras, "core_count", lambda: 8)
        files.save_settings(files.load_settings() | {"mode": "full"})
        cameras.add_camera("driveway", "192.168.1.50", "secret", "full")
        cameras.set_quality("driveway", "auto", "full")
        saved = yaml.safe_load(files.TAPO_CONFIG.read_text())
        old = saved | {"width": 2560, "height": 1440, "fps": 10}
        files.TAPO_CONFIG.write_text(yaml.safe_dump(old))
        config = self.saved()
        del config["review"]
        config["objects"]["track"] = ["person", "car", "motorcycle"]
        files.FRIGATE_CONFIG.write_text("# Mine\n" + yaml.safe_dump(config))
        self.ran.reset_mock()
        for _ in range(2):
            cameras.bring_up_to_date()
        self.assertEqual(yaml.safe_load(files.TAPO_CONFIG.read_text()), saved)
        self.assertIn("cow", self.saved()["objects"]["track"])
        self.assertNotIn("cow", self.saved()["review"]["detections"]["labels"])
        self.assertIn("# Mine", files.FRIGATE_CONFIG.read_text())
        restarted = [call.args[0][-1] for call in self.ran.call_args_list]
        self.assertEqual(restarted, ["secure-home-bridge", "secure-home-frigate"])

    def test_what_the_owner_tracks_stays(self):
        config = self.saved()
        config["objects"]["track"] = ["person"]
        files.FRIGATE_CONFIG.write_text(yaml.safe_dump(config))
        cameras.bring_up_to_date()
        self.assertEqual(self.saved()["objects"]["track"], ["person"])

    def test_requests_exist_only_inside_the_app(self):
        self.assertTrue(control.READ["/api/ai"]()["plates"])
        with self.assertRaises(control.RequestError):
            control.CHANGE["/api/ai"]({"part": "mqtt", "enabled": True})
        with mock.patch.object(control.sounds, "speaker") as speaker:
            control.CHANGE["/api/speaker/done"]({"id": 1})
        speaker.done.assert_called_once_with({"id": 1})
        with self.assertRaises(control.RequestError):
            control.power({"action": "poweroff"})
        files.WINDOWS.unlink()
        with self.assertRaises(control.RequestError):
            control.READ["/api/ai"]()

    def test_newest_alert_skips_quiet_ones(self):
        self.patch(control.phones, "FOLDER", self.base)
        self.assertIsNone(control.newest_alert())
        sent = [{"id": 1, "title": "Person"}, {"id": 2, "quiet": True}]
        (self.base / "alerts.json").write_text(json.dumps(sent))
        self.assertEqual(control.newest_alert()["id"], 1)

    def test_a_failed_search_says_so(self):
        self.ran.side_effect = subprocess.TimeoutExpired("find", 20)
        with self.assertRaisesRegex(ValueError, "did not work"):
            windows.find_cameras()
        windows.save_host(TOLD | {"networks": []})
        with self.assertRaisesRegex(ValueError, "not connected"):
            windows.find_cameras()


class SearchNetworksTest(unittest.TestCase):
    """On the laptop, a new camera can be on its own Wi-Fi or on the router."""

    def search(self, camera_wifi, router):
        with (
            mock.patch.object(files, "on_windows", return_value=False),
            mock.patch.object(windows.camera_net, "load", return_value=camera_wifi),
            mock.patch.object(
                windows.router_wifi, "home_networks", return_value=router
            ),
        ):
            return windows.search_networks()

    def test_both_are_searched(self):
        self.assertEqual(
            self.search({"kind": "wifi"}, ["192.168.1.0/24"]),
            ["10.42.0.0/24", "192.168.1.0/24"],
        )

    def test_the_camera_wifi_is_searched_without_a_router(self):
        self.assertEqual(self.search({"kind": "wifi"}, []), ["10.42.0.0/24"])

    def test_without_a_camera_network_only_the_router_is_left(self):
        self.assertIsNone(self.search(None, "192.168.1.0/24"))


class PageTest(unittest.TestCase):
    def test_no_part_of_the_system_page_is_empty_on_windows(self):
        page = (Path(windows.__file__).parent / "web" / "index.html").read_text()
        page = page.split('<main id="system">')[1].split("</main>")[0]

        def parts(pattern):
            found = re.findall(pattern, page)
            return {part for whole, part in found if 'data-on="linux"' not in whole}

        # The camera network only shows once there is one, which a PC never has.
        page = page.replace('<section id="camera-network" data-in="wifi"', "<section")
        shown = parts(r'(<section[^>]*data-in="(\w+)"[^>]*>)')
        self.assertEqual(parts(r'(<button[^>]*data-part="(\w+)"[^>]*>)'), shown)


class MovedCameraTest(WindowsCase):
    """The router gives cameras new addresses. The network here is made up."""

    def setUp(self):
        super().setUp()
        self.patch(files, "CAMERA_IDS", self.base / "ids.json")
        self.ran = self.patch(cameras.subprocess, "run", mock.Mock())
        files.write_json(files.SETTINGS, {"mode": "full"})
        self.network = {"192.168.1.50": "GATE", "192.168.1.51": "BARN"}

        def find(networks=None):
            asked = [one.removesuffix("/32") for one in networks or self.network]
            return [
                {"address": host, "id": number, "model": "C425"}
                for host, number in self.network.items()
                if host in asked
            ]

        self.patch(windows, "find_cameras", find)
        cameras.add_camera("gate", "192.168.1.50", "secret", "full")
        cameras.add_camera("barn", "192.168.1.51", "", "full")
        moved.look()
        self.ran.reset_mock()

    def look(self, **network):
        self.network = {f"192.168.1.{a[1:]}": number for a, number in network.items()}
        moved.look()
        found = cameras.list_cameras()
        return found["gate"][10:], found["barn"][10:]

    def test_nothing_happens_while_everybody_is_in_place(self):
        self.assertEqual(self.look(_50="GATE", _51="BARN"), ("50", "51"))
        self.ran.assert_not_called()

    def test_a_moved_camera_is_found_and_only_the_bridge_restarts(self):
        self.assertEqual(self.look(_77="GATE", _51="BARN"), ("77", "51"))
        self.ran.assert_called_once()
        self.assertEqual(self.ran.call_args.args[0][-1], "secure-home-bridge")

    def test_two_that_changed_places(self):
        self.assertEqual(self.look(_50="BARN", _51="GATE"), ("51", "50"))

    def test_one_took_the_address_of_one_that_is_off(self):
        self.assertEqual(self.look(_51="GATE"), ("51", "50"))
        self.assertEqual(self.look(_51="GATE", _60="BARN"), ("51", "60"))

    def test_one_that_is_off_or_doubtful_stays(self):
        self.assertEqual(self.look(_51="BARN"), ("50", "51"))
        self.assertEqual(self.look(_51="BARN", _7="GATE", _8="GATE"), ("50", "51"))
        self.assertEqual(self.look(_51="BARN", _9="NEW"), ("50", "51"))
        self.ran.assert_not_called()

    def test_a_replaced_camera_can_have_the_same_name(self):
        cameras.remove_camera("gate", "full")
        cameras.add_camera("gate", "192.168.1.90", "", "full")
        self.assertEqual(self.look(_90="SPARE", _51="BARN"), ("90", "51"))
        self.assertEqual(self.look(_91="SPARE", _51="BARN"), ("91", "51"))

    def test_a_camera_removed_during_the_search_stays_removed(self):
        cameras.remove_camera("gate", "full")
        cameras.move({"gate": ("192.168.1.50", "192.168.1.77")}, "full")
        self.assertEqual(list(cameras.list_cameras()), ["barn"])


class DownloadTest(unittest.TestCase):
    def test_percentage(self):
        lines = [
            "0.18.4: Pulling from blakeblackshear/frigate\n",
            "aaaaaaaaaaaa: Pulling fs layer\n",
            "bbbbbbbbbbbb: Already exists\n",
            "aaaaaaaaaaaa: Verifying Checksum\n",
            "aaaaaaaaaaaa: Download complete\n",
            "aaaaaaaaaaaa: Pull complete\n",
        ]
        self.assertEqual(list(windows_download.percentages(lines)), [0, 50, 75, 100])


if __name__ == "__main__":
    unittest.main()
