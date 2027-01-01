"""Keeps the cameras with this PC while it runs, and with a TrueNAS while it does not.

A camera takes one connection, so the two must never both use one. The TrueNAS keeps
the say: this PC asks it every few seconds, and may use the cameras for as long as the
last yes lasts (the permit, see tapo_bridge/permit.py). The TrueNAS only takes over well
after that time. So a PC that lost its power or its network has always stopped first,
and it does not have to say goodbye.

When the TrueNAS itself is off, this PC goes on alone. It has to be sure of that, because
a broken network looks the same: it only counts when the router still answers, and
nothing with the certificate of the TrueNAS is anywhere on the network.

Part of the control center, which has administrator rights. The TrueNAS side is
truenas/command/standby.py.
"""

import contextlib
import hashlib
import http.client
import ipaddress
import json
import logging
import secrets
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from tapo_bridge import permit

from . import cameras, files, phones, windows
from .handover import HOST, pair_with
from .nas_cameras import PORT, NasError, ask, dial
from .standby_known import Sender

logger = logging.getLogger(__name__)

LINK = permit.NEEDED
# Written by the connection to the Windows program before the PC sleeps or the app ends
LEAVING = files.RUN / "standby-leaving"
# Whether the router answers, from the Windows program
LAN = files.RUN / "lan.json"

# The TrueNAS waits longer than this before it takes over.
PERMIT_SECONDS = 30
RENEW_SECONDS = 5
# While the TrueNAS is handing them back
SOON_SECONDS = 1
ASK_SECONDS = 6
CONNECT_SECONDS = 3
# The whole search has to fit into the time that a permit lasts.
SEARCH_AT_ONCE = 64
SEARCH_CONNECT_SECONDS = 2
SEARCH_AGAIN_SECONDS = 60
# Starting alone could meet a TrueNAS that runs the cameras, so this takes longer than
# going on alone. A TrueNAS whose app stopped has let go of them by then.
ALONE_SECONDS = 60
LAN_SECONDS = 30
SYNC_AGAIN_SECONDS = 30
CLIPS_AGAIN_SECONDS = 60
LEAVE_SECONDS = 2
FORCE_SECONDS = 300
GONE = "The TrueNAS does not answer"


def connection() -> dict[str, Any] | None:
    return files.read_json(LINK, None)


def _save(link: dict[str, Any]) -> None:
    files.write_text(LINK, json.dumps(link), 0o640)
    # The service that fetches clips has no administrator rights.
    shutil.chown(LINK, group="secure-home")


def give_permit(seconds: float, asked_at: float) -> None:
    """Let the cameras be used until some time after the question was asked."""
    if LEAVING.exists():
        return
    told = {
        "until": asked_at + seconds,
        "boot": permit.BOOT.read_text().strip(),
        "ahead": permit.ahead(),
    }
    files.write_text(permit.PERMIT, json.dumps(told), 0o644)


def holds() -> bool:
    """Whether this PC may use the cameras now."""
    return permit.is_given()


def _mark() -> None:
    """For everything that should know that the TrueNAS runs the cameras now."""
    if holds():
        files.PAUSED.unlink(missing_ok=True)
    elif not files.PAUSED.exists():
        files.write_text(files.PAUSED, "", 0o644)


def lan_works() -> bool:
    told = files.read_json(LAN, {})
    try:
        age = time.monotonic() - told["at"]
        return told["works"] is True and 0 <= age < LAN_SECONDS
    except (KeyError, TypeError):
        return False


def what_to_run() -> dict[str, Any]:
    """Everything the TrueNAS needs to do the same as this PC."""
    settings, quality = files.load_settings(), cameras.qualities()
    return {
        "cameras": {
            name: {"host": host, "quality": quality.get(name, "full")}
            for name, host in cameras.list_cameras().items()
        },
        "password": cameras.saved_password() or "",
        "alert_hours": settings["alert_hours"],
        "night": settings["night"],
    }


