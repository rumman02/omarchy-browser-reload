# Browser Reload — Omarchy plugin

Auto-reload a browser tab at a random interval between a min and max you set.
Best-effort target-URL check via DevTools when the browser exposes its tabs,
otherwise reloads the selected browser's active tab.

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
