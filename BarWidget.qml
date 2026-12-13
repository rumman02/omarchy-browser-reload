import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// Auto-reload a browser page at a random interval between min and max.
//
// Left-click opens the controls (browser, target URL, min/max seconds,
// start/stop, reload-now, status). Right-click toggles start/stop and
// middle-click reloads immediately. While running the bar label shows a
// countdown to the next reload.
//
// The actual reload is done by reload-browser.py next to this file, which
// finds the selected browser's Hyprland window and sends it Ctrl+R. It
// verifies the target URL first when the browser exposes its tabs via a
// DevTools port, and otherwise reloads the browser's active tab.
//
// While running (and keepAwake is on, the default) keep-awake.py next to
// this file holds an org.freedesktop.ScreenSaver inhibit, so Omarchy's
// idle service stays off: no screensaver and no lock until auto-reload
// stops. The inhibit is per-app — it never touches the user's own Stay
// Awake toggle — and dies with the helper process.
BarWidget {
  id: root
  moduleName: "masrufa.browser-reload"

  readonly property bool previewMode: moduleName === "preview"
  readonly property string defaultUrl: "https://example.com/"
  readonly property var browserOptions: [
    { value: "helium", label: "Helium" },
    { value: "chromium", label: "Chromium" },
    { value: "chrome", label: "Chrome" },
    { value: "brave", label: "Brave" },
    { value: "firefox", label: "Firefox" },
    { value: "zen", label: "Zen" }
  ]
  readonly property string helperPath: (Quickshell.env("HOME") || "") !== ""
    ? Quickshell.env("HOME") + "/.config/omarchy/plugins/masrufa.browser-reload/reload-browser.py"
    : String(Qt.resolvedUrl("reload-browser.py")).replace(/^file:\/\//, "")
  readonly property string keepAwakePath: (Quickshell.env("HOME") || "") !== ""
    ? Quickshell.env("HOME") + "/.config/omarchy/plugins/masrufa.browser-reload/keep-awake.py"
    : String(Qt.resolvedUrl("keep-awake.py")).replace(/^file:\/\//, "")

  readonly property color popupText: Commons.Color.popups.text
  readonly property color popupDim: Qt.darker(popupText, 1.35)

  property bool popupOpen: false
  property bool autoReloading: false
  property string selectedBrowser: "helium"
  property string targetUrl: "https://example.com/"
  property int minSeconds: 120
  property int maxSeconds: 300
  property bool keepAwake: true
  property bool keepAwakeActive: false
  property int nextInSec: 0
  property int reloadCount: 0
  property int skipCount: 0
  property string statusMessage: ""
  property string lastReloadText: "—"
  property string viewError: ""

  Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  // Bar popout contract: the host routes summon/hide/toggle to widgets
  // exposing open/close/opened.
  readonly property bool opened: popupOpen

  function close() { popupOpen = false }
  function open() { popupOpen = true; syncFields() }
  function toggle() {
    popupOpen = !popupOpen
    if (popupOpen) syncFields()
  }

  onPopupOpenChanged: if (popupOpen) syncFields()

  function isAllowedBrowser(id) {
    for (var i = 0; i < browserOptions.length; i++)
      if (browserOptions[i].value === id) return true
    return false
  }

  function clampSeconds(value, fallback) {
    var n = Math.round(Number(value))
    if (isNaN(n)) n = fallback
    return Math.max(10, Math.min(3600, n))
  }

  function formatCountdown(sec) {
    var total = Math.max(0, Math.round(Number(sec) || 0))
    var m = Math.floor(total / 60)
    var s = total % 60
    return m + ":" + (s < 10 ? "0" + s : "" + s)
  }

  function formatClockTime(date) {
    return date.toLocaleString(Qt.locale(I18n.formatLocale), "HH:mm:ss")
  }

  // Persist the applied settings into this widget's shell.json entry,
  // the way the clock widget persists its format, so choices survive a
  // shell restart while the running state (autoReloading) does not.
  function persistSettings() {
    if (previewMode) return
    var entry = { id: root.moduleName }
    for (var key in root.settings) if (key !== "id") entry[key] = root.settings[key]
    entry.browser = root.selectedBrowser
    entry.url = root.targetUrl
    entry.minSeconds = root.minSeconds
    entry.maxSeconds = root.maxSeconds
    entry.keepAwake = root.keepAwake
    root.settings = entry
    if (root.bar && root.bar.shell && typeof root.bar.shell.updateEntryInline === "function") {
      try { root.bar.shell.updateEntryInline(root.moduleName, entry) } catch (e) {}
    }
  }

  function syncAppliedFromSettings() {
    var browser = String(setting("browser", "helium"))
    if (isAllowedBrowser(browser)) selectedBrowser = browser
    var url = String(setting("url", root.defaultUrl)).trim()
    if (url !== "") targetUrl = url
    var mn = clampSeconds(setting("minSeconds", 120), 120)
    var mx = clampSeconds(setting("maxSeconds", 300), 300)
    if (mx < mn) mx = mn
    minSeconds = mn
    maxSeconds = mx
    keepAwake = setting("keepAwake", true) !== false
  }

  function setKeepAwake(value) {
    keepAwake = !!value
    persistSettings()
  }

  function syncFields() {
    if (!urlField.activeFocus) {
      urlField.text = root.targetUrl
      urlField.cursorPosition = 0
      // Deferred: the field re-scrolls to the end when its text changes,
      // before the new content width is known, so reset it after layout.
      Qt.callLater(function() { urlField.cursorPosition = 0 })
    }
    minField.value = root.minSeconds
    maxField.value = root.maxSeconds
  }

  onSettingsChanged: {
    syncAppliedFromSettings()
    if (popupOpen) syncFields()
  }

  Component.onCompleted: {
    syncAppliedFromSettings()
    syncFields()
  }

  function applyBrowser(id) {
    if (!isAllowedBrowser(id)) return
    selectedBrowser = id
    viewError = ""
    persistSettings()
  }

  function applyUrlFromField() {
    var u = String(urlField.text || "").trim()
    if (u === "") {
      viewError = strings.t("errUrlEmpty")
      return false
    }
    if (u.length > 2048) {
      viewError = strings.t("errUrlTooLong")
      return false
    }
    if (!/^https?:\/\//i.test(u)) u = "https://" + u
    targetUrl = u
    urlField.text = u
    viewError = ""
    persistSettings()
    return true
  }

  function applyRange(newMin, newMax) {
    var mn = clampSeconds(newMin, root.minSeconds)
    var mx = clampSeconds(newMax, root.maxSeconds)
    if (mn > mx) {
      viewError = strings.t("errMinMax")
      return false
    }
    minSeconds = mn
    maxSeconds = mx
    viewError = ""
    persistSettings()
    if (autoReloading) scheduleNext()
    return true
  }

  function validateForStart() {
    if (!applyUrlFromField()) return false
    return applyRange(minField.value, maxField.value)
  }

  function randomIntervalSec() {
    var lo = Math.min(root.minSeconds, root.maxSeconds)
    var hi = Math.max(root.minSeconds, root.maxSeconds)
    if (hi <= lo) return lo
    return lo + Math.floor(Math.random() * (hi - lo + 1))
  }

  function scheduleNext() {
    if (!autoReloading || previewMode) {
      nextInSec = 0
      reloadTimer.stop()
      return
    }
    nextInSec = randomIntervalSec()
    reloadTimer.interval = nextInSec * 1000
    reloadTimer.restart()
  }

  function startAuto() {
    if (previewMode) return
    if (!validateForStart()) {
      popupOpen = true
      return
    }
    autoReloading = true
    statusMessage = strings.t("statusRunning")
    scheduleNext()
  }

  function stopAuto() {
    autoReloading = false
    reloadTimer.stop()
    nextInSec = 0
    statusMessage = strings.t("statusStopped")
  }

  function toggleAuto() {
    if (autoReloading) stopAuto()
    else startAuto()
  }

  function fireReload(manual) {
    if (previewMode || reloadProc.running) return
    reloadProc.outputBuffer = ""
    var cmd = [root.helperPath, "--browser", root.selectedBrowser, "--url", root.targetUrl]
    // Manual reloads focus the browser window first (see send_reload in
    // reload-browser.py); a synthesized Ctrl+R otherwise never reaches
    // an unfocused browser, e.g. while this panel holds keyboard focus.
    if (manual) cmd.push("--focus")
    reloadProc.command = cmd
    reloadProc.running = true
    if (autoReloading) scheduleNext()
  }

  function reloadNow() {
    if (previewMode) return
    if (!validateForStart()) {
      popupOpen = true
      return
    }
    // Close the panel and fire a beat later, once it has released
    // keyboard focus, so the reload lands in the browser window.
    popupOpen = false
    reloadDelayTimer.restart()
  }

  function handleReloadStatus(token) {
    var t = String(token || "").trim()
    if (t === "reloaded-exact") {
      reloadCount++
      lastReloadText = formatClockTime(new Date())
      statusMessage = strings.t("statusReloadedExact")
    } else if (t === "reloaded-active") {
      reloadCount++
      lastReloadText = formatClockTime(new Date())
      statusMessage = strings.t("statusReloadedActive")
    } else if (t === "skipped-duplicate") {
      statusMessage = strings.t("statusSkippedDuplicate")
    } else if (t === "skipped-url-mismatch") {
      skipCount++
      statusMessage = strings.t("statusSkippedUrl")
    } else if (t === "no-window") {
      skipCount++
      statusMessage = strings.t("statusSkippedNoWindow")
    } else if (t === "skipped-not-focused") {
      skipCount++
      statusMessage = strings.t("statusSkippedNotFocused")
    } else {
      statusMessage = strings.t("statusError")
    }
  }

  Timer {
    id: reloadTimer
    interval: 1000
    repeat: false
    onTriggered: root.fireReload(false)
  }

  Timer {
    id: reloadDelayTimer
    interval: 150
    repeat: false
    onTriggered: root.fireReload(true)
  }

  Timer {
    id: tickTimer
    interval: 1000
    repeat: true
    running: root.autoReloading && !root.previewMode
    onTriggered: if (root.nextInSec > 0) root.nextInSec--
  }

  Process {
    id: reloadProc
    property string outputBuffer: ""
    stdout: SplitParser {
      onRead: function(line) { reloadProc.outputBuffer += String(line || "") + "\n" }
    }
    onExited: function(code) {
      var lines = String(reloadProc.outputBuffer || "").split("\n")
        .map(function(line) { return line.trim() })
        .filter(function(line) { return line !== "" })
      root.handleReloadStatus(lines.length > 0 ? lines[lines.length - 1] : "")
      reloadProc.outputBuffer = ""
    }
  }

  // Holds a ScreenSaver inhibit for as long as auto-reload is running
  // with keepAwake on. The binding kills the helper on stop (which
  // releases the inhibit, as would the helper dying any other way), and
  // it cannot run in preview.
  Process {
    id: keepAwakeProc
    command: [root.keepAwakePath]
    running: root.autoReloading && root.keepAwake && !root.previewMode
    stdout: SplitParser {
      onRead: function(line) {
        if (String(line || "").trim() === "inhibited") root.keepAwakeActive = true
      }
    }
    onExited: function(code) {
      root.keepAwakeActive = false
      // Exited on its own while it should be holding the inhibit (e.g.
      // no session bus): say so instead of silently letting the screen
      // lock. Exits caused by stopAuto()/setKeepAwake(false) have those
      // already false, so they stay quiet.
      if (code !== 0 && root.autoReloading && root.keepAwake && !root.previewMode)
        root.statusMessage = strings.t("statusKeepAwakeFailed")
    }
  }

  // So the widget can also be driven from a terminal, e.g.
  // `omarchy-shell masrufa.browser-reload toggle`
  ShellIpc {
    target: "masrufa.browser-reload"

    function open(): void { root.popupOpen = true; root.syncFields() }
    function close(): void { root.popupOpen = false }
    function toggle(): void {
      root.popupOpen = !root.popupOpen
      if (root.popupOpen) root.syncFields()
    }
    function start(): void { root.broadcast("startAuto") }
    function stop(): void { root.broadcast("stopAuto") }
    function reloadNow(): void { root.broadcast("reloadNow") }
  }

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: root.autoReloading ? "󰑓 " + root.formatCountdown(root.nextInSec) : "󰑓"
    active: root.autoReloading
    tooltipText: root.autoReloading
      ? strings.t("tooltipRunning").arg(root.formatCountdown(root.nextInSec)).arg(I18n.formatNumber(root.reloadCount)) + (root.keepAwake ? " " + strings.t("tooltipKeepAwake") : "")
      : strings.t("tooltipStopped")
    onPressed: function(mouseButton) {
      if (mouseButton === Qt.RightButton) root.toggleAuto()
      else if (mouseButton === Qt.MiddleButton) root.reloadNow()
      else root.popupOpen = !root.popupOpen
    }
  }

  // KeyboardPanel, not PopupCard: PopupCard is an xdg-popup and never
  // receives keyboard focus through the keyboard-less bar window, so
  // typed edits would go to the browser behind it and the fields could
  // not be edited. KeyboardPanel primes layer-shell keyboard focus on
  // open; clicking a field focuses it, and `blocked` then forwards all
  // keys to the editor instead of the panel (see PanelKeyCatcher).
  KeyboardPanel {
    id: popup
    anchorItem: button
    bar: root.bar
    owner: root
    open: root.popupOpen
    // The URL field takes focus on open, so it can be edited (and pasted
    // into) immediately; the seconds fields focus on click like any
    // spin box. While a field is focused the catcher is blocked and
    // forwards every key to it.
    focusTarget: urlField
    contentWidth: popup.fittedContentWidth(Style.space(340))
    contentHeight: popup.fittedContentHeight(column.implicitHeight)

    PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent
      blocked: urlField.activeFocus || minField.field.activeFocus || maxField.field.activeFocus
      onCloseRequested: root.close()

      Column {
      id: column
      width: parent.width
      spacing: Style.space(10)

      Text {
        textFormat: Text.PlainText
        text: strings.t("title")
        color: root.popupText
        font.family: Style.font.family
        font.pixelSize: Style.font.subtitle
        font.bold: true
      }

      Text {
        textFormat: Text.PlainText
        text: strings.t("browser")
        color: root.popupDim
        font.family: Style.font.family
        font.pixelSize: Style.font.caption
        font.bold: true
      }

      Flow {
        width: parent.width
        spacing: Style.space(6)

        Repeater {
          model: root.browserOptions

          Button {
            required property var modelData
            text: modelData.label
            selected: root.selectedBrowser === modelData.value
            active: root.selectedBrowser === modelData.value
            foreground: root.popupText
            bordered: true
            onClicked: root.applyBrowser(modelData.value)
          }
        }
      }

      Text {
        textFormat: Text.PlainText
        text: strings.t("url")
        color: root.popupDim
        font.family: Style.font.family
        font.pixelSize: Style.font.caption
        font.bold: true
      }

      TextField {
        id: urlField
        width: parent.width
        foreground: root.popupText
        placeholderText: strings.t("urlPlaceholder")
        font.family: Style.font.family
        font.pixelSize: Style.font.body
        activeFocusOnPress: true
        onEditingFinished: root.applyUrlFromField()
        // While the field has focus the key catcher is blocked, so Esc
        // reaches the field; use it to close (the edit is saved as the
        // field loses focus).
        Keys.onEscapePressed: root.close()
      }

      Row {
        width: parent.width
        spacing: Style.space(10)

        NumberField {
          id: minField
          width: (parent.width - Style.space(10)) / 2
          label: strings.t("minSeconds")
          foreground: root.popupText
          from: 10
          to: 3600
          stepSize: 5
          onModified: function(value) { root.applyRange(value, root.maxSeconds) }
        }

        NumberField {
          id: maxField
          width: (parent.width - Style.space(10)) / 2
          label: strings.t("maxSeconds")
          foreground: root.popupText
          from: 10
          to: 3600
          stepSize: 5
          onModified: function(value) { root.applyRange(root.minSeconds, value) }
        }
      }

      Row {
        width: parent.width
        spacing: Style.space(8)

        Text {
          textFormat: Text.PlainText
          text: strings.t("keepAwake")
          color: root.popupDim
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
          anchors.verticalCenter: parent.verticalCenter
        }

        ToggleSwitch {
          checked: root.keepAwake
          foreground: root.popupText
          anchors.verticalCenter: parent.verticalCenter
          onToggled: root.setKeepAwake(!root.keepAwake)
        }
      }

      Text {
        textFormat: Text.PlainText
        visible: root.viewError !== ""
        width: parent.width
        wrapMode: Text.Wrap
        text: root.viewError
        color: Commons.Color.urgent
        font.family: Style.font.family
        font.pixelSize: Style.font.bodySmall
      }

      Column {
        width: parent.width
        spacing: Style.space(3)

        Text {
          textFormat: Text.PlainText
          width: parent.width
          wrapMode: Text.Wrap
          text: root.statusMessage !== "" ? root.statusMessage : strings.t("statusStopped")
          color: root.popupText
          font.family: Style.font.family
          font.pixelSize: Style.font.bodySmall
          font.bold: true
        }

        Text {
          textFormat: Text.PlainText
          visible: root.autoReloading
          text: strings.t("nextReload").arg(root.formatCountdown(root.nextInSec))
          color: root.popupDim
          font.family: Style.font.family
          font.pixelSize: Style.font.bodySmall
        }

        Text {
          textFormat: Text.PlainText
          visible: root.autoReloading && root.keepAwake
          width: parent.width
          wrapMode: Text.Wrap
          text: root.keepAwakeActive ? strings.t("keepAwakeOn") : strings.t("keepAwakeStarting")
          color: root.popupDim
          font.family: Style.font.family
          font.pixelSize: Style.font.bodySmall
        }

        Text {
          textFormat: Text.PlainText
          text: strings.t("lastReload").arg(root.lastReloadText)
          color: root.popupDim
          font.family: Style.font.family
          font.pixelSize: Style.font.bodySmall
        }

        Text {
          textFormat: Text.PlainText
          text: strings.t("counts").arg(I18n.formatNumber(root.reloadCount)).arg(I18n.formatNumber(root.skipCount))
          color: root.popupDim
          font.family: Style.font.family
          font.pixelSize: Style.font.bodySmall
        }
      }

      Row {
        spacing: Style.space(8)

        Button {
          text: root.autoReloading ? strings.t("stop") : strings.t("start")
          active: root.autoReloading
          foreground: root.popupText
          bordered: true
          onClicked: root.toggleAuto()
        }

        Button {
          text: strings.t("reloadNow")
          foreground: root.popupText
          bordered: true
          onClicked: root.reloadNow()
        }
      }

      Text {
        textFormat: Text.PlainText
        width: parent.width
        wrapMode: Text.Wrap
        text: strings.t("help")
        color: root.popupDim
        font.family: Style.font.family
        font.pixelSize: Style.font.caption
      }
      }
    }
  }
}
