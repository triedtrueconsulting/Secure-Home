"""Full-screen window for the control center: python3 -m secure_home.kiosk"""

import os
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import Gdk, GLib, Gtk, WebKit2  # noqa: E402

HOME = "http://127.0.0.1:8080/"
# The control center, and Frigate inside it
ALLOWED = (HOME, "http://127.0.0.1:5000/", "about:")
RETRY_SECONDS = 3
# Old graphics chips can crash the page again and again. Then draw without them.
CRASHES_BEFORE_SIMPLE_DRAWING = 2


class Kiosk(Gtk.Window):
    def __init__(self) -> None:
        super().__init__(title="Secure-Home")
        data = Path(GLib.get_user_data_dir()) / "secure-home"
        manager = WebKit2.WebsiteDataManager(
            base_data_directory=str(data), base_cache_directory=str(data / "cache")
        )
        self.view = WebKit2.WebView(
            web_context=WebKit2.WebContext.new_with_website_data_manager(manager),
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

        # There is no window manager, so take the whole screen by hand.
        self.set_decorated(False)
        screen = self.get_screen()
        screen.connect("size-changed", self.fill)
        self.fill(screen)
        self.connect("destroy", Gtk.main_quit)
        self.show_all()
        self.view.load_uri(HOME)

    def fill(self, screen: Gdk.Screen) -> None:
        area = screen.get_display().get_monitor(0).get_geometry()
        self.move(area.x, area.y)
        self.set_size_request(area.width, area.height)
        self.resize(area.width, area.height)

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
        self.view.load_uri(HOME)
        return False


if __name__ == "__main__":
    # The accessibility service is not installed; without this GTK waits for it.
    os.environ.setdefault("NO_AT_BRIDGE", "1")
    Kiosk()
    Gtk.main()
