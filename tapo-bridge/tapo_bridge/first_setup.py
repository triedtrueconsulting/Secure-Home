"""Set up a new Tapo camera without the Tapo app: python -m tapo_bridge.first_setup

Reads one JSON order from standard input, so that no password is in the list of
programs, and prints a JSON answer. A new camera makes an open Wi-Fi of its own, and
this computer has to be on it for "look" and "join". "claim" comes afterwards, once the
camera is on the owner's Wi-Fi.

Nobody has published this for a C410. The calls come from people who watched the Tapo
app set up other models:
https://github.com/kennedn/tapo-onboarding (TC70)
https://github.com/themacadocious/tapo-cloudless-setup (C217)
"""

import base64
import contextlib
import hashlib
import json
import logging
import secrets
import sys
import time
from typing import Any

import requests
import urllib3
from Crypto.Cipher import PKCS1_v1_5
from Crypto.PublicKey import RSA
from pytapo import Tapo
from pytapo.transport.pytapo.TlsAdapter import TlsAdapter

from .camera import find_value

logger = logging.getLogger(__name__)

# Every new camera with this login has the same password until it is set up. Published.
NEW_PASSWORD = "TPL075526460603"
# The Tapo app's own key, for cameras that don't send one. Published.
APP_KEY = (
    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQC4D6i0oD/Ga5qb//RfSe8MrPVI"
    "rMIGecCxkcGWGj9kxxk74qQNq8XUuXoy2PczQ30BpiRHrlkbtBEPeWLpq85tfubT"
    "UjhBz1NPNvWrC88uaYVGvzNpgzZOqDC35961uPTuvdUa8vztcUQjEZy16WbmetRj"
    "URFIiWJgFCmemyYVbQIDAQAB"
)
SCAN = {"onboarding": {"scan": {}}}
# WPA2 with AES, in the numbers that the cameras use. Only for a network that the
# camera did not list, because its name is hidden.
WPA2, AES = 4, 3
TIMEOUT = 15
JOIN_SECONDS = 40
ASK_SECONDS = 2


class SetupError(Exception):
    """The camera did not do it, with a reason to show."""


def _hash(*parts: str) -> str:
    return hashlib.sha256("".join(parts).encode()).hexdigest().upper()


def ask(host: str, message: dict[str, Any], timeout: float = TIMEOUT) -> dict[str, Any]:
    """Send a message without signing in. Only setup calls are answered."""
    with requests.Session() as session:
        session.mount("https://", TlsAdapter())
        reply = session.post(
            f"https://{host}", json=message, verify=False, timeout=timeout
        )
    answer = reply.json()
    if not isinstance(answer, dict):
        raise ValueError("Not an answer of a camera")
    return answer


def which_password(host: str, candidates: list[str]) -> tuple[str | None, Any]:
    """The one of these that the camera has, and the kinds of login it offers.

    The camera proves first that it knows its password, so one question is enough, no
    password is sent, and the camera doesn't count a wrong one.
    """
    mine = secrets.token_hex(8).upper()
    answer = ask(
        host,
        {
            "method": "login",
            "params": {"cnonce": mine, "encrypt_type": "3", "username": "admin"},
        },
    )
    kinds = find_value(answer, "encrypt_type")
    nonce, proof = find_value(answer, "nonce"), find_value(answer, "device_confirm")
    if not (isinstance(nonce, str) and isinstance(proof, str)):
        return None, kinds
    for password in candidates:
        if proof == _hash(mine, _hash(password), nonce) + nonce + mine:
            return password, kinds
    return None, kinds


