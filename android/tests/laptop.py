"""The laptop's side for the app's tests: the real control center and phone service,
with a pretend camera. Takes one order per line, and answers each with one line.
"""

import json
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

from secure_home import alerts, control, files, phones, silent  # noqa: E402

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
    server = phones.PhoneServer(("127.0.0.1", phones.PORT), board)
    serve(server)
    phones.Handler.timeout = 1  # so that an unused connection ends soon
    print("ready", flush=True)
    for line in sys.stdin:
        order, _, rest = line.strip().partition(" ")
        answer = "done"
        if order == "code":
            phones.make_code({})
            answer = phones.view()["code"]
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
            server = phones.PhoneServer(("127.0.0.1", phones.PORT), board)
            serve(server)
        print(answer, flush=True)


if __name__ == "__main__":
    with (
        tempfile.TemporaryDirectory() as folder,
        mock.patch("shutil.chown"),
        mock.patch("subprocess.Popen", start_as_ourselves),
    ):
        main(Path(folder))
