"""Takes over the cameras when the Windows PC is off, and hands them back.

A camera takes one connection, so the PC and this TrueNAS must never both use one. This
side decides. The PC asks every few seconds, and a yes lasts for 30 seconds there. Only
well after that, this TrueNAS takes over. The camera program here has a permit as well,
the lease, which it only gets from this file and which runs out by itself.

Before taking over, this TrueNAS makes sure that it is not itself the one that is cut
off, and asks the PC at its own address. The other side, with the whole idea, is in
usb-os/secure_home/standby.py.
"""

import contextlib
import json
import socket
import threading
import time
from pathlib import Path
from typing import Any

import cameras
import center
import known

# In memory and shared with the camera program, because it is written all the time
LEASE = Path("/lease")
BOOT = Path("/proc/sys/kernel/random/boot_id")
LEASE_SECONDS = 20
LOOK_SECONDS = 1
# The PC may use the cameras for 30 seconds after it last asked.
TAKE_SECONDS = 50
# After a start, the PC may have gone on alone, and needs time to notice this TrueNAS.
START_SECONDS = 120
# A PC that answers but doesn't ask is probably just starting.
STARTING_SECONDS = 180
ASK_PC_SECONDS = 10
# By then the camera program has ended, even if it can't say so any more.
SURELY_SECONDS = 30
# A recording may be finished before the cameras go back.
FINISH_SECONDS = 40
ROUTER_PORTS = (80, 443, 53)
ROUTER_SECONDS = 1.5
ROUTER_LOOK_SECONDS = 5


def answers_at(host: str, port: int) -> bool:
    """Saying no is an answer too."""
    try:
        socket.create_connection((host, port), ROUTER_SECONDS).close()
    except ConnectionRefusedError:
        return True
    except OSError:
        return False
    return True


