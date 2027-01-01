"""The Windows PC and the TrueNAS that stands by for it, both with their real code."""

import json
import random
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import test_cameras
from test_cameras import CLIP, CamerasTest, FakeProgram

ROOT = Path(__file__).parents[2]
sys.path[:0] = [str(ROOT / "truenas/station")]
import cameras
import center
import known as nas_known
import phone_service
import standby as nas_side
import supervise
from secure_home import cameras as pc_cameras
from secure_home import (
    clips_only,
    files,
    handover,
    nas_cameras,
    phones,
    standby_known,
    windows,
)
from secure_home import standby as pc_side
from tapo_bridge import permit

PC, NAS = "192.168.1.20", "192.168.1.5"
GATE = {"gate": {"host": "192.168.1.50", "quality": "full"}}


class Clock:
    """Stands in for the time module in the programs of one computer."""

    def __init__(self, world: "World") -> None:
        self.world = world

    def monotonic(self) -> float:
        return self.world.now

    def time(self) -> float:
        return 1_800_000_000 + self.world.now

    def sleep(self, seconds: float) -> None:
        self.world.pass_time(seconds)


class World(unittest.TestCase):
    """Two computers, a network between them, and one camera.

    Time only passes here. Every quarter of a second it is checked that not both use the
    camera, with what each of the two camera programs does.
    """

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.now = 1000.0
        self.pc_on = self.nas_on = self.pc_network = self.nas_network = True
        self.clock = Clock(self)
        for module in (permit, pc_side, nas_side):
            self.patch(module, "time", self.clock)
        boot = self.base / "boot"
        boot.write_text("this start")
        self.patch(permit, "BOOT", boot)
        self.patch(nas_side, "BOOT", boot)
        self.patch(permit, "NEEDED", self.base / "link.json")
        self.patch(pc_side, "LINK", self.base / "link.json")
        self.patch(permit, "PERMIT", self.base / "permit.json")
        self.patch(pc_side, "LEAVING", self.base / "leaving")
        self.patch(pc_side, "LAN", self.base / "lan.json")
        self.patch(files, "PAUSED", self.base / "paused")
        self.patch(pc_side, "ask", self.ask)
        self.patch(pc_side, "search", self.search)
        self.patch(pc_side, "_save", self.save_link)
        self.patch(pc_side, "what_to_run", lambda: {"cameras": GATE})
        self.patch(pc_side.windows, "host", lambda: {"address": PC})
        self.patch(pc_side.Sender, "digest", lambda _: None)
        self.patch(pc_side.Standby, "_start", staticmethod(lambda work, *w: work(*w)))
        self.patch(pc_side.Standby, "_run_fetching", staticmethod(self.fetch))
        self.patch(nas_side, "answers_at", lambda *_: self.nas_network)
        (self.base / "lease").mkdir()
        self.patch(nas_side, "LEASE", self.base / "lease")
        (self.base / "nas").mkdir()
        self.link = {"host": NAS, "fingerprint": "f", "token": "t"}
        self.nas_address = NAS
        self.searches = self.fetched = 0
        self.alerts: list[str] = []
        self.recording = False
        # When each camera program last connected, and since when the camera is free
        self.pc_uses = self.nas_uses = False
        self.nas_ends_at = None
        self.blind = {"pc": 0.0, "since": 0.0}
        self.longest_gap = self.gap = 0.0
        self.make_nas()
        self.pc = pc_side.Standby()
        self.nas.start("pc", {"door": self.door(), "cameras": ["192.168.1.50"]})
        self.save_link(self.link)

    def patch(self, *what) -> None:
        patcher = mock.patch.object(*what)
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def door() -> dict[str, str]:
        return {"address": PC, "fingerprint": "p", "token": "d"}

    def make_nas(self) -> None:
        own = {"address": "station", "fingerprint": "s", "token": "o", "after": 0}

        @contextmanager
        def ask_program(*_, **__):
            told = {"gate": {"recording_now": self.recording and self.nas_uses}}
            yield types.SimpleNamespace(read=lambda _: json.dumps(told).encode())

        self.station = types.SimpleNamespace(
            on=True,
            own=own,
            ready=lambda: True,
            get=lambda _: {},
            networks=lambda: ["192.168.1.0/24"],
            keep=lambda link: None,
            change=lambda path, body: self.lists.append(body),
            view=lambda: {"problem": None},
            turn_on=lambda _: None,
            turn_off=lambda: setattr(self.station, "on", False),
            ask=ask_program,
        )
        self.lists: list[dict] = []
        laptop = types.SimpleNamespace(link=None, _ask=self.ask_pc)
        laptop.use = lambda link, same: setattr(laptop, "link", link)
        laptop.say = lambda title, *_, **__: self.alerts.append(title)
        self.phones = {"pc"}
        known = types.SimpleNamespace(
            has=self.phones.__contains__,
            only_pc=lambda _: None,
            forget=self.phones.discard,
        )
        self.laptop = laptop
        self.nas = nas_side.Standby(self.base / "nas", self.station, laptop, known)

    def save_link(self, link) -> None:
        pc_side.LINK.write_text(json.dumps(link))

    def fetch(self):
        self.fetched += 1
        return subprocess.CompletedProcess([], 0)

    # The network

    def joined(self) -> bool:
        return self.pc_on and self.nas_on and self.pc_network and self.nas_network

    def ask(self, link, path, body=None, timeout=60):
        if not self.joined() or link["host"] != self.nas_address:
            self.pass_time(5)
            raise nas_cameras.NasError("The TrueNAS does not answer")
        calls = {
            "/v1/standby": lambda: self.nas.ask(body),
            "/v1/standby/cameras": lambda: self.nas.take_list(dict(body)),
            "/v1/standby/leave": self.nas.leave,
            "/v1/standby/end": self.nas.end,
        }
        try:
            return calls[path]() or {}
        except center.Refused as error:
            raise nas_cameras.NasError(str(error), error.status) from error

    def ask_pc(self, *_):
        if not self.joined():
            self.pass_time(5)
            raise center.NoAnswer("The PC doesn't answer")
        raw = json.dumps({"holding": permit.is_given()}).encode()
        answer = types.SimpleNamespace(
            status=200, read=lambda _: raw, close=lambda: None
        )
        return types.SimpleNamespace(close=lambda: None), answer

    def search(self, _fingerprint):
        self.searches += 1
        self.pass_time(8)
        return self.nas_address if self.joined() else None

    # The camera programs, as permit.end_when_changed and supervise.py do it

    def lease(self) -> bool:
        return self.nas._lease_left() > 0

    def say_using(self, using: bool) -> None:
        told = json.dumps({"using": using})
        (nas_side.LEASE / "using.json").write_text(told)

    def pass_time(self, seconds: float) -> None:
        for _ in range(max(round(seconds * 4), 1)):
            self.now += 0.25
            if self.nas_uses and not self.lease():
                # It takes up to two seconds to end.
                self.nas_ends_at = self.nas_ends_at or self.now + 2
                if self.now >= self.nas_ends_at:
                    self.nas_uses, self.nas_ends_at = False, None
                    self.say_using(False)
            elif self.nas_on and not self.nas_uses and self.lease():
                self.say_using(True)
                self.nas_uses = True
            self.pc_uses = self.pc_on and permit.is_given()
            self.assertFalse(self.pc_uses and self.nas_uses, "two connections")
            self.gap = 0 if self.pc_uses or self.nas_uses else self.gap + 0.25
            self.longest_gap = max(self.longest_gap, self.gap)

    def run_for(self, seconds: float) -> None:
        """Both programs take turns, which is how they would be if each is slow."""
        until = self.now + seconds
        pc_at = nas_at = self.now
        while self.now < until:
            if self.pc_on and self.now >= pc_at:
                told = {"works": self.pc_network, "at": self.now}
                pc_side.LAN.write_text(json.dumps(told))
                pc_at = self.now + self.pc.look()
            if self.nas_on and self.now >= nas_at:
                self.nas.look()
                nas_at = self.now + 1
            self.pass_time(0.25)

    def start_pc(self) -> None:
        self.pc_on, self.pc = True, pc_side.Standby()

    def stop_pc(self) -> None:
        """Without a word, as when it loses its power."""
        self.pc_on = False
        permit.PERMIT.unlink(missing_ok=True)

    def stop_nas(self) -> None:
        self.nas_on = self.nas_uses = False
        for path in nas_side.LEASE.iterdir():
            path.unlink()

    def start_nas(self) -> None:
        self.nas_on = True
        before = self.station.on
        self.make_nas()
        self.station.on = before


