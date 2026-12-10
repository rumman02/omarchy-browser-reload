#!/usr/bin/env python3
"""Reload a browser window with Ctrl+R, best-effort checking the target URL.

Prints exactly one status token (the bar widget in BarWidget.qml reads the
last line):

    reloaded-exact        tab URL was verified via DevTools and that tab reloaded
    reloaded-active       browser did not expose its URL; active tab reloaded
    skipped-url-mismatch  DevTools answered, but no tab is at the target URL
    skipped-not-focused   auto-reload only: browser is not the focused window
                          and is not on the focused window's workspace
    skipped-duplicate     same window was reloaded moments ago (cooldown)
    no-window             no window for the selected browser
    error:<detail>        something failed

--dry-run prefixes the success tokens with "dry-run-" and sends nothing.

URL checking is best effort: Chromium-based browsers only expose their tab
URLs when launched with a DevTools port (DevToolsActivePort file). When that
information is available the match is strict; when it is not, the selected
browser's active tab is reloaded and reported as reloaded-active.

For Chromium-family browsers a verified tab is reloaded over DevTools
(Page.reload), which works even when the tab is in the background or the
browser is unfocused. Other browsers fall back to Ctrl+R on the active tab.
"""

import argparse
import base64
import glob
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request

BROWSERS = {
    "helium": {
        "classes": {"helium"},
        "devtools": [
            "~/.config/net.imput.helium/DevToolsActivePort",
            "~/.config/net.imput.helium/Default/DevToolsActivePort",
        ],
    },
    "chromium": {
        "classes": {"chromium", "chromium-browser"},
        "devtools": [
            "~/.config/chromium/DevToolsActivePort",
            "~/.config/chromium/Default/DevToolsActivePort",
        ],
    },
    "chrome": {
        "classes": {"google-chrome", "google-chrome-stable", "chrome"},
        "devtools": [
            "~/.config/google-chrome/DevToolsActivePort",
            "~/.config/google-chrome/Default/DevToolsActivePort",
        ],
    },
    "brave": {
        "classes": {"brave-browser", "brave"},
        "devtools": [
            "~/.config/BraveSoftware/Brave-Browser/DevToolsActivePort",
            "~/.config/BraveSoftware/Brave-Browser/Default/DevToolsActivePort",
        ],
    },
    "firefox": {
        "classes": {"firefox", "org.mozilla.firefox"},
        "devtools": ["~/.mozilla/firefox/*/DevToolsActivePort"],
    },
    "zen": {
        "classes": {"zen", "zen-alpha"},
        "devtools": [
            "~/.zen/*/DevToolsActivePort",
            "~/.config/zen/*/DevToolsActivePort",
        ],
    },
}

ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]+$")
# Browsers whose DevTools endpoint speaks Chrome DevTools Protocol, so a
# specific tab can be reloaded with Page.reload (background tabs included).
CHROMIUM_FAMILY = {"helium", "chromium", "chrome", "brave"}
DEFAULT_COOLDOWN_SECONDS = 10
MAX_URL_LENGTH = 2048


def hypr_env():
    """Environment for hyprctl, recovering the instance signature if unset.

    The bar widget normally runs inside the graphical session and already
    has HYPRLAND_INSTANCE_SIGNATURE; over plain SSH it may not, so fall back
    to the newest socket under /run/user/<uid>/hypr/.
    """
    env = dict(os.environ)
    if not env.get("XDG_RUNTIME_DIR"):
        env["XDG_RUNTIME_DIR"] = f"/run/user/{os.getuid()}"
    if not env.get("HYPRLAND_INSTANCE_SIGNATURE"):
        pattern = os.path.join(env["XDG_RUNTIME_DIR"], "hypr", "*", ".socket.sock")
        sockets = glob.glob(pattern)
        if sockets:
            newest = max(sockets, key=lambda p: os.path.getmtime(p))
            env["HYPRLAND_INSTANCE_SIGNATURE"] = os.path.basename(
                os.path.dirname(newest)
            )
    return env


def run_hyprctl(args, env):
    return subprocess.run(
        ["hyprctl"] + list(args),
        capture_output=True,
        text=True,
        timeout=5,
        env=env,
    )


def list_clients(env):
    proc = run_hyprctl(["clients", "-j"], env)
    if proc.returncode != 0:
        raise RuntimeError("hyprctl clients failed")
    data = json.loads(proc.stdout or "[]")
    if not isinstance(data, list):
        raise RuntimeError("unexpected hyprctl clients output")
    return data


