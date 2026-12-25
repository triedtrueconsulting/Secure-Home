import configparser
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from secure_home import camera_net

IW = """Wiphy phy0
\tSupported interface modes:
\t\t * managed
{extra}\t\t * monitor
\tBand 1:
\tvalid interface combinations:
\t\t * #{{ managed }} <= 1, #{{ AP }} <= 1
"""


class CameraNetTest(unittest.TestCase):
    def test_reads_whether_the_card_can_be_an_access_point(self):
        self.assertTrue(camera_net.can_make_network(IW.format(extra="\t\t * AP\n")))
        self.assertFalse(
            camera_net.can_make_network(IW.format(extra="\t\t * AP/VLAN\n"))
        )
        self.assertFalse(camera_net.can_make_network(""))

    def test_calls_cameras_from_the_first_address(self):
        settings = {
            "kind": "wifi",
            "interface": "wlan0",
            "name": "Farm; 1",
            "password": "x" * 12,
        }
        parser = configparser.ConfigParser(interpolation=None)
        parser.read_string(camera_net.connection_file(settings))
        self.assertEqual(parser["ipv4"]["address1"], "10.42.0.2/24")
        self.assertEqual(parser["wifi"]["ssid"], "70;97;114;109;59;32;49;")

    def test_a_cut_off_line_in_the_address_list_is_skipped(self):
        with tempfile.TemporaryDirectory() as folder:
            leases = Path(folder) / "leases"
            leases.write_text("1 aa:bb:cc:00:00:01 10.42.0.50 *\n\n1 aa:bb")
            with mock.patch.object(camera_net, "LEASES", leases):
                self.assertEqual(len(camera_net.connected()), 1)

    def test_reserving_an_address(self):
        with tempfile.TemporaryDirectory() as folder:
            leases, reserved = Path(folder, "leases"), Path(folder, "reserved")
            leases.write_text("99 aa:bb:cc:dd:ee:01 10.42.0.60 C425 *\n")
            reserved.write_text(
                "aa:bb:cc:dd:ee:01,10.42.0.99\naa:bb:cc:dd:ee:02,10.42.0.60\n"
            )
            with (
                mock.patch.object(camera_net, "LEASES", leases),
                mock.patch.object(camera_net, "RESERVED", reserved),
                mock.patch("subprocess.run"),
            ):
                camera_net.reserve("10.42.0.61")  # not a known device
                camera_net.reserve("10.42.0.60")
            self.assertEqual(reserved.read_text(), "aa:bb:cc:dd:ee:01,10.42.0.60\n")

    def test_other_computers_stay_out_of_reach_with_internet_on(self):
        with mock.patch.object(camera_net, "load", return_value={"interface": "wl0"}):
            rules = camera_net.firewall(True)
        private = rules.index("192.168.0.0/16")
        self.assertIn("reject", rules[private : rules.index("\n", private)])
        self.assertLess(private, rules.index("iifname @cameras accept"))
        self.assertIn('oifname "secure-home" tcp dport 8971 accept', rules)

    def test_suggested_password_is_accepted(self):
        with (
            mock.patch.object(camera_net, "find_wifi_card", return_value=("wlan0", "")),
            mock.patch("subprocess.run"),
            mock.patch.object(camera_net.files, "write_text"),
        ):
            camera_net.save("wifi", "Farm", camera_net.suggest_password())
            with self.assertRaises(ValueError):
                camera_net.save("wifi", "Farm", "short")


if __name__ == "__main__":
    unittest.main()
