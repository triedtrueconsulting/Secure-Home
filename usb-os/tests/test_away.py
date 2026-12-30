import json
import tempfile
import time
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

from secure_home import away, files, health, phones

PICTURE = "data:image/png;base64,iVBORw0KGgo="
LINK = {"AuthURL": "https://login.tailscale.com/a/1", "QR": PICTURE}


class AwayTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        self.program = base / "tailscale"
        self.program.touch(0o755)
        self.run = mock.Mock()
        for target, name, value in (
            (files, "WINDOWS", base / "windows.json"),
            (away, "CHOSEN", base / "away.json"),
            (away, "STATE", base / "state"),
            (away, "PROGRAM", str(self.program)),
            (away, "LOOK_SECONDS", 0),
            (away.subprocess, "run", self.run),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.away = away.Away()

    def says(self, state, **me):
        told = {
            "BackendState": state,
            "Self": me,
            "TailscaleIPs": ["fd7a::1", "100.64.0.5"],
        }
        self.run.return_value = mock.Mock(returncode=0, stdout=json.dumps(told))

    def test_off_until_turned_on(self):
        self.assertEqual(self.away.view(), {"state": "off"})
        self.assertEqual(health.away_rows(self.away.view()), [])
        self.away.start({})
        self.run.assert_called_with(
            ["systemctl", "--no-block", "restart", "secure-home-away"], check=True
        )
        self.run.return_value = mock.Mock(returncode=1, stderr="no socket")
        self.assertEqual(self.away.view(), {"state": "starting"})

    def test_on_with_an_end_to_the_sign_in(self):
        self.away.start({})
        ends = datetime.now(UTC) + timedelta(days=5, hours=1)
        me = {"DNSName": "secure-home.tail1.ts.net.", "Online": True}
        self.says("Running", KeyExpiry=ends.isoformat().replace("+00:00", "Z"), **me)
        shown = self.away.view()
        self.assertEqual(
            (shown["state"], shown["address"], shown["days_left"]),
            ("on", "100.64.0.5", 5),
        )
        self.assertIn("alert", health.away_rows(shown)[0])
        self.says("Running", **me)
        self.assertIsNone(self.away.view()["days_left"])
        self.assertTrue(health.away_rows(self.away.view())[0]["good"])
        self.says("Running", **me | {"Online": False})
        self.assertIsNone(health.away_rows(self.away.view())[0]["good"])

    def test_signing_in_and_being_signed_out_later(self):
        # The program prints objects over several lines, one after another.
        self.program.write_text(
            f"#!/bin/sh\ncat <<'END'\nWarning: netfilter=off\n{json.dumps(LINK, indent=2)}\n"
            f"{json.dumps({'BackendState': 'NeedsLogin'}, indent=2)}\nEND\nexec sleep 5\n"
        )
        self.away.start({})
        self.says("NeedsLogin")
        shown = {}
        for _ in range(50):
            shown = self.away.view()
            if "url" in shown:
                break
            time.sleep(0.05)
        self.assertEqual(shown["url"], LINK["AuthURL"])
        self.assertEqual(shown["picture"], PICTURE)
        self.assertEqual(health.away_rows(shown), [])  # it isn't a fault yet
        self.says("Running", Online=True)
        self.away.view()
        self.says("NeedsLogin")
        self.assertIn("alert", health.away_rows(self.away.view())[0])
        self.away.stop({})
        self.assertEqual(self.away.view(), {"state": "off"})

    def test_only_a_real_link_and_picture_are_shown(self):
        self.assertIsNone(away._link({"AuthURL": "javascript:alert(1)"}))
        self.assertIsNone(away._link(["https://"]))
        odd = away._link(LINK | {"QR": "https://elsewhere/picture.png"})
        self.assertEqual(odd, {"url": LINK["AuthURL"]})

    def test_the_address_for_the_phones(self):
        with mock.patch.object(away, "INTERFACE", "lo"):
            self.assertEqual(phones.away_address(), "127.0.0.1")
        with mock.patch.object(away, "INTERFACE", "nothing0"):
            self.assertIsNone(phones.away_address())
        files.write_json(files.WINDOWS, {"away": "100.64.0.9"})
        self.assertEqual(phones.away_address(), "100.64.0.9")
        self.assertEqual(self.away.view(), {"state": "missing"})


if __name__ == "__main__":
    unittest.main()