class Setup:
    """The setup calls, signed in where the camera allows it and plain otherwise."""

    def __init__(self, host: str, password: str | None) -> None:
        self.host = host
        self.password = password
        self.problems: dict[str, str] = {}
        self.plain = password is None
        self._tapo: Tapo | None = None

    def signed_in(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if self._tapo is None:
            self._tapo = Tapo(
                self.host, "admin", self.password, cloudPassword=self.password
            )
        return self._tapo.executeFunction(method, params)

    def scan(self) -> tuple[list[dict[str, Any]], str | None]:
        """The networks the camera sees, and its key for passwords."""
        if not self.plain:
            try:
                return self._read(self.signed_in("scanApList", SCAN))
            # pytapo raises plain Exception for most camera errors
            except Exception as error:
                self.problems["signed in"] = _short(error)
        try:
            found = self._read(ask(self.host, {"method": "scanApList", "params": SCAN}))
        except (requests.RequestException, ValueError, SetupError) as error:
            self.problems["plain"] = _short(error)
            raise SetupError("The camera did not list the networks it sees") from None
        self.plain = True
        return found

    def _read(self, answer: dict[str, Any]) -> tuple[list[dict[str, Any]], str | None]:
        listed = find_value(answer, "ap_list")
        if not isinstance(listed, list):
            raise SetupError(f"error {answer.get('error_code')}")
        key = find_value(answer, "public_key") or find_value(answer, "publicKey")
        return [one for one in listed if isinstance(one, dict)], key or None

    def connect(self, network: dict[str, Any]) -> None:
        params = {"onboarding": {"connect": network}}
        if self.plain:
            answer = ask(self.host, {"method": "connectAp", "params": params})
            if answer.get("error_code", 0) != 0:
                raise SetupError(f"error {answer['error_code']}")
        else:
            self.signed_in("connectAp", params)

    def close(self) -> None:
        if self._tapo is not None:
            with contextlib.suppress(Exception):
                self._tapo.close()


def _short(error: Exception) -> str:
    return f"{type(error).__name__}: {error}"[:200]


def encrypt(text: str, key: str | None) -> str:
    """With the camera's own key, or the one in the Tapo app if it sent none."""
    try:
        own = RSA.import_key(
            key if key and "BEGIN" in key else base64.b64decode(key or APP_KEY)
        )
    except (ValueError, IndexError, TypeError):
        raise SetupError("The camera sent a key that can't be read") from None
    return base64.b64encode(PKCS1_v1_5.new(own).encrypt(text.encode())).decode()


def look(host: str, wanted: list[str] | None = None) -> dict[str, Any]:
    """What a camera in setup mode offers. Changes nothing on it.

    The names of other people's networks stay out of the answer.
    """
    password, kinds = which_password(host, [NEW_PASSWORD])
    setup = Setup(host, password)
    report: dict[str, Any] = {
        "logins": kinds,
        "new": password is not None,
        "model": None,
        "firmware": None,
        "networks": None,
        "sees": {},
        "key": False,
    }
    try:
        try:
            networks, key = setup.scan()
        except SetupError:
            pass
        else:
            report["networks"] = len(networks)
            report["key"] = key is not None
            report["sees"] = {
                name: any(one.get("ssid") == name for one in networks)
                for name in wanted or []
            }
        report["scan"] = "plain" if setup.plain else "signed in"
        if password:
            try:
                info = setup.signed_in(
                    "getDeviceInfo", {"device_info": {"name": ["basic_info"]}}
                )
                report["model"] = find_value(info, "device_model")
                report["firmware"] = find_value(info, "sw_version")
            except Exception as error:
                setup.problems["information"] = _short(error)
    finally:
        setup.close()
    report["problems"] = setup.problems
    return report


def choose(networks: list[dict[str, Any]], target: dict[str, Any]) -> dict[str, Any]:
    """The camera's own entry for the network to join. The strongest, if several."""
    name, bssid = target["ssid"], (target.get("bssid") or "").upper()

    def strength(one: dict[str, Any]) -> float:
        rssi = one.get("rssi")
        return rssi if isinstance(rssi, (int, float)) else -200

    named = [one for one in networks if one.get("ssid") == name]
    if named:
        return max(named, key=strength)
    for one in networks:  # a hidden one is listed without its name, if at all
        address = str(one.get("bssid", "")).upper().replace("-", ":")
        if bssid and not one.get("ssid") and address == bssid:
            return one | {"ssid": name}
    if bssid:
        return {
            "ssid": name,
            "bssid": bssid,
            "auth": WPA2,
            "encryption": AES,
            "rssi": -50,
        }
    raise SetupError(f"The camera does not see {name}. Bring it closer, and try again")


def join(host: str, target: dict[str, Any]) -> dict[str, Any]:
    """Send a camera in setup mode to the owner's Wi-Fi."""
    password, _kinds = which_password(host, [NEW_PASSWORD])
    setup = Setup(host, password)
    try:
        networks, key = setup.scan()
        network = choose(networks, target) | {
            "unique_key": 1,
            "password": encrypt(target["password"], key),
        }
        try:
            setup.connect(network)
        except requests.RequestException:
            logger.info("No answer to the order, as happens when the camera leaves")
        # pytapo passes on its own kinds, and plain Exception for a refusal
        except Exception as error:
            if "Error:" in str(error) or isinstance(error, SetupError):
                raise SetupError(
                    f"The camera refused the Wi-Fi ({_short(error)})"
                ) from None
            logger.info("No clear answer to the order: %s", _short(error))
    finally:
        setup.close()
    return {"left": _wait_until_gone(host)}


def _wait_until_gone(host: str) -> bool:
    """Whether the setup Wi-Fi went away, which cameras do once they have joined."""
    question = {
        "method": "getConnectStatus",
        "params": {"onboarding": {"get_connect_status": {}}},
    }
    end = time.monotonic() + JOIN_SECONDS
    while time.monotonic() < end:
        time.sleep(ASK_SECONDS)
        try:
            status = find_value(ask(host, question, 5), "status")
        except (requests.RequestException, ValueError):
            return True
        if status == -2:  # the password is wrong, or the network has no internet
            raise SetupError(
                "The camera could not join that Wi-Fi. A new camera also needs the "
                "internet there"
            )
    return False


def claim(host: str, new: str) -> dict[str, Any]:
    """Give a camera that has just joined a password, and turn on motion detection."""
    has, _kinds = which_password(host, [new, NEW_PASSWORD])
    if has is None:
        raise SetupError(
            "The camera has another password already, or a login that is not known here"
        )
    if has != new:
        setup = Setup(host, has)
        try:
            try:
                _networks, key = setup.scan()
            except SetupError:
                key = None
            change = {
                "encrypt_type": "3",
                "secname": "root",
                "username": "admin",
                "passwd": _hash(new),
                "old_passwd": _hash(has),
                "ciphertext": encrypt(new, key),
            }
            setup.signed_in(
                "changeAdminPassword",
                {"user_management": {"change_admin_password": change}},
            )
        except SetupError:
            raise
        except Exception as error:  # pytapo's own kind
            raise SetupError(
                f"The camera did not take the new password ({_short(error)})"
            ) from None
        finally:
            setup.close()
        if which_password(host, [new])[0] is None:
            raise SetupError("The camera did not take the new password")
    return _finish(host, new)


def _finish(host: str, password: str) -> dict[str, Any]:
    """The same sign-in that the bridge uses, which shows whether it will work."""
    tapo = None
    try:
        tapo = Tapo(host, "admin", password, cloudPassword=password)
        info = tapo.getBasicInfo()
        try:
            tapo.setMotionDetection(True)
            motion = True
        except Exception as error:
            logger.warning("Motion detection: %s", _short(error))
            motion = False
    except Exception as error:
        raise SetupError(
            f"The camera has its password, but refuses the sign-in ({_short(error)})"
        ) from None
    finally:
        if tapo is not None:
            with contextlib.suppress(Exception):
                tapo.close()
    return {
        "model": find_value(info, "device_model"),
        "battery": find_value(info, "battery_percent"),
        "motion": motion,
    }


def act(order: dict[str, Any]) -> dict[str, Any]:
    actions = {"look": look, "join": join, "claim": claim}
    action = actions[order.pop("action")]
    try:
        return action(**order)
    except SetupError as error:
        return {"error": str(error)}
    except (requests.RequestException, ValueError) as error:
        logger.warning("%s", _short(error))
        return {"error": "The camera did not answer. Try again beside this computer"}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    urllib3.disable_warnings()  # cameras sign their own certificates
    print(json.dumps(act(json.load(sys.stdin))))