def normalize_url(url):
    """(host, path, query) with www/trailing-slash/scheme differences removed."""
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    path = parsed.path.rstrip("/") or "/"
    return host, path, parsed.query


def urls_match(target, actual):
    t_host, t_path, t_query = normalize_url(target)
    a_host, a_path, a_query = normalize_url(actual)
    if not t_host or t_host != a_host or t_path != a_path:
        return False
    # A target without a query matches any actual query; a target with one
    # must match it (order-insensitive).
    if t_query:
        t_params = sorted(urllib.parse.parse_qsl(t_query, keep_blank_values=True))
        a_params = sorted(urllib.parse.parse_qsl(a_query, keep_blank_values=True))
        return t_params == a_params
    return True


def devtools_pages(browser_id):
    """Tab list from the browser's DevTools HTTP endpoint.

    Returns a list of {"url", "title"} dicts when an endpoint answered,
    or None when no endpoint is available (the common case) — callers
    treat None as "URL unknown", not as a mismatch.
    """
    ports = []
    for pattern in BROWSERS[browser_id]["devtools"]:
        for path in sorted(glob.glob(os.path.expanduser(pattern))):
            try:
                with open(path, "r", encoding="utf-8", errors="ignore") as fh:
                    first = fh.readline().strip()
                port = int(first)
            except (OSError, ValueError):
                continue
            if 1024 <= port <= 65535 and port not in ports:
                ports.append(port)
    if browser_id in ("firefox", "zen") and not ports:
        ports.append(9222)

    for port in ports:
        try:
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}/json/list",
                headers={"Accept": "application/json"},
            )
            with urllib.request.urlopen(request, timeout=0.8) as response:
                raw = response.read(1024 * 1024)
            data = json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            continue
        if not isinstance(data, list):
            continue
        pages = []
        excluded = {"service_worker", "shared_worker", "devtools", "background_page"}
        for entry in data:
            if not isinstance(entry, dict):
                continue
            if entry.get("type") in excluded:
                continue
            url = str(entry.get("url") or "")
            if url.startswith(("http://", "https://")):
                pages.append({
                    "url": url,
                    "title": str(entry.get("title") or ""),
                    "id": str(entry.get("id") or ""),
                    "webSocketDebuggerUrl": str(entry.get("webSocketDebuggerUrl") or ""),
                })
        return pages
    return None


def _ws_frame(payload, opcode=1, mask_key=None):
    """One masked client-to-server WebSocket frame (RFC 6455)."""
    if mask_key is None:
        mask_key = os.urandom(4)
    header = bytearray([0x80 | opcode])
    length = len(payload)
    if length < 126:
        header.append(0x80 | length)
    elif length < 65536:
        header.append(0x80 | 126)
        header += length.to_bytes(2, "big")
    else:
        header.append(0x80 | 127)
        header += length.to_bytes(8, "big")
    masked = bytes(byte ^ mask_key[i % 4] for i, byte in enumerate(payload))
    return bytes(header) + mask_key + masked


def _ws_read_exact(sock, count):
    data = b""
    while len(data) < count:
        chunk = sock.recv(count - len(data))
        if not chunk:
            raise ConnectionError("websocket closed by peer")
        data += chunk
    return data