class TakeoverTest(World):
    def test_pc_runs_them_while_it_is_on(self) -> None:
        self.run_for(600)
        self.assertTrue(self.pc_uses)
        self.assertLess(self.longest_gap, 1)
        self.assertEqual((self.alerts, self.searches), ([], 0))
        self.assertEqual(self.lists, [{"cameras": GATE}])  # only once
        self.assertEqual(self.laptop.link["token"], "d")

    def test_truenas_takes_over_from_a_pc_that_lost_its_power(self) -> None:
        self.run_for(200)
        self.stop_pc()
        self.run_for(80)
        self.assertTrue(self.nas_uses)
        self.assertLess(self.longest_gap, 65)
        self.assertEqual(self.alerts, ["The TrueNAS runs the cameras now"])
        self.assertEqual(self.laptop.link["token"], "o")
        self.run_for(3600)
        self.assertTrue(self.nas_uses)
        self.start_pc()
        self.gap = self.longest_gap = 0
        self.run_for(20)
        self.assertTrue(self.pc_uses)
        self.assertLess(self.longest_gap, 10)
        self.assertEqual(self.alerts[1:], ["The Windows PC runs the cameras again"])
        self.assertEqual(self.fetched, 1)
        self.run_for(300)
        self.assertEqual(self.fetched, 1)

    def test_a_goodbye_makes_it_quick(self) -> None:
        self.run_for(200)
        pc_side.leave()
        self.pc_on = False
        self.run_for(5)
        self.assertTrue(self.nas_uses)
        self.assertLess(self.longest_gap, 5)

    def test_a_pc_that_wakes_up_asks_first(self) -> None:
        """Its clock stood still, so its permit looks good for a moment."""
        self.run_for(200)
        self.pc_on = False  # nobody heard about it, and the permit is still there
        self.run_for(120)
        self.assertTrue(self.nas_uses)
        self.assertFalse(permit.is_given())
        pc_side.give_permit(30, self.now)
        with mock.patch.object(Clock, "time", lambda s: 1_800_009_000 + s.world.now):
            self.assertFalse(permit.is_given())

    def test_cable_of_the_pc_is_out(self) -> None:
        self.run_for(200)
        self.pc_network = False
        self.run_for(100)
        self.assertTrue(self.nas_uses)
        self.pc_network = True
        self.run_for(20)
        self.assertTrue(self.pc_uses)

    def test_cable_of_the_truenas_is_out(self) -> None:
        """The PC goes on alone, and the TrueNAS knows that it is the one cut off."""
        self.run_for(200)
        self.nas_network = False
        self.run_for(1000)
        self.assertTrue(self.pc_uses)
        self.assertLess(self.longest_gap, 1)
        self.assertEqual(self.alerts, [])
        self.assertIn("can't take over now", self.pc.view()["problem"])
        self.nas_network = True
        self.run_for(100)
        self.assertTrue(self.pc_uses)
        self.assertIsNone(self.pc.view()["problem"])

    def test_router_restarts(self) -> None:
        self.run_for(200)
        self.pc_network = self.nas_network = False
        self.run_for(120)
        self.pc_network = self.nas_network = True
        self.run_for(20)
        self.assertTrue(self.pc_uses)
        self.assertEqual(self.alerts, [])

    def test_pc_goes_on_while_the_truenas_is_off(self) -> None:
        self.run_for(200)
        self.stop_nas()
        self.run_for(1000)
        self.assertTrue(self.pc_uses)
        self.start_nas()
        self.run_for(300)
        self.assertTrue(self.pc_uses)
        self.assertLess(self.longest_gap, 1)
        self.assertEqual(self.alerts, [])

    def test_pc_starts_while_the_truenas_is_off(self) -> None:
        self.run_for(200)
        self.stop_pc()
        self.stop_nas()
        self.run_for(300)
        self.start_pc()
        self.gap = self.longest_gap = 0
        self.run_for(100)
        self.assertTrue(self.pc_uses)
        self.assertLess(self.longest_gap, 95)

    def test_truenas_has_a_new_address(self) -> None:
        self.run_for(200)
        self.nas_address = "192.168.1.77"
        self.run_for(100)
        self.assertEqual(pc_side.connection()["host"], "192.168.1.77")
        self.assertLess(self.longest_gap, 1)
        self.assertEqual(self.alerts, [])

    def test_finishes_a_recording_before_giving_them_back(self) -> None:
        self.run_for(200)
        self.stop_pc()
        self.run_for(100)
        self.recording = True
        self.start_pc()
        self.run_for(20)
        self.assertTrue(self.nas_uses)
        self.recording = False
        self.run_for(10)
        self.assertTrue(self.pc_uses)

    def test_does_not_take_what_the_pc_still_uses(self) -> None:
        """The PC can't reach the TrueNAS, but the other way round it works."""
        self.run_for(200)
        with mock.patch.object(self, "ask", side_effect=self.unheard):
            pc_side.ask = self.ask
            self.run_for(300)
        self.assertTrue(self.pc_uses)
        self.assertIn("can't reach this TrueNAS", self.nas.view()["problem"])
        self.assertEqual(self.alerts, [])

    def unheard(self, *_, **__):
        self.nas_address = "192.168.1.77"
        self.pass_time(5)
        self.patch(pc_side, "search", lambda _: self.pass_time(8))
        raise nas_cameras.NasError("The TrueNAS does not answer")

    def test_truenas_forgets_the_pc(self) -> None:
        self.run_for(200)
        self.phones.discard("pc")
        self.run_for(100)
        self.assertTrue(self.pc_uses)
        self.assertFalse(self.station.on)
        self.assertIn("no longer knows this PC", self.pc.view()["problem"])

    def test_never_both_whatever_happens(self) -> None:
        for seed in range(12):
            chance = random.Random(seed)
            with self.subTest(seed=seed):
                for _ in range(25):
                    what = chance.choice(
                        ["pc", "pc", "leave", "nas", "pc cable", "nas cable", "router"]
                    )
                    if what == "pc":
                        self.stop_pc() if self.pc_on else self.start_pc()
                    elif what == "leave" and self.pc_on:
                        pc_side.leave()
                        self.run_for(chance.choice([0.5, 30, 200]))
                        pc_side.stay()
                    elif what == "nas":
                        self.stop_nas() if self.nas_on else self.start_nas()
                    elif what == "pc cable":
                        self.pc_network = not self.pc_network
                    elif what == "nas cable":
                        self.nas_network = not self.nas_network
                    elif what == "router":
                        self.pc_network = self.nas_network = False
                        self.run_for(chance.choice([3, 40, 130]))
                        self.pc_network = self.nas_network = True
                    self.run_for(chance.choice([1, 7, 20, 35, 55, 90, 200]))
                self.pc_network = self.nas_network = True
                if not self.nas_on:
                    self.start_nas()
                if not self.pc_on:
                    self.start_pc()
                self.run_for(200)
                self.assertTrue(self.pc_uses)
                self.stop_pc()
                self.run_for(200)
                self.assertTrue(self.nas_uses)
                self.start_pc()
                self.run_for(20)


