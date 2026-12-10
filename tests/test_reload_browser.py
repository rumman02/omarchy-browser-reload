#!/usr/bin/env python3
"""Tests for reload-browser.py: URL matching and window picking.

Run with:  python3 -m unittest discover -s tests
       or:  python3 tests/test_reload_browser.py
"""

import contextlib
import importlib.util
import io
import os
import socket
import unittest
from unittest import mock

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "reload-browser.py")
_spec = importlib.util.spec_from_file_location("reload_browser", SCRIPT)
rb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rb)


class UrlMatchTests(unittest.TestCase):
    TARGET = "https://example.com/users/testuser/dashboard"

    def test_exact(self):
        self.assertTrue(rb.urls_match(self.TARGET, self.TARGET))

    def test_trailing_slash_and_www(self):
        self.assertTrue(
            rb.urls_match(
                self.TARGET,
                "https://www.example.com/users/testuser/dashboard/",
            )
        )

    def test_http_scheme(self):
        self.assertTrue(
            rb.urls_match(
                self.TARGET,
                "http://example.com/users/testuser/dashboard",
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
            rb.urls_match(self.TARGET, "https://other.example.com/users/testuser/dashboard")
        )

    def test_target_query_must_match(self):
        target = self.TARGET + "?tab=active"
        self.assertFalse(rb.urls_match(target, self.TARGET))
        self.assertTrue(rb.urls_match(target, self.TARGET + "?tab=active"))
        self.assertTrue(rb.urls_match(target, self.TARGET + "?tab=active&x=1".replace("&x=1", "")))


class PickWindowTests(unittest.TestCase):
    CLIENTS = [
        {"address": "0x111", "class": "helium", "title": "Other - Helium", "focusHistoryID": 1},
        {"address": "0x222", "class": "helium", "title": "Dashboard - Helium", "focusHistoryID": 0},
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


class SendReloadTests(unittest.TestCase):
    BROWSER = {"address": "0x111", "workspace": {"id": 1}}
    OTHER = {"address": "0x222", "workspace": {"id": 1}}
    OTHER_WS2 = {"address": "0x333", "workspace": {"id": 2}}

    def run_send(self, active, manual=False):
        with mock.patch.object(rb, "active_window", return_value=active) as act, \
            mock.patch.object(rb, "focus_window", return_value=True) as foc, \
            mock.patch.object(rb, "_send_shortcut", return_value=True) as send, \
            mock.patch.object(rb.time, "sleep"):
            result = rb.send_reload(
                self.BROWSER["address"], {}, self.BROWSER, manual=manual
            )
        return result, act, foc, send

    def test_manual_focuses_and_stays(self):
        result, _, foc, send = self.run_send(self.OTHER_WS2, manual=True)
        self.assertTrue(result)
        self.assertEqual([c.args[0] for c in foc.call_args_list], ["0x111"])
        send.assert_called_once()

    def test_auto_same_workspace_borrows_and_restores_focus(self):
        result, _, foc, send = self.run_send(self.OTHER)
        self.assertTrue(result)
        self.assertEqual(
            [c.args[0] for c in foc.call_args_list], ["0x111", "0x222"]
        )
        send.assert_called_once()

    def test_auto_other_workspace_skips_without_focus_steal(self):
        result, _, foc, send = self.run_send(self.OTHER_WS2)
        self.assertEqual(result, "skipped-not-focused")
        foc.assert_not_called()
        send.assert_not_called()

    def test_auto_already_focused_sends_without_restore(self):
        result, _, foc, send = self.run_send(self.BROWSER)
        self.assertTrue(result)
        self.assertEqual([c.args[0] for c in foc.call_args_list], ["0x111"])
        send.assert_called_once()


class WebSocketTests(unittest.TestCase):
    def test_frame_masks_payload(self):
        frame = rb._ws_frame(b"hi", mask_key=b"\x01\x02\x03\x04")
        expected = b"\x81\x82\x01\x02\x03\x04" + bytes([ord("h") ^ 1, ord("i") ^ 2])
        self.assertEqual(frame, expected)

    def test_read_json_reassembles_fragments(self):
        left, right = socket.socketpair()
        with left, right:
            left.settimeout(2)
            part1 = b'{"id":1,"res'
            part2 = b'ult":{}}'
            right.sendall(bytes([0x01, len(part1)]) + part1)
            right.sendall(bytes([0x80, len(part2)]) + part2)
            self.assertEqual(rb._ws_read_json(left, 1), {"id": 1, "result": {}})

    def test_read_json_skips_events_without_matching_id(self):
        left, right = socket.socketpair()
        with left, right:
            left.settimeout(2)
            event = b'{"method":"Page.frameStartedLoading"}'
            reply = b'{"id":1,"result":{}}'
            right.sendall(bytes([0x81, len(event)]) + event)
            right.sendall(bytes([0x81, len(reply)]) + reply)
            self.assertEqual(rb._ws_read_json(left, 1), {"id": 1, "result": {}})


class DevToolsReloadFlowTests(unittest.TestCase):
    def test_chromium_exact_tab_reloads_via_devtools_without_focus(self):
        page = {
            "url": "https://example.com/dashboard",
            "title": "Dash",
            "id": "TAB1",
            "webSocketDebuggerUrl": "ws://127.0.0.1:1/devtools/page/TAB1",
        }
        clients = [{
            "address": "0x111", "class": "helium", "title": "Other - Helium",
            "mapped": True, "focusHistoryID": 1, "workspace": {"id": 1},
        }]
        out = io.StringIO()
        with mock.patch.object(rb, "list_clients", return_value=clients), \
            mock.patch.object(rb, "devtools_pages", return_value=[page]), \
            mock.patch.object(rb, "reload_page_via_devtools", return_value=True) as reload_dt, \
            mock.patch.object(rb, "focus_window") as focus, \
            mock.patch.object(rb, "recent_reload", return_value=False), \
            mock.patch.object(rb, "record_reload") as record, \
            contextlib.redirect_stdout(out):
            rc = rb.main([
                "--browser", "helium",
                "--url", "https://example.com/dashboard",
            ])
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue().strip(), "reloaded-exact")
        reload_dt.assert_called_once_with(page)
        focus.assert_not_called()
        record.assert_called_once_with("helium", "TAB1")


if __name__ == "__main__":
    unittest.main()
