#!/usr/bin/env python3
"""Tests for keep-awake.py: inhibit/release against a fake session bus.

Run with:  python3 -m unittest discover -s tests
"""

import importlib.util
import os
import unittest

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "keep-awake.py")
_spec = importlib.util.spec_from_file_location("keep_awake", SCRIPT)
ka = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ka)


class FakeResult:
    def __init__(self, value):
        self._value = value

    def unpack(self):
        return (self._value,)


class FakeBus:
    def __init__(self, cookie=42):
        self.cookie = cookie
        self.calls = []

    def call_sync(self, name, path, interface, method, params, reply_type, flags, timeout, cancellable):
        self.calls.append((name, path, interface, method, params.unpack()))
        return FakeResult(self.cookie)


@unittest.skipIf(ka.GLib is None, "PyGObject/Gio is not available")
class InhibitorTests(unittest.TestCase):
    def test_inhibit_returns_cookie(self):
        bus = FakeBus(cookie=7)
        inhibitor = ka.Inhibitor(bus)
        self.assertEqual(inhibitor.inhibit(), 7)
        self.assertEqual(inhibitor.cookie, 7)
        name, path, interface, method, params = bus.calls[0]
        self.assertEqual(name, "org.freedesktop.ScreenSaver")
        self.assertEqual(interface, "org.freedesktop.ScreenSaver")
        self.assertEqual(method, "Inhibit")
        self.assertEqual(params, (ka.APP_NAME, ka.REASON))

    def test_release_uninhibits_once(self):
        bus = FakeBus(cookie=9)
        inhibitor = ka.Inhibitor(bus)
        inhibitor.inhibit()
        inhibitor.release()
        inhibitor.release()  # second release is a no-op
        methods = [call[3] for call in bus.calls]
        self.assertEqual(methods, ["Inhibit", "UnInhibit"])
        self.assertEqual(bus.calls[1][4], (9,))
        self.assertIsNone(inhibitor.cookie)

    def test_empty_cookie_is_an_error(self):
        inhibitor = ka.Inhibitor(FakeBus(cookie=0))
        with self.assertRaises(RuntimeError):
            inhibitor.inhibit()
        self.assertIsNone(inhibitor.cookie)


if __name__ == "__main__":
    unittest.main()