class PairingTest(CamerasTest):
    """With the real connections between the two."""

    def setUp(self) -> None:
        super().setUp()
        self.service = phone_service.PhoneServer(("127.0.0.1", 0), self.center)
        self.serve(self.service)
        self.patch(nas_cameras, "PORT", self.service.server_port)
        base = self.state.parent
        for name in ("SETTINGS", "TAPO_CONFIG", "TAPO_PASSWORD", "CAMERA_IDS"):
            self.patch(files, name, base / name.lower())
        lease = base / "lease"
        lease.mkdir()
        self.patch(nas_side, "LEASE", lease)
        self.patch(permit, "NEEDED", base / "link.json")
        self.patch(pc_side, "LINK", base / "link.json")
        self.patch(permit, "PERMIT", base / "permit.json")
        self.patch(pc_side, "LEAVING", base / "leaving")
        self.patch(files, "on_windows", lambda: True)
        self.patch(files.shutil, "chown", lambda *_, **__: None)
        self.patch(windows, "host", lambda: {"address": "127.0.0.1", "networks": []})
        self.patch(pc_side.Sender, "digest", lambda _: None)
        self.patch(pc_cameras, "_restart", lambda _: None)
        self.patch(pc_cameras.camera_net, "reserve", lambda _: None)
        self.start()
        pc_cameras.add_camera("gate", "192.168.1.50", 'a "pass"', "lite")
        self.pc = pc_side.Standby()

    def connect(self) -> None:
        code = self.post("/api/phones/code", {})[1]["code"]
        self.pc.connect({"host": "127.0.0.1", "code": code})

    def test_passes_on_the_names_of_plates_and_faces(self) -> None:
        base = self.state.parent
        faces, there = base / "faces", base / "known"
        for path in ("Ann Lee/a.webp", "Ann Lee/b.webp", "Bo/c.webp", "train/x.webp"):
            (faces / path).parent.mkdir(parents=True, exist_ok=True)
            (faces / path).write_bytes(path.encode() * 9000)
        (faces / "Bo" / ".hidden.webp").write_bytes(b"x")
        there.mkdir()
        self.patch(standby_known, "FACES", faces)
        self.patch(standby_known, "FOLDER", base / "no-incidents")
        self.patch(nas_known, "KNOWN", there)
        nas_known.prepare()
        config = {"lpr": {"known_plates": {"Feed truck": ["KRT4182"]}}}
        self.patch(windows, "load_frigate", lambda: (None, config))
        on = {"plates": True, "faces": True}
        self.patch(windows, "ai", lambda: on)
        self.connect()
        link = pc_side.connection()

        def send() -> dict:
            known = standby_known.what_is_known()
            standby_known.send(link, known)
            self.assertEqual(nas_known.digest(), known["digest"])
            return json.loads((there / "known.json").read_text())

        self.assertEqual(send()["plates"], {"Feed truck": ["KRT4182"]})
        photos = lambda: sorted(
            path.relative_to(there / "faces").as_posix()
            for path in (there / "faces").glob("*/*")
        )
        self.assertEqual(photos(), ["Ann Lee/a.webp", "Ann Lee/b.webp", "Bo/c.webp"])
        self.assertEqual((there / "faces/Bo/c.webp").read_bytes(), b"Bo/c.webp" * 9000)
        # A photo or person that was deleted is gone there too.
        (faces / "Ann Lee/a.webp").unlink()
        shutil.rmtree(faces / "Bo")
        send()
        self.assertEqual(photos(), ["Ann Lee/b.webp"])
        on["faces"] = False
        self.assertFalse(send()["name_faces"])
        self.assertEqual(photos(), [])

    def test_refuses_names_that_lead_elsewhere(self) -> None:
        base = self.state.parent / "known"
        base.mkdir()
        self.patch(nas_known, "KNOWN", base)
        nas_known.prepare()
        self.connect()
        link = pc_side.connection()
        for faces in (
            {"../x": {"a.webp": 1}},
            {"..": {"a.webp": 1}},
            {"a/b": {"a.webp": 1}},
            {"Ann": {"../a.webp": 1}},
            {"Ann": {"a.sh": 1}},
            {str(n): {"a.webp": 1} for n in range(60)},
        ):
            with self.subTest(faces), self.assertRaises(nas_cameras.NasError):
                nas_cameras.ask(
                    link, "/v1/standby/known", {"faces": faces, "plates": {}}
                )
        photo = {"name": "Nobody", "file": "a.webp", "photo": "eA=="}
        with self.assertRaises(nas_cameras.NasError):
            nas_cameras.ask(link, "/v1/standby/known", photo)
        stranger = link | {"token": "x" * 43}
        with self.assertRaises(nas_cameras.NasError) as refused:
            nas_cameras.ask(stranger, "/v1/standby/known", {"faces": {}, "plates": {}})
        self.assertEqual(refused.exception.status, 401)
        self.assertEqual(list((base / "faces").iterdir()), [])

    def test_connects_and_sends_what_to_run(self) -> None:
        self.connect()
        self.assertTrue(pc_side.holds())
        self.assertEqual(self.pc.look(), pc_side.RENEW_SECONDS)
        asked = lambda: [b for p, b in FakeProgram.asked if "standby/cameras" in p]
        self.until(asked)
        sent = asked()[0]
        self.assertEqual(sent["cameras"], GATE)
        self.assertEqual(sent["password"], 'a "pass"')
        self.until(lambda: "list" in self.center.standby._saved)
        self.pc._sent_at = -1000
        self.pc.look()
        self.assertEqual(len(asked()), 1)
        # The TrueNAS shows the PC through the PC's own door.
        self.assertEqual(self.center.laptop.who, "Windows PC")
        self.assertTrue(self.center.standby._pc_holds())
        permit.PERMIT.unlink()
        self.assertFalse(self.center.standby._pc_holds())
        # A list that a browser changes here would be undone.
        answer, _ = self.control("POST", "/api/cameras/remove", '{"name": "gate"}')
        self.assertEqual(answer.status, 400)

    def test_sends_its_own_clips_while_the_page_shows_those_of_the_pc(self) -> None:
        self.connect()
        self.assertEqual(self.center.laptop.who, "Windows PC")
        stores = {"gate": clips_only.KeepingStore(self.state.parent / "pc-clips")}
        nas_cameras.fetch_clips(stores, 10**9, 14, pc_side.connection())
        [clip] = stores["gate"].played.glob("*.mp4")
        self.assertEqual(clip.read_bytes(), CLIP)

    def test_refuses_to_forget_cameras_that_only_the_truenas_has(self) -> None:
        FakeProgram.cameras = {"shed": {"host": "192.168.1.60", "quality": "full"}}
        with self.assertRaisesRegex(nas_cameras.NasError, "shed"):
            self.connect()
        self.assertTrue(permit.is_given())
        self.assertEqual(self.center.phones.view()["phones"], [])
        self.assertEqual(len(phones.phones()), 1)  # only the page's own

    def test_stops_on_both_sides(self) -> None:
        self.connect()
        self.pc.disconnect({})
        self.assertFalse(self.station.on)
        self.assertEqual(self.pc.view(), {"host": None})
        self.assertTrue(permit.is_given())

    def test_stopping_without_an_answer_takes_two_clicks(self) -> None:
        self.connect()
        with mock.patch.object(nas_cameras, "PORT", 1):
            with self.assertRaisesRegex(nas_cameras.NasError, "click Stop again"):
                self.pc.disconnect({})
            self.assertIsNotNone(pc_side.connection())
            self.pc.disconnect({})
        self.assertIsNone(pc_side.connection())

    def test_an_ordinary_phone_may_not_ask_for_the_cameras(self) -> None:
        code = self.post("/api/phones/code", {})[1]["code"]
        link = handover.pair_with("127.0.0.1", code, "Phone", "phone")
        for path in ("", "/leave", "/end", "/start", "/cameras"):
            with self.assertRaisesRegex(nas_cameras.NasError, "Only the Windows PC"):
                nas_cameras.ask(link, f"/v1/standby{path}", {})


