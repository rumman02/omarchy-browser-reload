# Browser Reload — Omarchy plugin

Auto-reload a browser tab at a random interval between a min and max you set.
Best-effort target-URL check via DevTools when the browser exposes its tabs,
otherwise reloads the selected browser's active tab.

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