def _ws_read_json(sock, want_id):
    """Read server frames until a JSON message with id == want_id arrives."""
    message = b""
    while True:
        first, second = _ws_read_exact(sock, 2)
        fin = first >> 7
        opcode = first & 0x0F
        length = second & 0x7F
        if length == 126:
            length = int.from_bytes(_ws_read_exact(sock, 2), "big")
        elif length == 127:
            length = int.from_bytes(_ws_read_exact(sock, 8), "big")
        mask = _ws_read_exact(sock, 4) if second & 0x80 else None
        payload = _ws_read_exact(sock, length) if length else b""
        if mask:
            payload = bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload))
        if opcode == 8:
            raise ConnectionError("websocket closed by peer")
        if opcode == 9:
            continue  # ping: one-shot request, no pong needed
        if opcode == 0:
            message += payload
        elif opcode in (1, 2):
            message = payload
        else:
            continue
        if not fin:
            continue
        try:
            parsed = json.loads(message.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            parsed = None
        message = b""
        if isinstance(parsed, dict) and parsed.get("id") == want_id:
            return parsed


def _devtools_ws_request(ws_url, payload, timeout=5):
    parsed = urllib.parse.urlparse(ws_url)
    if parsed.scheme != "ws":
        raise ValueError("only ws:// DevTools URLs are supported")
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 80
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    request = (
        f"GET {path} HTTP/1.1\r\n"
        f"Host: {host}:{port}\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        "Sec-WebSocket-Version: 13\r\n\r\n"
    )
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(request.encode("ascii"))
        # Read the 101 response byte by byte so no frame bytes are lost.
        response = b""
        while b"\r\n\r\n" not in response:
            chunk = sock.recv(1)
            if not chunk:
                raise ConnectionError("websocket handshake closed by peer")
            response += chunk
            if len(response) > 65536:
                raise ConnectionError("websocket handshake response too large")
        status_line = response.split(b"\r\n", 1)[0]
        if b" 101 " not in status_line:
            raise ConnectionError(f"websocket handshake failed: {status_line!r}")
        sock.sendall(_ws_frame(json.dumps(payload).encode("utf-8")))
        return _ws_read_json(sock, payload.get("id"))


def reload_page_via_devtools(page, timeout=5):
    """Page.reload one tab over DevTools; works for background tabs too."""
    ws_url = str(page.get("webSocketDebuggerUrl") or "")
    if not ws_url:
        return False
    try:
        response = _devtools_ws_request(
            ws_url,
            {"id": 1, "method": "Page.reload", "params": {}},
            timeout=timeout,
        )
    except Exception:
        return False
    return isinstance(response, dict) and "result" in response and "error" not in response


def pick_window(clients, classes, preferred_title=None):
    candidates = [
        c
        for c in clients
        if isinstance(c, dict)
        and str(c.get("class") or "").lower() in classes
        and c.get("mapped", True)
    ]
    if not candidates:
        return None

    def focus_rank(client):
        try:
            return int(client.get("focusHistoryID", 999))
        except (TypeError, ValueError):
            return 999

    candidates.sort(key=focus_rank)
    if preferred_title:
        for client in candidates:
            title = str(client.get("title") or "")
            if title.startswith(preferred_title) or preferred_title in title:
                return client
    return candidates[0]


def state_file_path():
    override = os.environ.get("BROWSER_RELOAD_STATE_FILE")
    if override:
        return override
    return os.path.expanduser(
        "~/.local/state/omarchy-browser-reload/last-reload.json"
    )


def recent_reload(browser_id, address, cooldown):
    if cooldown <= 0:
        return False
    try:
        with open(state_file_path(), "r", encoding="utf-8") as fh:
            state = json.load(fh)
        return (
            state.get("browser") == browser_id
            and state.get("address") == address
            and time.time() - float(state.get("ts", 0)) < cooldown
        )
    except (OSError, ValueError, TypeError):
        return False


def record_reload(browser_id, address):
    path = state_file_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(
                {"browser": browser_id, "address": address, "ts": time.time()}, fh
            )
        os.replace(tmp, path)
    except OSError:
        pass  # cooldown is best effort; a failed write must not block reloads


def active_window(env):
    try:
        proc = run_hyprctl(["activewindow", "-j"], env)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    try:
        window = json.loads(proc.stdout or "{}")
    except ValueError:
        return None
    return window if isinstance(window, dict) else None


def workspace_key(window):
    workspace = (window or {}).get("workspace")
    if not isinstance(workspace, dict):
        return None
    return workspace.get("id", workspace.get("name"))


def focus_window(address, env):
    """Focus a window. Hyprland >= 0.55 uses Lua dispatch syntax."""
    if not ADDRESS_RE.match(address):
        return False
    lua = f'hl.dsp.focus({{ window = "address:{address}" }})'
    try:
        proc = run_hyprctl(["dispatch", lua], env)
    except (OSError, subprocess.TimeoutExpired):
        proc = None
    if proc is not None and proc.returncode == 0 and proc.stdout.strip() == "ok":
        return True
    # Older Hyprland syntax, for portability.
    try:
        proc = run_hyprctl(["dispatch", "focuswindow", f"address:{address}"], env)
    except (OSError, subprocess.TimeoutExpired):
        return False
    combined = (proc.stdout + proc.stderr).lower()
    return proc.returncode == 0 and "error" not in combined


def _send_shortcut(address, env):
    """Send Ctrl+R to one window. Hyprland >= 0.55 uses Lua dispatch syntax."""
    if not ADDRESS_RE.match(address):
        return False
    lua = (
        'hl.dsp.send_shortcut({ mods = "CTRL", key = "R", '
        f'window = "address:{address}" }})'
    )
    try:
        proc = run_hyprctl(["dispatch", lua], env)
    except (OSError, subprocess.TimeoutExpired):
        proc = None
    if proc is not None and proc.returncode == 0 and proc.stdout.strip() == "ok":
        return True
    # Older Hyprland syntax, for portability.
    try:
        proc = run_hyprctl(
            ["dispatch", "sendshortcut", f"CTRL,R,address:{address}"], env
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    combined = (proc.stdout + proc.stderr).lower()
    return proc.returncode == 0 and "error" not in combined


def send_reload(address, env, window, manual=False):
    """Focus the window, then send Ctrl+R; return True when sent.

    A synthesized shortcut only reaches the window that holds keyboard
    focus, even when addressed to another window: with the plugin panel
    open, or another app focused, send_shortcut still reports "ok" but
    the browser never receives Ctrl+R. So focus the target first.

    Manual reloads (--focus) stay on the browser window. Auto reloads
    only borrow focus when the browser is on the same workspace as the
    focused window, and restore focus right after; otherwise they
    report "skipped-not-focused" instead of pretending to reload.
    """
    active = active_window(env)
    active_address = str((active or {}).get("address") or "")
    if not manual and active_address != address:
        if not active or workspace_key(active) != workspace_key(window):
            return "skipped-not-focused"
    if not focus_window(address, env):
        return False
    if not _send_shortcut(address, env):
        return False
    if not manual and active_address and active_address != address:
        time.sleep(0.15)
        focus_window(active_address, env)  # best effort restore
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", required=True, choices=sorted(BROWSERS))
    parser.add_argument("--url", required=True)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--cooldown",
        type=int,
        default=DEFAULT_COOLDOWN_SECONDS,
        help="seconds to suppress a duplicate reload of the same window",
    )
    parser.add_argument(
        "--focus",
        action="store_true",
        help="manual reload: focus the browser window and stay there",
    )
    args = parser.parse_args(argv)
    cooldown = max(0, min(60, args.cooldown))

    target_url = (args.url or "").strip()
    if not target_url or len(target_url) > MAX_URL_LENGTH:
        print("error:bad-url")
        return 0
    if not target_url.lower().startswith(("http://", "https://")):
        target_url = "https://" + target_url

    env = hypr_env()
    try:
        clients = list_clients(env)
    except Exception:
        print("error:hyprctl")
        return 0

    pages = devtools_pages(args.browser)
    exact_page = None
    if pages is not None:
        for page in pages:
            if urls_match(target_url, page["url"]):
                exact_page = page
                break
        if exact_page is None:
            print("skipped-url-mismatch")
            return 0

    window = pick_window(
        clients,
        BROWSERS[args.browser]["classes"],
        exact_page["title"] if exact_page else None,
    )
    if window is None:
        print("no-window")
        return 0

    address = str(window.get("address") or "")
    if not ADDRESS_RE.match(address):
        print("error:bad-window-address")
        return 0

    token = "reloaded-exact" if exact_page else "reloaded-active"

    if args.dry_run:
        print(f"dry-run-{token.removeprefix('reloaded-')}")
        return 0

    # Chromium-family with a verified tab: reload that exact tab over
    # DevTools. No focus needed, so this also works for background tabs
    # and while other apps have focus. Never fall back to Ctrl+R here:
    # that would reload whichever tab happens to be active.
    if exact_page is not None and args.browser in CHROMIUM_FAMILY:
        cooldown_key = str(exact_page.get("id") or "") or address
        if recent_reload(args.browser, cooldown_key, cooldown):
            print("skipped-duplicate")
            return 0
        if not reload_page_via_devtools(exact_page):
            print("error:devtools-reload-failed")
            return 0
        record_reload(args.browser, cooldown_key)
        print("reloaded-exact")
        return 0

    if recent_reload(args.browser, address, cooldown):
        print("skipped-duplicate")
        return 0

    result = send_reload(address, env, window, manual=args.focus)
    if result == "skipped-not-focused":
        print("skipped-not-focused")
        return 0
    if not result:
        print("error:send-shortcut-failed")
        return 0

    record_reload(args.browser, address)
    print(token)
    return 0


if __name__ == "__main__":
    sys.exit(main())