class Standby:
    def __init__(
        self,
        folder: Path,
        station: "cameras.Station",
        laptop: "center.Laptop",
        phones: Any,
    ) -> None:
        self._station, self._laptop, self._phones = station, laptop, phones
        self._file = folder / "standby.json"
        # The PC's number among the phones, its own door, and the list it sent
        self._saved: dict[str, Any] = center.read_json(self._file, {})
        self._lock = threading.RLock()
        now = time.monotonic()
        self._heard = now + START_SECONDS - TAKE_SECONDS
        self._left = False
        self._revoked = now
        self._asked_back: float | None = None
        self._asked_pc = now
        self._looked_at = now
        self._router_known = False
        self.problem: str | None = None
        # After a short stop of this program, its lease is still good.
        self.mine = bool(self.paired and self._lease_left() > 0)

    def _save(self, **changes: Any) -> None:
        self._saved |= changes
        center.write_json(self._file, self._saved)

    @property
    def paired(self) -> bool:
        return "pc" in self._saved

    def view(self) -> dict[str, Any] | None:
        if not self.paired:
            return None
        return {
            "address": self._saved["door"]["address"],
            "mine": self.mine,
            "problem": self.problem,
        }

    # The lease of the camera program

    def _lease_left(self) -> float:
        lease = center.read_json(LEASE / "lease.json", None)
        try:
            if lease["boot"] != BOOT.read_text().strip():
                return 0
            return lease["until"] - time.monotonic()
        except (TypeError, KeyError, OSError):
            return 0

    def _grant(self) -> None:
        if not LEASE.is_dir():
            return
        lease = {
            "until": time.monotonic() + LEASE_SECONDS,
            "boot": BOOT.read_text().strip(),
        }
        temporary = LEASE / "lease.tmp"
        temporary.write_text(json.dumps(lease))
        temporary.replace(LEASE / "lease.json")

    def _revoke(self) -> None:
        if (LEASE / "lease.json").exists():
            (LEASE / "lease.json").unlink()
            self._revoked = time.monotonic()

    def _is_clear(self) -> bool:
        """Whether the camera program here has surely ended. Call after _revoke."""
        told = center.read_json(LEASE / "using.json", {})
        # Without the file, it has not run since this app was started.
        if not told.get("using"):
            return True
        return time.monotonic() - self._revoked > SURELY_SECONDS

    # Looking after it

    def run(self) -> None:
        while True:
            time.sleep(LOOK_SECONDS)
            try:
                self.look()
            # Whatever goes wrong once must not end the watching.
            except Exception as error:
                print(f"The standby had a problem: {error!r}")

    def look(self) -> None:
        if not self._station.on:
            with self._lock:
                self.mine = False
                self._revoke()
                if self.paired:
                    self._show("pc")
            return
        if self.paired and not self._phones.has(self._saved["pc"]):
            self.end()  # somebody removed the PC on the page
            return
        if not self.paired:
            with self._lock:
                self._grant()
                self._show("station")
            return
        now = time.monotonic()
        if self.mine:
            if now - self._asked_pc >= ASK_PC_SECONDS:
                self._asked_pc = now
                if self._pc_holds():
                    print("The PC runs the cameras without having asked")
                    self._give_back()
                    return
        elif not self._may_take(now):
            self._show("pc")
            return
        with self._lock:
            # The PC may have asked while this waited for an answer.
            if self.mine or self._heard <= now:
                self._take()

    def _may_take(self, now: float) -> bool:
        if self._left:
            return True
        quiet = now - self._heard
        if now - self._looked_at >= ROUTER_LOOK_SECONDS and (
            quiet > ROUTER_LOOK_SECONDS * 2 or not self._router_known
        ):
            self._looked_at = now
            works = self._router_answers()
            self._router_known |= works
            if not works and self._router_known:
                # This TrueNAS is cut off. When it is back, the PC needs time to ask.
                self._heard = max(self._heard, now)
                return False
        if quiet < TAKE_SECONDS or now - self._asked_pc < ASK_PC_SECONDS:
            return False
        self._asked_pc = now
        holds = self._pc_holds()
        if holds:
            self.problem = (
                "The PC runs the cameras, but can't reach this TrueNAS, so it could "
                "only take over late"
            )
            return False
        return holds is None or quiet >= STARTING_SECONDS

    def _router_answers(self) -> bool:
        places = [
            network.rpartition(".")[0] + end
            for network in self._station.networks()
            for end in (".1", ".254")
        ]
        return any(answers_at(host, port) for host in places for port in ROUTER_PORTS)

    def _pc_holds(self) -> bool | None:
        """What the PC itself says, or None without an answer."""
        try:
            link, answer = self._laptop._ask(self._saved["door"], "/v1/standby", 5)
            with contextlib.closing(link), contextlib.closing(answer):
                if answer.status != 200:
                    return None
                return center.read_answer(answer).get("holding") is True
        except (center.NoAnswer, OSError, ValueError, center.http.client.HTTPException):
            return None

    def _take(self) -> None:
        self._grant()
        if not self._station.ready():
            self.mine = True  # as soon as it has its program
            return
        self._show("station")
        if self.mine and self._saved.get("said"):
            return
        self.mine = True
        self.problem = None
        self._save(said=True, clips=int(time.time()))
        why = "was turned off or went to sleep" if self._left else "does not answer"
        print("This TrueNAS takes over the cameras")
        self._laptop.say(
            "The TrueNAS runs the cameras now",
            f"The Windows PC {why}. This TrueNAS records and alerts by itself until "
            "the PC is back.",
            quiet=self._left,
        )

    def _give_back(self) -> None:
        with self._lock:
            said = self._saved.get("said")
            self.mine = False
            self._revoke()
            self._heard, self._left = time.monotonic(), False
            self._asked_back = None
            self._save(said=False)
            self._show("pc")
        if said:
            print("The PC has the cameras again")
            self._laptop.say("The Windows PC runs the cameras again", "", quiet=True)

    def _show(self, which: str) -> None:
        """Where the page and the phones get their pictures and alerts from."""
        wanted = self._station.own if which == "station" else self._saved.get("door")
        shown = self._laptop.link
        if not wanted or (
            shown
            and shown["address"] == wanted["address"]
            and shown["token"] == wanted["token"]
        ):
            return
        # How far its alerts were read, for when it is shown again
        if shown and self._station.own and shown["token"] == self._station.own["token"]:
            self._station.keep(shown)
        elif shown and shown["token"] == self._saved.get("door", {}).get("token"):
            self._save(door=shown)
        self._laptop.use(wanted, same=None)

    # What the PC asks

    def start(self, number: str, body: dict[str, Any]) -> dict[str, Any]:
        """The PC was just connected with a code."""
        try:
            door = {key: str(body["door"][key]) for key in ("fingerprint", "token")}
            door["address"] = center.laptop_address(body["door"]["address"])
            hosts = {str(one) for one in body["cameras"]}
        except (KeyError, TypeError) as error:
            raise center.Refused(400, "That is not readable") from error
        if self._station.ready():
            there = self._station.get("/api/cameras")
            missing = [name for name, host in there.items() if host not in hosts]
            if missing:
                raise center.Refused(
                    400,
                    "The TrueNAS runs cameras that this PC doesn't know. Remove them "
                    f"there, then add them on this PC: {', '.join(missing)}",
                )
        with self._lock:
            self._phones.only_pc(number)
            self._saved = {}
            self._save(pc=number, door=door | {"kind": "pc", "after": 0})
            for address in (door["address"], *list(hosts)[:2]):
                self._station.turn_on(address)
            self.mine = False
            self._revoke()
            self._heard, self._left = time.monotonic(), False
            self._show("pc")
        print("A Windows PC was connected. This TrueNAS stands by for it")
        return {"yours": self._is_clear()}

    def ask(self, body: dict[str, Any]) -> dict[str, Any]:
        """The PC wants the cameras, or wants to keep them."""
        if not self.paired:
            raise center.Refused(401, "This PC is not connected")
        if not self._station.on:
            # Somebody turned it off here, so nothing here uses the cameras.
            self._revoke()
            self.problem = None
            off = "Running the cameras is turned off on the TrueNAS"
            return {"yours": self._is_clear(), "problem": off}
        now = time.monotonic()
        if self.mine:
            self._asked_back = self._asked_back or now
            if now - self._asked_back < FINISH_SECONDS and self._is_recording():
                return {"yours": False, "problem": None}
            self._give_back()
        with self._lock:
            self._heard, self._left = time.monotonic(), False
            self._revoke()
            address = body.get("address")
            if address and address != self._saved["door"]["address"]:
                with contextlib.suppress(center.Refused):
                    address = center.laptop_address(address)
                    self._save(door=self._saved["door"] | {"address": address})
                    self._show("pc")
            ready = self._station.ready()
            view = self._station.view()
            return {
                "yours": self._is_clear(),
                "need_cameras": ready and body.get("digest") != self._saved.get("list"),
                "need_known": ready and body.get("known") not in (None, known.digest()),
                "clips": self._saved.get("clips"),
                "problem": None
                if ready
                else view["problem"] or "The TrueNAS is still getting its program",
            }

    def _is_recording(self) -> bool:
        try:
            with self._station.ask("GET", "/status", place="bridge", timeout=3) as told:
                data = json.loads(told.read(center.MAX_ANSWER))
            return any(one.get("recording_now") for one in data.values())
        except (
            OSError,
            ValueError,
            AttributeError,
            center.NoAnswer,
            center.http.client.HTTPException,
        ):
            return False

    def take_list(self, body: dict[str, Any]) -> None:
        number = str(body.pop("digest", ""))
        self._station.change("/api/standby/cameras", body)
        with self._lock:
            self._save(list=number)

    def leave(self) -> None:
        """The PC goes to sleep or its app ends. It has let go of the cameras."""
        with self._lock:
            if not self.mine:
                self._heard, self._left = time.monotonic(), True

    def end(self) -> None:
        """Without the PC there is nobody to stand by for, so nothing runs here."""
        with self._lock:
            self.mine = False
            self._revoke()
            if self.paired:
                self._phones.forget(self._saved["pc"])
            self._saved = {}
            self._file.unlink(missing_ok=True)
            self.problem = None
            self._station.turn_off()
        until = time.monotonic() + SURELY_SECONDS
        while not self._is_clear() and time.monotonic() < until:
            time.sleep(0.2)