class SuperviseTest(unittest.TestCase):
    """The camera program on the TrueNAS only runs with a lease."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.lease = Path(folder.name)
        self.service = supervise.Service("time", cameras=True)
        for name, value in (
            ("LEASE", self.lease),
            ("SERVICES", {"clips": self.service}),
            ("_said_using", None),
        ):
            patcher = mock.patch.object(supervise, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def using(self) -> bool:
        return json.loads((self.lease / "using.json").read_text())["using"]

    def test_says_so_before_it_starts_and_looks_again(self) -> None:
        supervise.look_after(1)
        self.assertIsNone(self.service.program)
        started = []
        with (
            mock.patch.object(supervise, "may_use_cameras", side_effect=[True, False]),
            mock.patch.object(supervise, "start", started.append),
        ):
            supervise.look_after(2)
        self.assertEqual((started, self.using()), ([], False))
        with (
            mock.patch.object(supervise, "may_use_cameras", lambda: True),
            mock.patch.object(
                supervise, "start", lambda _: started.append(self.using())
            ),
        ):
            supervise.look_after(3)
        self.assertEqual(started, [True])

    def test_lease_runs_out(self) -> None:
        boot = supervise.BOOT.read_text().strip()
        for until, start, good in ((5, boot, True), (-1, boot, False), (5, "x", False)):
            lease = {"until": supervise.time.monotonic() + until, "boot": start}
            (self.lease / "lease.json").write_text(json.dumps(lease))
            self.assertEqual(supervise.may_use_cameras(), good)


def load_tests(loader, *_):
    """The tests of the parent classes run in their own files."""
    suite = unittest.TestSuite()
    for case in (TakeoverTest, PairingTest, SuperviseTest):
        own = [name for name in vars(case) if name.startswith("test")]
        suite.addTests(case(name) for name in own)
    return suite


if __name__ == "__main__":
    unittest.main()