def digest(data: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def let_in(name: str) -> dict[str, str]:
    """A key with which the TrueNAS can open this PC's clips, as a phone does."""
    number, token = secrets.token_hex(8), secrets.token_urlsafe(32)
    now = time.time()
    phone = {
        "id": number,
        "name": name,
        "added": now,
        "code_made": now,
        "token": hashlib.sha256(token.encode()).hexdigest(),
    }
    path = phones.FOLDER / f"phone-{number}.json"
    files.write_json(path, phone)
    shutil.chown(path, "secure-home", "secure-home")
    return {"id": number, "token": token}


class Standby:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.problem: str | None = None
        self._alone_since: float | None = None
        self._searched_at: float | None = None
        self._nowhere = False
        self._sent_at = -float(SYNC_AGAIN_SECONDS)
        self._names = Sender()
        self._names_sent_at = -float(SYNC_AGAIN_SECONDS)
        self._fetching = threading.Lock()
        self._fetched_at = -float(CLIPS_AGAIN_SECONDS)
        self._asked_to_stop = -float(FORCE_SECONDS)

    # The System page

    def view(self) -> dict[str, Any]:
        link = connection()
        if not link:
            return {"host": None}
        return {"host": link["host"], "holds": holds(), "problem": self.problem}

    def connect(self, body: dict[str, Any]) -> None:
        host, code = str(body.get("host", "")).strip(), str(body.get("code", ""))
        if not HOST.fullmatch(host):
            raise NasError("Enter the address of the TrueNAS, such as 192.168.1.20")
        told = windows.host() or {}
        if not told.get("address"):
            raise NasError("This PC is not connected to your router")
        link = pair_with(host, code, "Secure Home PC", "pc")
        door = let_in("TrueNAS, for when this PC is off")
        certificate = phones.make_certificate()
        plain = phones.ssl.PEM_cert_to_DER_cert(certificate.read_text())
        mine = {
            "address": told["address"],
            "fingerprint": hashlib.sha256(plain).hexdigest(),
            "token": door["token"],
        }
        hosts = list(cameras.list_cameras().values())
        try:
            answer = ask(link, "/v1/standby/start", {"door": mine, "cameras": hosts})
        except NasError:
            phones.remove({"id": door["id"]})
            raise
        with self._lock:
            # The permit first, so that recording goes on without a break.
            asked_at = time.monotonic()
            self._forget_what_was()
            if answer.get("yours") is True:
                give_permit(PERMIT_SECONDS, asked_at)
            _save(link | {"door": door["id"]})

    def disconnect(self, _body: dict[str, Any]) -> None:
        """The TrueNAS has to know first, or it would take over in a minute."""
        with self._lock:
            link = connection()
            if not link:
                return
            try:
                ask(link, "/v1/standby/end", {})
            except NasError as error:
                now = time.monotonic()
                if now - self._asked_to_stop > FORCE_SECONDS:
                    self._asked_to_stop = now
                    raise NasError(
                        f"{error}. Stop the app there first, because it would take "
                        "over the cameras in a minute. Then click Stop again"
                    ) from error
            with contextlib.suppress(ValueError):
                phones.remove({"id": link.get("door")})
            LINK.unlink(missing_ok=True)
            permit.PERMIT.unlink(missing_ok=True)
            self._forget_what_was()

    def _forget_what_was(self) -> None:
        self.problem = self._alone_since = self._searched_at = None
        self._nowhere = False
        self._asked_to_stop = -float(FORCE_SECONDS)

    # Keeping the permit

    def run(self) -> None:
        while True:
            try:
                pause = self.look()
                _mark()
            # Whatever goes wrong once must not end the renewing.
            except Exception:
                logger.exception("Could not ask the TrueNAS")
                pause = RENEW_SECONDS
            time.sleep(pause)

    def look(self) -> float:
        """Ask once. Returns how long to wait before the next time."""
        with self._lock:
            link = connection()
            if not link or LEAVING.exists():
                return SOON_SECONDS
            asked_at = time.monotonic()
            told = what_to_run()
            question = {
                "holding": holds(),
                "digest": digest(told),
                "known": self._names.digest(),
                "address": (windows.host() or {}).get("address"),
            }
            try:
                answer = ask(link, "/v1/standby", question, ASK_SECONDS)
            except NasError as error:
                if error.status == 401:
                    return self._without_it(asked_at)
                if error.status:  # It is there, and may be using the cameras.
                    self.problem = str(error)
                    return RENEW_SECONDS
                return self._not_there(link, str(error), asked_at)
            self._forget_what_was()
            self.problem = answer.get("problem")
            if answer.get("yours") is not True:
                permit.PERMIT.unlink(missing_ok=True)
                return SOON_SECONDS
            give_permit(PERMIT_SECONDS, asked_at)
        if answer.get("need_cameras") and asked_at - self._sent_at > SYNC_AGAIN_SECONDS:
            self._sent_at = asked_at
            self._start(self._send_list, link, told)
        names, sent = self._names.known, asked_at - self._names_sent_at
        if names and answer.get("need_known") and sent > SYNC_AGAIN_SECONDS * 2:
            self._names_sent_at = asked_at
            self._start(self._names.send, link, names)
        due = asked_at - self._fetched_at > CLIPS_AGAIN_SECONDS
        recorded = answer.get("clips")
        if recorded and recorded != link.get("clips") and due:
            self._start(self._fetch_clips, recorded)
        return RENEW_SECONDS

    @staticmethod
    def _start(work: Any, *words: Any) -> None:
        """Beside the renewing, which must never wait for anything."""
        threading.Thread(target=work, args=words, daemon=True).start()

    def _without_it(self, asked_at: float) -> float:
        """The app there was asked to forget this PC, so it doesn't use the cameras."""
        self.problem = (
            "The TrueNAS no longer knows this PC, so it can't take over. Click Stop, "
            "then connect it again"
        )
        give_permit(PERMIT_SECONDS, asked_at)
        return RENEW_SECONDS

    def _not_there(self, link: dict[str, Any], why: str, asked_at: float) -> float:
        """Look for it everywhere. Without it, this PC runs the cameras alone."""
        now = time.monotonic()
        self.problem = f"{why}, so it can't take over now"
        if not lan_works():
            # It may be this PC that is cut off. The permit then runs out.
            self._alone_since = None
            self._nowhere = False
            return SOON_SECONDS
        if (
            self._searched_at is None
            or not self._nowhere
            or now - self._searched_at >= SEARCH_AGAIN_SECONDS
        ):
            found = search(link["fingerprint"])
            self._searched_at, self._nowhere = time.monotonic(), found is None
            if found:
                if found != link["host"]:
                    logger.info("The TrueNAS has a new address")
                    _save(link | {"host": found})
                return SOON_SECONDS
        if not lan_works():
            self._alone_since = None
            return SOON_SECONDS
        if self._alone_since is None:
            self._alone_since = now
        if holds() or time.monotonic() - self._alone_since >= ALONE_SECONDS:
            give_permit(PERMIT_SECONDS, time.monotonic())
        return RENEW_SECONDS

    # What is passed on

    def _send_list(self, link: dict[str, Any], told: dict[str, Any]) -> None:
        try:
            ask(link, "/v1/standby/cameras", told | {"digest": digest(told)})
        except NasError as error:
            logger.warning("The TrueNAS did not take the cameras: %s", error)

    def _fetch_clips(self, recorded: int) -> None:
        """What the TrueNAS recorded meanwhile, so that it can be found here too."""
        if not self._fetching.acquire(blocking=False):
            return
        try:
            done = self._run_fetching()
        finally:
            self._fetched_at = time.monotonic()
            self._fetching.release()
        if done.returncode == 0:
            with self._lock:
                if link := connection():
                    _save(link | {"clips": recorded})

    @staticmethod
    def _run_fetching() -> subprocess.CompletedProcess:
        return subprocess.run(
            [windows.BRIDGE_PYTHON, "-m", "secure_home.standby_clips"],
            user="secure-home",
            group="secure-home",
            extra_groups=[],
            cwd="/usr/lib/secure-home",
            check=False,
        )


def search(fingerprint: str) -> str | None:
    """Where the TrueNAS is now. Cameras are left alone, to spare their batteries."""
    told = windows.host() or {}
    skip = {told.get("address"), *cameras.list_cameras().values()}
    places = [
        str(address)
        for network in told.get("networks", [])[:2]
        for address in list(ipaddress.ip_network(network).hosts())[:1022]
        if str(address) not in skip
    ]

    def is_it(host: str) -> bool:
        try:
            line, _ = dial(
                host, fingerprint, SEARCH_CONNECT_SECONDS, SEARCH_CONNECT_SECONDS
            )
        except NasError:
            return False
        line.close()
        return True

    with ThreadPoolExecutor(SEARCH_AT_ONCE) as pool:
        for host, found in zip(places, pool.map(is_it, places), strict=True):
            if found:
                pool.shutdown(wait=False, cancel_futures=True)
                return host
    return None


# For the connection to the Windows program, which is a program of its own


def leave() -> None:
    """Let go of the cameras and say so, so that the TrueNAS takes over at once."""
    link = connection()
    if not link:
        return
    LEAVING.touch()
    time.sleep(0.1)  # the other program may be writing a permit right now
    held = holds()
    permit.PERMIT.unlink(missing_ok=True)
    if not held:
        return
    time.sleep(permit.LOOK_SECONDS * 2)  # until the bridge has ended
    with contextlib.suppress(NasError, OSError, http.client.HTTPException):
        ask(link, "/v1/standby/leave", {}, LEAVE_SECONDS)


def stay() -> None:
    LEAVING.unlink(missing_ok=True)


def note_lan(works: bool) -> None:
    told = {"works": works, "at": time.monotonic()}
    files.write_text(LAN, json.dumps(told), 0o644)


standby = Standby()
