#!/usr/bin/env python3
"""Tests for reload-browser.py: URL matching and window picking.

Run with:  python3 -m unittest discover -s tests
       or:  python3 tests/test_reload_browser.py
"""

import importlib.util
import os
import unittest

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "reload-browser.py")
_spec = importlib.util.spec_from_file_location("reload_browser", SCRIPT)
rb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rb)


class UrlMatchTests(unittest.TestCase):
    TARGET = "https://example.com/users/testuser/seller_dashboard"

    def test_exact(self):
        self.assertTrue(rb.urls_match(self.TARGET, self.TARGET))

    def test_trailing_slash_and_www(self):
        self.assertTrue(
            rb.urls_match(
                self.TARGET,
                "https://www.example.com/users/testuser/seller_dashboard/",
            )
        )

    def test_http_scheme(self):
        self.assertTrue(
            rb.urls_match(
                self.TARGET,
                "http://example.com/users/testuser/seller_dashboard",
            )
        )

    def test_query_ignored_when_target_has_none(self):
        self.assertTrue(rb.urls_match(self.TARGET, self.TARGET + "?ref=nav#top"))

    def test_other_path(self):
        self.assertFalse(
            rb.urls_match(self.TARGET, "https://example.com/users/testuser/orders")
        )

    def test_other_host(self):
        self.assertFalse(
            rb.urls_match(self.TARGET, "https://other.example.com/users/testuser/seller_dashboard")
        )

    def test_target_query_must_match(self):
        target = self.TARGET + "?tab=active"
        self.assertFalse(rb.urls_match(target, self.TARGET))
        self.assertTrue(rb.urls_match(target, self.TARGET + "?tab=active"))
        self.assertTrue(rb.urls_match(target, self.TARGET + "?tab=active&x=1".replace("&x=1", "")))


class PickWindowTests(unittest.TestCase):
    CLIENTS = [
        {"address": "0x111", "class": "helium", "title": "Other - Helium", "focusHistoryID": 1},
        {"address": "0x222", "class": "helium", "title": "Freelancer dashboard - Helium", "focusHistoryID": 0},
        {"address": "0x333", "class": "foot", "title": "Terminal", "focusHistoryID": 2},
    ]

    def test_picks_matching_class_and_focused(self):
        window = rb.pick_window(self.CLIENTS, {"helium"})
        self.assertEqual(window["address"], "0x222")

    def test_preferred_title_wins(self):
        window = rb.pick_window(self.CLIENTS, {"helium"}, preferred_title="Other")
        self.assertEqual(window["address"], "0x111")

    def test_no_matching_class(self):
        self.assertIsNone(rb.pick_window(self.CLIENTS, {"firefox"}))


class AddressValidationTests(unittest.TestCase):
    def test_valid(self):
        self.assertTrue(rb.ADDRESS_RE.match("0x55dac974ddf0"))

    def test_rejects_shell_syntax(self):
        self.assertFalse(rb.ADDRESS_RE.match("0x1; rm -rf /"))
        self.assertFalse(rb.ADDRESS_RE.match("class:helium"))


if __name__ == "__main__":
    unittest.main()
