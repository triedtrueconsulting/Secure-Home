"""Full-screen windows for the control center: python3 -m secure_home.kiosk

The laptop's own screen shows the dashboard. A TV on the HDMI port gets a page of its
own that needs no mouse, keyboard or remote.
"""

import os
import subprocess
import time
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import Gdk, GLib, Gtk, WebKit2  # noqa: E402

from . import screens  # noqa: E402

HOME = "http://127.0.0.1:8080/"
TV = f"{HOME}tv"
# The control center, and Frigate inside it
ALLOWED = (HOME, "http://127.0.0.1:5000/", "about:")
RETRY_SECONDS = 3
# Old graphics chips can crash the page again and again. Then draw without them.
CRASHES_BEFORE_SIMPLE_DRAWING = 2


# A TV that is switched on can come and go for a moment, so look twice.
LOOK_SECONDS = 2
TRY_AGAIN_SECONDS = 30
# The dashboard stops its video after 10 minutes without use; then the screen turns off.
SCREEN_OFF_SECONDS = 660
# Tells the script that plays the alert sound to play it on the TV too
TV_MARK = Path(GLib.get_user_runtime_dir()) / "tv"


class Page(Gtk.Window):
    """One page that fills one screen, and comes back by itself after a problem."""

    def __init__(self, context: WebKit2.WebContext, address: str) -> None:
        super().__init__(title="Secure-Home")
        self.address = address
        self.view = WebKit2.WebView(
            web_context=context,
            website_policies=WebKit2.WebsitePolicies(
                autoplay=WebKit2.AutoplayPolicy.ALLOW
            ),
        )
        background = Gdk.RGBA()
        background.parse("#121314")
        self.view.set_background_color(background)
        settings = self.view.get_settings()
        settings.set_enable_developer_extras(False)
        settings.set_enable_webrtc(True)
        self.view.connect("context-menu", lambda *_: True)
        self.view.connect("decide-policy", self.decide)
        self.view.connect("load-failed", self.failed)
        self.crashes = 0
        self.view.connect("web-process-terminated", self.crashed)
        self.add(self.view)
        self.set_decorated(False)
        self.closed = False
        self.connect("destroy", self.close_page)

    def open(self, area: tuple[int, int, int, int]) -> None:
        self.fill(area)
        self.show_all()
        self.view.load_uri(self.address)

    def fill(self, area: tuple[int, int, int, int]) -> None:
        """Take the whole screen by hand, because there is no window manager."""
        x, y, width, height = area
        self.move(x, y)
        self.set_size_request(width, height)
        self.resize(width, height)

    def close_page(self, *_details) -> None:
        self.closed = True

    def decide(self, _view, decision, kind) -> bool:
        if kind == WebKit2.PolicyDecisionType.RESPONSE:
            return False
        address = decision.get_navigation_action().get_request().get_uri()
        if kind == WebKit2.PolicyDecisionType.NAVIGATION_ACTION and address.startswith(
            ALLOWED
        ):
            return False
        decision.ignore()
        return True

    def crashed(self, *_details) -> None:
        self.crashes += 1
        if self.crashes == CRASHES_BEFORE_SIMPLE_DRAWING:
            print("The page keeps crashing, drawing without the graphics chip")
            self.view.get_settings().set_hardware_acceleration_policy(
                WebKit2.HardwareAccelerationPolicy.NEVER
            )
        self.failed()

    def failed(self, *_details) -> bool:
        GLib.timeout_add_seconds(RETRY_SECONDS, self.retry)
        return True

    def retry(self) -> bool:
        if not self.closed:
            self.view.load_uri(self.address)
        return False


class Kiosk:
    def __init__(self) -> None:
        data = Path(GLib.get_user_data_dir()) / "secure-home"
        manager = WebKit2.WebsiteDataManager(
            base_data_directory=str(data), base_cache_directory=str(data / "cache")
        )
        self.context = WebKit2.WebContext.new_with_website_data_manager(manager)
        self.tv: Page | None = None
        self.seen = False
        self.try_after = 0.0
        TV_MARK.unlink(missing_ok=True)
        self.main = Page(self.context, HOME)
        self.main.connect("destroy", Gtk.main_quit)
        self.screen = self.main.get_screen()
        self.screen.connect("size-changed", self.fill)
        self.main.open(self.first_screen())
        GLib.timeout_add_seconds(LOOK_SECONDS, self.look)

    def first_screen(self) -> tuple[int, int, int, int]:
        display = self.screen.get_display()
        area = (display.get_primary_monitor() or display.get_monitor(0)).get_geometry()
        return area.x, area.y, area.width, area.height

    def fill(self, *_details) -> None:
        if self.tv is None:
            self.main.fill(self.first_screen())
            return
        found = look_at_screens("--current")
        own, television = screens.own_screen(found), screens.tv(found)
        if own and own.area:
            self.main.fill(own.area)
        if television and television.area:
            self.tv.fill(television.area)

    def look(self) -> bool:
        """Every few seconds: open or close the TV's page when a TV comes or goes."""
        before, self.seen = self.seen, screens.tv_connected()
        steady = before == self.seen
        if steady and self.seen != bool(self.tv) and time.monotonic() > self.try_after:
            try:
                self.open_tv() if self.seen else self.close_tv()
            except (OSError, subprocess.SubprocessError) as error:
                print(f"Could not change the screens: {error}")
                self.try_after = time.monotonic() + TRY_AGAIN_SECONDS
        return True

    def open_tv(self) -> None:
        orders = screens.arrange(look_at_screens(), use_tv=True)
        if orders is None:
            raise OSError("xrandr does not list both screens")
        found = xrandr(*orders)
        television = screens.tv(found)
        if television is None or television.area is None:
            raise OSError("the TV did not turn on")
        # A TV without a signal can switch itself off, and nobody could turn it on again
        # without a remote. "xset dpms force on" would bring other times back.
        subprocess.run(["xset", "dpms", "0", "0", "0"], timeout=5)
        subprocess.run(["xset", "dpms", "force", "on"], timeout=5)
        self.tv = Page(self.context, TV)
        self.tv.open(television.area)
        self.fill()
        TV_MARK.touch()
        # The keyboard belongs to the window under the pointer.
        own = screens.own_screen(found)
        x, y, width, height = own.area if own and own.area else self.first_screen()
        pointer = self.screen.get_display().get_default_seat().get_pointer()
        pointer.warp(self.screen, x + width // 2, y + height // 2)
        print("A TV is connected")

    def close_tv(self) -> None:
        television, self.tv = self.tv, None
        television.destroy()
        TV_MARK.unlink(missing_ok=True)
        off = str(SCREEN_OFF_SECONDS)
        subprocess.run(["xset", "dpms", off, off, off], timeout=5)
        print("The TV is gone")
        if orders := screens.arrange(look_at_screens(), use_tv=False):
            xrandr(*orders)
        self.fill()


def xrandr(*orders: str) -> list[screens.Output]:
    """Change the screens, and say how they are now."""
    subprocess.run(["xrandr", *orders], check=True, timeout=20, capture_output=True)
    return look_at_screens("--current")


def look_at_screens(*options: str) -> list[screens.Output]:
    listed = subprocess.run(
        ["xrandr", *options], check=True, timeout=20, capture_output=True, text=True
    )
    return screens.outputs(listed.stdout)


if __name__ == "__main__":
    # The accessibility service is not installed; without this GTK waits for it.
    os.environ.setdefault("NO_AT_BRIDGE", "1")
    kiosk = Kiosk()
    Gtk.main()
