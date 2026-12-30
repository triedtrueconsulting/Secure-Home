import tempfile
import unittest
from pathlib import Path

from secure_home import screens

LISTED = """\
Screen 0: minimum 320 x 200, current 1366 x 768, maximum 16384 x 16384
eDP-1 connected primary 1366x768+0+0 (normal left inverted right) 344mm x 194mm
   1366x768      60.00*+  40.00
   1280x720      60.00
HDMI-1 connected (normal left inverted right x axis y axis)
   3840x2160     30.00 +  25.00
   1920x1080i    60.00
   1920x1080     60.00    50.00
   1280x720      60.00
DP-1 disconnected (normal left inverted right x axis y axis)
"""


class ScreensTest(unittest.TestCase):
    def connected(self, **states):
        with tempfile.TemporaryDirectory() as folder:
            for name, state in states.items():
                connector = Path(folder) / f"card1-{name.replace('_', '-')}"
                connector.mkdir()
                (connector / "status").write_text(f"{state}\n")
            return screens.tv_connected(Path(folder))

    def test_notices_a_tv(self):
        self.assertTrue(self.connected(eDP_1="connected", HDMI_A_1="connected"))
        self.assertFalse(self.connected(eDP_1="connected", HDMI_A_1="disconnected"))
        self.assertFalse(self.connected(eDP_1="connected", DP_1="connected"))
        self.assertFalse(self.connected())

    def test_only_screen_of_a_computer_keeps_the_dashboard(self):
        self.assertFalse(self.connected(HDMI_A_1="connected"))
        self.assertFalse(self.connected(eDP_1="disconnected", HDMI_A_1="connected"))

    def test_reads_xrandr(self):
        own, television, other = screens.outputs(LISTED)
        self.assertEqual((own.name, own.area), ("eDP-1", (0, 0, 1366, 768)))
        self.assertEqual((television.connected, television.area), (True, None))
        self.assertIn("1920x1080", television.modes)
        self.assertFalse(other.connected)

    def test_tv_stands_next_to_the_laptop_and_is_never_4k(self):
        orders = " ".join(screens.arrange(screens.outputs(LISTED), use_tv=True))
        self.assertIn("--output HDMI-1 --mode 1920x1080 --right-of eDP-1", orders)
        self.assertIn("--output eDP-1 --auto --primary --pos 0x0", orders)
        self.assertIn("--output DP-1 --off", orders)

    def test_tv_with_unusual_sizes_uses_its_own(self):
        listed = LISTED.replace("1920x1080 ", "1360x768 ")
        listed = listed.replace("1280x720 ", "1024x768 ")
        orders = " ".join(screens.arrange(screens.outputs(listed), use_tv=True))
        self.assertIn("--output HDMI-1 --auto --right-of eDP-1", orders)

    def test_laptop_alone_again(self):
        orders = " ".join(screens.arrange(screens.outputs(LISTED), use_tv=False))
        self.assertIn("--output HDMI-1 --off", orders)

    def test_nothing_changes_without_both_screens(self):
        found = screens.outputs(
            LISTED.replace("HDMI-1 connected", "HDMI-1 disconnected")
        )
        self.assertIsNone(screens.arrange(found, use_tv=True))
        self.assertIsNone(screens.arrange([], use_tv=False))


if __name__ == "__main__":
    unittest.main()
