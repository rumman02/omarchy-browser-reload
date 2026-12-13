#!/usr/bin/env python3
"""Hold an idle inhibit while auto-reload is running, then release it.

Omarchy's idle service owns org.freedesktop.ScreenSaver and treats every
outstanding Inhibit as "stay awake": while one is held, its idle cycle is
cancelled, so neither the screensaver nor the lock timer fires. Unlike
Omarchy's own Stay Awake toggle this does not touch the user's
~/.local/state/omarchy/indicators/stay-awake file, and the inhibit dies
with this process — explicitly on SIGTERM/SIGINT via UnInhibit, or
implicitly when the session bus name vanishes (the idle service then
releases everything this caller held).

Prints "inhibited" once the inhibit is held (the bar widget reads it).
Exits 1 with the error on stderr when no inhibit could be taken.
"""

import signal
import sys
import time

try:
    import gi

    gi.require_version("Gio", "2.0")
    from gi.repository import GLib, Gio
except ImportError:  # keep the module importable for tests without PyGObject
    GLib = None
    Gio = None

APP_NAME = "masrufa.browser-reload"
REASON = "Auto-reload is running"
BUS_NAME = "org.freedesktop.ScreenSaver"
BUS_PATH = "/org/freedesktop/ScreenSaver"
BUS_INTERFACE = "org.freedesktop.ScreenSaver"
CALL_TIMEOUT_MS = 5000


class Inhibitor:
    """One ScreenSaver inhibit on a session bus (real or fake in tests)."""

    def __init__(self, bus):
        self._bus = bus
        self.cookie = None

    def inhibit(self):
        if GLib is None:
            raise RuntimeError("PyGObject/Gio is not available")
        result = self._bus.call_sync(
            BUS_NAME,
            BUS_PATH,
            BUS_INTERFACE,
            "Inhibit",
            GLib.Variant("(ss)", (APP_NAME, REASON)),
            GLib.VariantType("(u)"),
            Gio.DBusCallFlags.NONE,
            CALL_TIMEOUT_MS,
            None,
        )
        cookie = result.unpack()[0]
        if not cookie:
            raise RuntimeError("ScreenSaver returned an empty cookie")
        self.cookie = cookie
        return cookie

    def release(self):
        if not self.cookie:
            return
        try:
            self._bus.call_sync(
                BUS_NAME,
                BUS_PATH,
                BUS_INTERFACE,
                "UnInhibit",
                GLib.Variant("(u)", (self.cookie,)),
                None,
                Gio.DBusCallFlags.NONE,
                CALL_TIMEOUT_MS,
                None,
            )
        except Exception:
            pass  # disconnecting also releases it; nothing else to do
        finally:
            self.cookie = None


def main(argv=None):
    if Gio is None:
        print("error:PyGObject/Gio is not available", file=sys.stderr)
        return 1
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    except GLib.Error as exc:
        print(f"error:{exc}", file=sys.stderr)
        return 1

    inhibitor = Inhibitor(bus)
    try:
        inhibitor.inhibit()
    except (GLib.Error, RuntimeError) as exc:
        print(f"error:{exc}", file=sys.stderr)
        return 1
    print("inhibited", flush=True)

    stopped = False

    def _stop(signum, frame):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    while not stopped:
        time.sleep(0.2)

    inhibitor.release()
    return 0


if __name__ == "__main__":
    sys.exit(main())
