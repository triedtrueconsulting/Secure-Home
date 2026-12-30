"""The laptop's side for the app's tests: the real control center and phone service,
with a pretend camera. Takes one order per line, and answers each with one line.

With THROUGH=truenas the app connects to the real command center for TrueNAS instead,
which gets everything from that laptop.
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).parents[2]
sys.path[:0] = [str(ROOT / "usb-os"), str(ROOT / "tapo-bridge")]
sys.path.append(str(ROOT / "truenas/command"))

from secure_home import alerts, control, files, phones, silent  # noqa: E402

THROUGH_TRUENAS = os.environ.get("THROUGH") == "truenas"
LAPTOP_PORT = 18790 if THROUGH_TRUENAS else phones.PORT
CAMERAS = ("driveway", "north_gate", "yard")


class Bridge(BaseHTTPRequestHandler):
    """The Tapo bridge, with a test picture in place of a camera."""

    video = b""

    def do_GET(self) -> None:
        if self.path == "/status":
            body = json.dumps({"driveway": {"battery": 83}, "yard": {"battery": 41}})
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body.encode())
        elif self.path == "/live/yard.ts":
            self.send_error(503, explain="The battery is nearly empty.")
        else:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(self.video)

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_error(503, explain="The battery is at 12%, too low to play sounds")

    def log_message(self, *_: object) -> None:
        pass


def film(path: Path, seconds: int, color: str) -> None:
    picture = f"testsrc2=s=1280x720:r=15,hue=h={color}"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi"]
        + ["-i", picture, "-t", str(seconds), "-c:v", "libx264", "-g", "30"]
        + ["-tune", "zerolatency", str(path)],
        check=True,
    )


def serve(server: ThreadingHTTPServer) -> None:
    threading.Thread(target=server.serve_forever, daemon=True).start()


def start_as_ourselves(command: list[str], **options: object) -> subprocess.Popen:
    for name in ("user", "group", "extra_groups"):  # they don't exist here
        options.pop(name, None)
    if "alsa" in command:  # nor does a speaker
        command = ["sleep", "0.5"]
    return real_popen(command, **options)


real_popen = subprocess.Popen


class TrueNas:
    """The command center, connected to the laptop and in its place for the app."""

    def __init__(self, base: Path) -> None:
        import center
        import phone_service

        self.center, self.service, self.base = center, phone_service, base
        center.LAPTOP_PORT = LAPTOP_PORT
        center.HOME_NETWORKS = [center.ipaddress.ip_network("127.0.0.0/8")]
        center.print = phone_service.print = lambda *_: None
        phone_service.TUNNEL = base / "tunnel.json"
        self.page = center.Center(("127.0.0.1", 0), base)
        self.page.laptop.use(center.pair("127.0.0.1", new_code(phones)), False)
        self.page.laptop.start()
        while not self.page.laptop.view()["connected"]:
            time.sleep(0.05)
        self.answer()

    def answer(self) -> None:
        self.server = self.service.PhoneServer(("127.0.0.1", phones.PORT), self.page)
        serve(self.server)

    def code(self) -> str:
        self.page.phones.make_code()
        return self.page.phones.view()["code"]

    def away(self, address: str) -> None:
        status = {"BackendState": "Running", "TailscaleIPs": [address]}
        self.service.TUNNEL_NETWORK = self.center.ipaddress.ip_network("0.0.0.0/0")
        self.service.TUNNEL.write_text(json.dumps(status))

    def remove(self) -> None:
        for phone in self.page.phones.view()["phones"]:
            self.page.phones.remove(phone["id"])

    def stranger(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        other = self.base / "other"
        other.mkdir()
        self.page = self.center.Center(("127.0.0.1", 0), other)
        self.answer()


def new_code(service: object) -> str:
    service.make_code({})
    return service.view()["code"]


def main(base: Path) -> None:
    for name in ("ETC", "STATE", "RUN", "DATA"):
        setattr(files, name, base)
    for name in ("SETTINGS", "TAPO_CONFIG", "WIFI_LOG", "WIFI_NOW", "WIFI_EVENTS"):
        setattr(files, name, base / f"{name.lower()}.json")
    files.WINDOWS = base / "windows.json"
    files.CLIPS = base / "clips"
    alerts.APP = base / "alerts"
    alerts.APP.mkdir()
    alerts.SETTINGS = files.SETTINGS
    silent.PATH = base / "silent.json"
    phones.FOLDER, phones.CODE = base / "phones", base / "code.json"
    phones.FOLDER.mkdir()
    found = {name: {"host": "192.0.2.1"} for name in CAMERAS}
    files.TAPO_CONFIG.write_text(json.dumps({"cameras": found}))
    now = int(time.time())
    for number, camera in enumerate(CAMERAS[:2]):
        folder = files.CLIPS / camera / "played"
        folder.mkdir(parents=True)
        start = now - 600 * (number + 1)
        film(folder / f"{start}-{start + 3}.mp4", 3, str(120 * number))
    film(base / "live.ts", 4, "0")
    Bridge.video = (base / "live.ts").read_bytes()
    serve(ThreadingHTTPServer(("127.0.0.1", 8710), Bridge))
    serve(ThreadingHTTPServer(control.ADDRESS, control.Handler))
    board = phones.AlertBoard(alerts.APP)
    threading.Thread(target=board.run, daemon=True).start()
    server = phones.PhoneServer(("127.0.0.1", LAPTOP_PORT), board)
    serve(server)
    phones.Handler.timeout = 1  # so that an unused connection ends soon
    nas = None
    if THROUGH_TRUENAS:
        (base / "nas").mkdir()
        nas = TrueNas(base / "nas")
        nas.service.PhoneHandler.timeout = 1
    print("ready", flush=True)
    for line in sys.stdin:
        order, _, rest = line.strip().partition(" ")
        answer = "done"
        if nas and order == "code":
            answer = nas.code()
        elif nas and order == "away":
            nas.away(rest)
        elif nas and order == "remove":
            nas.remove()
        elif nas and order == "stranger":
            nas.stranger()
        elif order == "code":
            answer = new_code(phones)
        elif order == "alert":
            alerts.send(**json.loads(rest))
        elif order == "silent":
            silent.set(rest == "on")
        elif order == "away":  # what the Windows app says about the PC
            told = {"address": None, "networks": [], "away": rest}
            files.write_json(files.WINDOWS, told)
        elif order == "remove":
            for phone in phones.view()["phones"]:
                phones.remove(phone)
        elif order == "stranger":  # another laptop at the same address
            server.shutdown()
            server.server_close()
            (phones.FOLDER / "laptop.pem").unlink()
            server = phones.PhoneServer(("127.0.0.1", LAPTOP_PORT), board)
            serve(server)
        print(answer, flush=True)


if __name__ == "__main__":
    with (
        tempfile.TemporaryDirectory() as folder,
        mock.patch("shutil.chown"),
        mock.patch("subprocess.Popen", start_as_ourselves),
    ):
        main(Path(folder))
