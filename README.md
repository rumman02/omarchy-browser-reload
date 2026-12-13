# Browser Reload — Omarchy plugin

Auto-reload a browser tab at a random interval between a min and max you set.
Best-effort target-URL check via DevTools when the browser exposes its tabs,
otherwise reloads the selected browser's active tab.

## Keep the screen awake while running

While auto-reload is running, the plugin holds an
`org.freedesktop.ScreenSaver` inhibit (via `keep-awake.py`), so Omarchy's
idle service stays off: no screensaver and no lock until you stop it. Turn
it off with the **Keep screen awake while running** switch in the popup
(on by default). This is per-app — it does not change your own Stay Awake
toggle, and the inhibit is released automatically when auto-reload stops
or the helper exits. A manual lock still works as always.

## Reload background tabs (Chromium-family)

A synthesized Ctrl+R only reaches the focused window's active tab. To reload
the exact tab matching the target URL — even in the background, with other
apps focused — let the browser expose its DevTools endpoint on loopback with
a random port (the plugin finds it via `DevToolsActivePort`). For Helium:

```bash
printf '%s\n' '--remote-debugging-port=0' > ~/.config/helium-browser-flags.conf
```

Then restart the browser. Chromium and Brave read flag files with different
names/paths; add the same flag there. Note the DevTools endpoint is
unauthenticated but loopback-only, so any local process can control the
browser while it runs — the usual trade-off of this setup.

## Install

```bash
omarchy plugin add https://github.com/rumman02/omarchy-browser-reload.git --enable
```

Then add **Browser Reload** to the bar and set the browser, target URL and
reload intervals in the widget's settings.

## Test

```bash
python3 -m unittest discover -s tests
```
