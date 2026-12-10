#!/usr/bin/env python3
"""Reload a browser window with Ctrl+R, best-effort checking the target URL.

Prints exactly one status token (the bar widget in BarWidget.qml reads the
last line):

    reloaded-exact        tab URL was verified via DevTools and reloaded
    reloaded-active       browser did not expose its URL; active tab reloaded
    skipped-url-mismatch  DevTools answered, but no tab is at the target URL
    skipped-duplicate     same window was reloaded moments ago (cooldown)
    no-window             no window for the selected browser
    error:<detail>        something failed

--dry-run prefixes the success tokens with "dry-run-" and sends nothing.

URL checking is best effort: Chromium-based browsers only expose their tab
URLs when launched with a DevTools port (DevToolsActivePort file). When that
information is available the match is strict; when it is not, the selected
browser's active tab is reloaded and reported as reloaded-active.
"""

import argparse
import glob
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request

BROWSERS = {
    "helium": {
        "classes": {"helium"},
        "devtools": ["~/.config/net.imput.helium/Default/DevToolsActivePort"],
    },
    "chromium": {
        "classes": {"chromium", "chromium-browser"},
        "devtools": ["~/.config/chromium/Default/DevToolsActivePort"],
    },
    "chrome": {
        "classes": {"google-chrome", "google-chrome-stable", "chrome"},
        "devtools": ["~/.config/google-chrome/Default/DevToolsActivePort"],
    },
    "brave": {
        "classes": {"brave-browser", "brave"},
        "devtools": ["~/.config/BraveSoftware/Brave-Browser/Default/DevToolsActivePort"],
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
                pages.append({"url": url, "title": str(entry.get("title") or "")})
        return pages
    return None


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


def send_reload(address, env):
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

    if recent_reload(args.browser, address, cooldown):
        print("skipped-duplicate")
        return 0

    if not send_reload(address, env):
        print("error:send-shortcut-failed")
        return 0

    record_reload(args.browser, address)
    print(token)
    return 0


if __name__ == "__main__":
    sys.exit(main())
