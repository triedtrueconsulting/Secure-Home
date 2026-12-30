"""A stand-in for a new camera, with the encrypted login that pytapo uses.

It follows what others published about real cameras. It proves that both sides agree on
the protocol, and nothing about a C410.
"""

import base64
import hashlib
import json
import ssl
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from Crypto.Cipher import AES, PKCS1_v1_5
from Crypto.PublicKey import RSA
from Crypto.Util.Padding import pad, unpad

from tapo_bridge.first_setup import NEW_PASSWORD


def sha(*parts):
    return hashlib.sha256("".join(parts).encode()).hexdigest().upper()


class NewCamera:
    def __init__(
        self, address="127.0.0.1", port=0, *, setup_mode=True, plain_only=False
    ):
        self.password = NEW_PASSWORD
        self.setup_mode, self.plain_only = setup_mode, plain_only
        self.offers_login = True
        self.networks = [
            {"ssid": "Far", "bssid": "02:00:00:00:00:01", "auth": 4, "encryption": 3},
            {
                "ssid": "Cams",
                "bssid": "02:00:00:00:00:02",
                "auth": 4,
                "encryption": 3,
                "rssi": -40,
            },
        ]
        self.key = RSA.generate(1024)
        self.sends_key = True
        self.joined = None
        self.on_join = lambda network: None
        self.motion = "off"
        self.log = []
        self.logins = {}
        camera = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                answer = json.dumps(camera.answer(json.loads(body), self)).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            do_GET = do_POST

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer((address, port), Handler)
        self.server.daemon_threads = True
        with tempfile.TemporaryDirectory() as folder:
            files = [str(Path(folder) / name) for name in ("key", "cert")]
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes"]
                + ["-days", "2", "-subj", "/CN=tapo", "-keyout", files[0]]
                + ["-out", files[1]],
                check=True,
                capture_output=True,
            )
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(files[1], files[0])
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.host = "{}:{}".format(*self.server.server_address)

    def start(self):
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def answer(self, message, request):
        method, params = message.get("method"), message.get("params", {})
        if method == "login":
            return self.login(params)
        if method == "securePassthrough":
            return self.passthrough(params, request)
        if method in ("scanApList", "connectAp", "getConnectStatus"):
            return (
                self.do(method, params) if self.setup_mode else {"error_code": -40401}
            )
        return {"error_code": -40210}

    def login(self, params):
        if not self.offers_login or params.get("encrypt_type") != "3":
            return {"error_code": -40209}
        mine, theirs = "A1B2C3D4E5F60708", params["cnonce"]
        hashed = sha(self.password)
        key = sha(theirs, hashed, mine)
        if "digest_passwd" not in params:
            data = {
                "encrypt_type": ["3"],
                "nonce": mine,
                "device_confirm": key + mine + theirs,
            }
            return {"error_code": -40413, "result": {"data": data}}
        if params["digest_passwd"] != sha(hashed, theirs, mine) + theirs + mine:
            self.log.append("wrong password")
            return {"error_code": -40413, "result": {"data": {"code": -40411}}}
        stok = sha(theirs)[:32]
        self.logins[stok] = [
            hashlib.sha256((kind + theirs + mine + key).encode()).digest()[:16]
            for kind in ("lsk", "ivb")
        ]
        return {"error_code": 0, "result": {"stok": stok, "start_seq": 7}}

    def passthrough(self, params, request):
        key, start = self.logins[request.path.split("stok=")[1].split("/")[0]]
        plain = AES.new(key, AES.MODE_CBC, start).decrypt(
            base64.b64decode(params["request"])
        )
        orders = json.loads(unpad(plain, 16))["params"]["requests"]
        replies = [
            {"method": one["method"]} | self.do(one["method"], one.get("params"), True)
            for one in orders
        ]
        text = json.dumps({"error_code": 0, "result": {"responses": replies}}).encode()
        sent = AES.new(key, AES.MODE_CBC, start).encrypt(pad(text, 16))
        return {
            "error_code": 0,
            "result": {"response": base64.b64encode(sent).decode()},
        }

    def open_(self, text):
        return PKCS1_v1_5.new(self.key).decrypt(base64.b64decode(text), b"?").decode()

    def do(self, method, params, signed_in=False):
        self.log.append(method + (" signed in" if signed_in else ""))
        if signed_in and self.setup_mode and self.plain_only:
            return {"error_code": -40210}
        result = {}
        if method == "scanApList":
            scan = {"ap_list": self.networks}
            if self.sends_key:
                der = self.key.public_key().export_key("DER")
                scan["publicKey"] = base64.b64encode(der).decode()
            result = {"onboarding": {"scan": scan}}
        elif method == "connectAp":
            network = params["onboarding"]["connect"]
            self.joined = network | {"password": self.open_(network["password"])}
            self.on_join(self.joined)
        elif method == "getConnectStatus":
            refused = self.joined and self.joined["password"] == "refused!"
            result = {"onboarding": {"status": -2 if refused else 0}}
        elif method == "changeAdminPassword":
            change = params["user_management"]["change_admin_password"]
            new = self.open_(change["ciphertext"])
            if change["old_passwd"] != sha(self.password) or change["passwd"] != sha(
                new
            ):
                return {"error_code": -40101}
            self.password = new
        elif method == "getDeviceInfo":
            basic = {
                "device_type": "SMART.IPCAMERA",
                "device_model": "C410",
                "sw_version": "1.0",
                "battery_percent": 80,
            }
            result = {"device_info": {"basic_info": basic}}
        elif method == "setDetectionConfig":
            self.motion = params["motion_detection"]["motion_det"]["enabled"]
        else:
            return {"error_code": -40210}
        return {"error_code": 0, "result": result}


if __name__ == "__main__":  # for trying the whole laptop: address, port, program
    camera = NewCamera(sys.argv[1], int(sys.argv[2]), plain_only=True)

    def joined(network):
        print(json.dumps(network), flush=True)

    camera.on_join = joined
    camera.server.serve_forever()
