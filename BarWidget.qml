import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// MX Creative Console v4.0 bar widget + full interactive studio panel:
// multi-page & folder management, 2-click key swap, LCD brightness, BLE battery,
// dial modes + velocity acceleration + Hold-and-Turn clutch badges, nested
// Actions Ring 2.0, guided Action Picker, interactive keystroke recorder, and
// 1-click Profile Pack backup.
Panel {
  id: root
  moduleName: "hugorc.mxconsole"
  ipcTarget: "hugorc.mxconsole"

  Commons.Translations {
    id: strings
    directory: Qt.resolvedUrl("i18n")
  }

  readonly property bool vertical: bar ? bar.vertical : false
  readonly property int barSize: bar ? bar.barSize : Style.bar.sizeHorizontal

  // ------------------------------------------------------------- daemon state

  readonly property string home: Quickshell.env("HOME") || ""
  readonly property string runtimeDir: Quickshell.env("XDG_RUNTIME_DIR") || ("/run/user/" + Quickshell.uid)
  readonly property string statusPath: root.runtimeDir + "/mxconsole-status.json"
  readonly property string mxccPath: root.home + "/.local/bin/mxcc"

  property bool statusLoaded: false
  property var status: null

  readonly property bool daemonRunning: root.statusLoaded && root.status !== null
  readonly property bool keypadConnected: !!(root.status && root.status.keypad && root.status.keypad.connected)
  readonly property bool dialpadConnected: !!(root.status && root.status.dialpad && root.status.dialpad.connected)
  readonly property bool anyConnected: root.keypadConnected || root.dialpadConnected

  readonly property int keypadBrightness: root.status && root.status.keypad && typeof root.status.keypad.brightness === "number"
    ? root.status.keypad.brightness : 70
  readonly property int dialpadBattery: root.status && root.status.dialpad && typeof root.status.dialpad.battery === "number"
    ? root.status.dialpad.battery : -1

  readonly property string profileId: root.status && root.status.profile ? String(root.status.profile) : ""
  readonly property string profileName: root.status && root.status.profileName ? String(root.status.profileName) : ""
  readonly property bool profileBuiltin: root.status ? root.status.profileBuiltin !== false : true
  readonly property bool isPinned: !!(root.status && root.status.pinned)

  readonly property int pageIndex: root.status && typeof root.status.pageIndex === "number" ? root.status.pageIndex : 0
  readonly property int pageCount: root.status && typeof root.status.pageCount === "number" ? root.status.pageCount : 1
  readonly property string pageName: root.status && root.status.pageName ? String(root.status.pageName) : ""
  readonly property var pageList: root.status && root.status.pages ? root.status.pages : []

  readonly property string folderId: root.status && root.status.folder ? String(root.status.folder) : ""
  readonly property string folderName: root.status && root.status.folderName ? String(root.status.folderName) : ""
  readonly property var folderList: root.status && root.status.folders ? root.status.folders : []

  readonly property int dialModeIndex: root.status && typeof root.status.dialModeIndex === "number" ? root.status.dialModeIndex : 0
  readonly property string dialModeId: root.status && root.status.dialModeId ? String(root.status.dialModeId) : ""
  readonly property string dialModeName: root.status && root.status.dialModeName ? String(root.status.dialModeName) : ""
  readonly property var dialModes: root.status && root.status.dialModes ? root.status.dialModes : []
  readonly property int dialStep: root.status && typeof root.status.dialStep === "number" ? root.status.dialStep : 12
  readonly property bool dialAccel: !!(root.status && root.status.dialAccel)
  readonly property var dialInfo: root.status && root.status.dial ? root.status.dial : ({})
  readonly property var wheelInfo: root.status && root.status.wheel ? root.status.wheel : ({})

  readonly property var ringInfo: root.status && root.status.ring ? root.status.ring : ({})
  readonly property bool ringOpen: !!(root.ringInfo && root.ringInfo.open)
  readonly property int ringX: root.ringInfo && typeof root.ringInfo.x === "number" ? root.ringInfo.x : 640
  readonly property int ringY: root.ringInfo && typeof root.ringInfo.y === "number" ? root.ringInfo.y : 400
  readonly property int ringDepth: root.ringInfo && typeof root.ringInfo.depth === "number" ? root.ringInfo.depth : 0
  readonly property string ringTitle: root.ringInfo && root.ringInfo.title ? String(root.ringInfo.title) : ""
  readonly property int ringSelectedIndex: root.ringInfo && typeof root.ringInfo.selectedIndex === "number" ? root.ringInfo.selectedIndex : 0
  readonly property var ringItems: root.ringInfo && root.ringInfo.items ? root.ringInfo.items : []
  readonly property var rootRingItems: root.ringInfo && root.ringInfo.rootItems ? root.ringInfo.rootItems : []

  readonly property var profileList: root.status && root.status.profiles ? root.status.profiles : []
  readonly property var keyList: root.status && root.status.keys ? root.status.keys : []
  readonly property var buttonList: root.status && root.status.buttons ? root.status.buttons : []
  readonly property var iconCatalog: root.status && root.status.iconCatalog ? root.status.iconCatalog : []
  readonly property var actionCatalog: root.status && root.status.actionCatalog ? root.status.actionCatalog : []
  readonly property var windowInfo: root.status && root.status.window ? root.status.window : ({})
  readonly property string activeWindowClass: root.windowInfo && root.windowInfo.class ? String(root.windowInfo.class) : ""
  readonly property bool hasProfileForWindow: root.status ? root.status.hasProfileForWindow !== false : true

  readonly property int pollInterval: Math.max(1000, Number(root.setting("pollIntervalMs", 4000)))
  readonly property bool showProfileName: root.setting("showProfileName", false) === true
  readonly property bool showDialMode: root.setting("showDialMode", false) === true

  // Studio editor state
  property bool editMode: false
  property bool swapMode: false
  property int swapFirstKey: -1
  property bool addingFolder: false
  property bool showActionPicker: false
  property string pickerCategory: ""
  property bool recordingChord: false

  // editingTarget: "" | "key" | "button" | "dial" | "wheel" | "ring"
  property string editingTarget: ""
  property int editingKeyIndex: -1
  property string editingButtonName: ""
  property string editingDirection: "cw"
  property int editingRingIndex: -1
  property bool editingRingAppend: false
  property int hoveredKeyIndex: -1
  property string editType: "shortcut"
  property string editLongType: "action"
  property string editColor: ""
  property string lastError: ""
  property string lastNotice: ""

  readonly property var colorChoices: [
    { id: "", hex: "" },
    { id: "accent", hex: "" },
    { id: "red", hex: "#bf616a" },
    { id: "orange", hex: "#d08770" },
    { id: "yellow", hex: "#ebcb8b" },
    { id: "green", hex: "#a3be8c" },
    { id: "cyan", hex: "#88c0d0" },
    { id: "blue", hex: "#81a1c1" },
    { id: "purple", hex: "#b48ead" }
  ]

  function resolveSemanticColor(role) {
    if (!role) return Commons.Color.accent
    if (role.charAt(0) === "#") return role
    if (role === "accent") return Commons.Color.accent
    if (role === "red") return Commons.Color.urgent
    if (role === "yellow") return Commons.Color.warning
    if (role === "muted") return Commons.Color.muted
    for (var i = 0; i < colorChoices.length; i++) {
      if (colorChoices[i].id === role && colorChoices[i].hex) return colorChoices[i].hex
    }
    return Commons.Color.accent
  }

  readonly property var filteredIcons: {
    var q = String(editIconField.text || "").trim().toLowerCase()
    var out = []
    for (var i = 0; i < root.iconCatalog.length; i++) {
      var entry = root.iconCatalog[i]
      var name = typeof entry === "string" ? entry : String(entry.name || "")
      var glyph = typeof entry === "string" ? "" : String(entry.glyph || "")
      if (q === "" || name.toLowerCase().indexOf(q) >= 0) {
        out.push({ name: name, glyph: glyph })
        if (out.length >= 16) break
      }
    }
    return out
  }

  readonly property var pickerCategories: {
    var seen = {}
    var cats = []
    for (var i = 0; i < root.actionCatalog.length; i++) {
      var c = String(root.actionCatalog[i].category || "")
      if (c !== "" && !seen[c]) {
        seen[c] = true
        cats.push(c)
      }
    }
    return cats
  }

  readonly property var filteredCatalog: {
    var activeCat = root.pickerCategory !== "" ? root.pickerCategory : (root.pickerCategories.length > 0 ? root.pickerCategories[0] : "")
    var out = []
    for (var i = 0; i < root.actionCatalog.length; i++) {
      var item = root.actionCatalog[i]
      if (activeCat === "" || String(item.category || "") === activeCat) {
        out.push(item)
      }
    }
    return out
  }

  function applyCatalogPreset(preset) {
    if (!preset) return
    editLabelField.text = String(preset.label || "")
    var ptype = String(preset.type || "action")
    if (root.editingTarget !== "key" && ptype === "widget") {
      return
    }
    root.editType = ptype
    editValueField.text = String(preset.value || "")
    editIconField.text = String(preset.icon || "")
    root.editColor = String(preset.color || "")
    root.showActionPicker = false
  }

  function qtKeyToMxKey(key) {
    if (key >= Qt.Key_A && key <= Qt.Key_Z) return String.fromCharCode(key).toLowerCase()
    if (key >= Qt.Key_0 && key <= Qt.Key_9) return String.fromCharCode(key)
    if (key >= Qt.Key_F1 && key <= Qt.Key_F24) return "F" + (key - Qt.Key_F1 + 1)
    var map = {}
    map[Qt.Key_Return] = "enter"
    map[Qt.Key_Enter] = "enter"
    map[Qt.Key_Space] = "space"
    map[Qt.Key_Tab] = "tab"
    map[Qt.Key_Backtab] = "tab"
    map[Qt.Key_Backspace] = "backspace"
    map[Qt.Key_Delete] = "delete"
    map[Qt.Key_Insert] = "insert"
    map[Qt.Key_Home] = "home"
    map[Qt.Key_End] = "end"
    map[Qt.Key_PageUp] = "pageup"
    map[Qt.Key_PageDown] = "pagedown"
    map[Qt.Key_Up] = "up"
    map[Qt.Key_Down] = "down"
    map[Qt.Key_Left] = "left"
    map[Qt.Key_Right] = "right"
    map[Qt.Key_Plus] = "plus"
    map[Qt.Key_Minus] = "minus"
    map[Qt.Key_Equal] = "equal"
    map[Qt.Key_Comma] = "comma"
    map[Qt.Key_Period] = "period"
    map[Qt.Key_Slash] = "slash"
    map[Qt.Key_Backslash] = "backslash"
    map[Qt.Key_BracketLeft] = "bracketleft"
    map[Qt.Key_BracketRight] = "bracketright"
    map[Qt.Key_Semicolon] = "semicolon"
    map[Qt.Key_Colon] = "colon"
    map[Qt.Key_Apostrophe] = "apostrophe"
    map[Qt.Key_QuoteLeft] = "grave"
    map[Qt.Key_Less] = "less"
    map[Qt.Key_Greater] = "greater"
    map[Qt.Key_Underscore] = "underscore"
    map[Qt.Key_Asterisk] = "asterisk"
    return map[key] || ""
  }

  function normalizeEditType(btype, allowWidget) {
    if (btype === "command" || btype === "action") return btype
    if (allowWidget && btype === "widget") return "widget"
    return "shortcut"
  }

  function startEditingKey(idx) {
    if (idx < 0 || idx >= root.keyList.length) return
    var k = root.keyList[idx]
    root.editingTarget = "key"
    root.editingKeyIndex = idx
    root.recordingChord = false
    root.lastError = ""
    editLabelField.text = String(k.rawLabel !== undefined ? k.rawLabel : (k.label || ""))
    root.editType = root.normalizeEditType(String(k.bindingType || "shortcut"), true)
    editValueField.text = String(k.bindingValue || "")
    editIconField.text = String(k.icon || "")
    editImageField.text = String(k.image || "")
    editLongValueField.text = ""
    root.editColor = String(k.color || "")
  }

  function startEditingButton(btn) {
    if (!btn || !btn.name) return
    root.editingTarget = "button"
    root.editingButtonName = String(btn.name)
    root.recordingChord = false
    root.lastError = ""
    editLabelField.text = String(btn.rawLabel !== undefined ? btn.rawLabel : (btn.label || ""))
    root.editType = root.normalizeEditType(String(btn.bindingType || "shortcut"), false)
    editValueField.text = String(btn.bindingValue || "")
    editIconField.text = String(btn.icon || "")
    editImageField.text = ""
    var ltype = String(btn.longPressType || "action")
    root.editLongType = (ltype === "command" || ltype === "shortcut") ? ltype : "action"
    editLongValueField.text = String(btn.longPressValue || "")
    root.editColor = String(btn.color || "")
  }

  function startEditingDial(trigger) {
    root.editingTarget = "dial"
    root.editingDirection = trigger || "cw"
    root.recordingChord = false
    root.lastError = ""
    var lbl = String(root.dialInfo[root.editingDirection] || "")
    var tp = String(root.dialInfo[root.editingDirection + "Type"] || "shortcut")
    var val = String(root.dialInfo[root.editingDirection + "Value"] || "")
    editLabelField.text = lbl
    root.editType = root.normalizeEditType(tp, false)
    editValueField.text = val
    editIconField.text = ""
    editImageField.text = ""
    root.editColor = ""
  }

  function startEditingWheel(dir) {
    root.editingTarget = "wheel"
    root.editingDirection = dir || "cw"
    root.recordingChord = false
    root.lastError = ""
    var lbl = String(root.wheelInfo[root.editingDirection] || "")
    var tp = String(root.wheelInfo[root.editingDirection + "Type"] || "shortcut")
    var val = String(root.wheelInfo[root.editingDirection + "Value"] || "")
    editLabelField.text = lbl
    root.editType = root.normalizeEditType(tp, false)
    editValueField.text = val
    editIconField.text = ""
    editImageField.text = ""
    root.editColor = ""
  }

  function startEditingRing(idx, isAppend) {
    root.editingTarget = "ring"
    root.editingRingIndex = idx
    root.editingRingAppend = !!isAppend
    root.recordingChord = false
    root.lastError = ""
    if (isAppend || idx < 0 || idx >= root.rootRingItems.length) {
      editLabelField.text = ""
      root.editType = "action"
      editValueField.text = ""
      editIconField.text = ""
      root.editColor = "accent"
    } else {
      var item = root.rootRingItems[idx]
      editLabelField.text = String(item.rawLabel !== undefined ? item.rawLabel : (item.label || ""))
      root.editType = root.normalizeEditType(String(item.bindingType || "shortcut"), false)
      editValueField.text = String(item.bindingValue || "")
      editIconField.text = String(item.icon || "")
      root.editColor = String(item.color || "")
    }
    editImageField.text = ""
  }

  function cancelEditing() {
    root.editingTarget = ""
    root.editingKeyIndex = -1
    root.editingButtonName = ""
    root.editingRingIndex = -1
    root.editingRingAppend = false
    root.recordingChord = false
    root.showActionPicker = false
    root.lastError = ""
  }

  function saveEditing() {
    if (root.editingTarget === "key" && root.editingKeyIndex >= 0) {
      var args = [
        "set-key",
        "--profile", root.profileId,
        "--page", String(root.pageIndex),
        "--key", String(root.editingKeyIndex),
        "--label", editLabelField.text,
        "--type", root.editType,
        "--value", editValueField.text,
        "--icon", editIconField.text,
        "--image", editImageField.text,
        "--color", root.editColor
      ]
      if (root.folderId !== "") {
        args.push("--folder")
        args.push(root.folderId)
      }
      root.runMxcc(args)
      root.cancelEditing()
    } else if (root.editingTarget === "button" && root.editingButtonName !== "") {
      var bargs = [
        "set-button",
        "--profile", root.profileId,
        "--name", root.editingButtonName,
        "--label", editLabelField.text,
        "--type", root.editType,
        "--value", editValueField.text,
        "--icon", editIconField.text,
        "--color", root.editColor
      ]
      if (editLongValueField.text.trim() !== "") {
        bargs.push("--long-type")
        bargs.push(root.editLongType)
        bargs.push("--long-value")
        bargs.push(editLongValueField.text.trim())
      }
      root.runMxcc(bargs)
      root.cancelEditing()
    } else if (root.editingTarget === "dial") {
      root.runMxcc([
        "set-dial-trigger",
        "--profile", root.profileId,
        "--mode", String(root.dialModeIndex),
        "--trigger", root.editingDirection,
        "--label", editLabelField.text,
        "--type", root.editType,
        "--value", editValueField.text
      ])
      root.cancelEditing()
    } else if (root.editingTarget === "wheel") {
      root.runMxcc([
        "set-wheel",
        "--profile", root.profileId,
        "--direction", root.editingDirection,
        "--label", editLabelField.text,
        "--type", root.editType,
        "--value", editValueField.text
      ])
      root.cancelEditing()
    } else if (root.editingTarget === "ring") {
      var rargs = [
        "set-ring-item",
        "--profile", root.profileId,
        "--index", String(Math.max(0, root.editingRingIndex)),
        "--label", editLabelField.text,
        "--type", root.editType,
        "--value", editValueField.text,
        "--icon", editIconField.text,
        "--color", root.editColor
      ]
      if (root.editingRingAppend) rargs.push("--append")
      root.runMxcc(rargs)
      root.cancelEditing()
    }
  }

  // ------------------------------------------------------------------- glyph

  readonly property string glyph: "\uf0ce"
  readonly property color iconColor: root.anyConnected ? root.barForeground : Qt.darker(root.barForeground, 1.6)

  readonly property string barLabel: {
    if (!root.daemonRunning) return ""
    var parts = []
    if (root.showProfileName && root.profileName !== "") parts.push(root.profileName)
    if (root.showDialMode && root.dialModeName !== "") parts.push(root.dialModeName)
    return parts.join(" · ")
  }

  readonly property string barTooltip: {
    if (!root.daemonRunning) return strings.t("panel.daemonDown")
    if (!root.anyConnected) return strings.t("bar.open")
    var parts = []
    if (root.profileName !== "") parts.push(root.profileName)
    if (root.folderName !== "") {
      parts.push(root.folderName)
    } else if (root.pageCount > 1 && root.pageName !== "") {
      parts.push((root.pageIndex + 1) + "/" + root.pageCount + " " + root.pageName)
    }
    if (root.dialModeName !== "") parts.push("Dial: " + root.dialModeName)
    if (root.dialpadBattery >= 0) parts.push(root.dialpadBattery + "%")
    return parts.join(" · ") + "\n" + strings.t("bar.rightClickHint")
  }

  implicitWidth: barRow.implicitWidth + Style.space(14)
  implicitHeight: barSize

  // ---------------------------------------------------------------- refresh

  function refresh() {
    statusFile.reload()
  }

  FileView {
    id: statusFile
    path: root.statusPath
    watchChanges: true
    blockLoading: true
    printErrors: false
    onLoaded: root.applyStatus(text())
    onLoadFailed: root.applyStatus("")
    onFileChanged: root.refresh()
  }

  function applyStatus(text) {
    if (!text) {
      root.status = null
      root.statusLoaded = true
      return
    }
    try {
      var parsed = JSON.parse(text)
      root.status = (parsed && typeof parsed === "object") ? parsed : null
    } catch (e) {
      root.status = null
    }
    root.statusLoaded = true
  }

  Component.onCompleted: root.refresh()
  onBarChanged: root.refresh()
  onOpenedChanged: {
    if (!opened) {
      root.cancelEditing()
      root.editMode = false
      root.swapMode = false
      root.swapFirstKey = -1
      root.addingFolder = false
      root.lastNotice = ""
    } else {
      root.refresh()
    }
  }

  Timer {
    interval: root.pollInterval
    running: true
    repeat: true
    onTriggered: root.refresh()
  }

  // ---------------------------------------------------------------- commands

  property var commandQueue: []

  function runMxcc(args) {
    if (commandRunner.running) {
      var q = root.commandQueue.slice()
      q.push(args)
      root.commandQueue = q
      return
    }
    commandRunner.argv = [root.mxccPath].concat(args)
    commandRunner.running = true
  }

  Process {
    id: commandRunner
    property var argv: []
    running: false
    command: argv
    stdout: SplitParser {
      onRead: function(line) {
        if (line && line.indexOf(".tar.gz") >= 0) {
          root.lastNotice = strings.t("panel.backupSaved").arg(line.trim())
        }
      }
    }
    stderr: SplitParser {
      onRead: function(line) {
        if (line && line.trim() !== "") root.lastError = line.trim()
      }
    }
    onExited: function(code) {
      if (code === 0) root.lastError = ""
      root.refresh()
      if (root.commandQueue.length > 0) {
        var next = root.commandQueue[0]
        root.commandQueue = root.commandQueue.slice(1)
        commandRunner.argv = [root.mxccPath].concat(next)
        commandRunner.running = true
      }
    }
  }

  // ----------------------------------------------------------- Actions Ring

  ActionsRing {
    id: actionsRing
    ringOpen: root.ringOpen
    ringX: root.ringX
    ringY: root.ringY
    ringDepth: root.ringDepth
    ringTitle: root.ringTitle
    ringSelectedIndex: root.ringSelectedIndex
    profileName: root.profileName
    fontFamily: root.bar ? root.bar.fontFamily : Style.font.family
    hintText: strings.t("ring.hint")
    backText: strings.t("panel.folderBack")
    items: root.ringItems
    colorResolver: root.resolveSemanticColor
    onActivateRequested: function(idx) {
      root.runMxcc(["ring", "activate", String(idx)])
    }
    onBackRequested: root.runMxcc(["ring", "back"])
    onCloseRequested: root.runMxcc(["ring", "close"])
  }

  // ------------------------------------------------------------------- bar

  WidgetButton {
    id: barButton
    anchors.fill: parent
    bar: root.bar
    text: root.barLabel !== "" ? root.glyph + "  " + root.barLabel : root.glyph
    fontSize: Style.bar.iconFont
    foreground: root.iconColor
    tooltipText: root.barTooltip
    onPressed: function(mouseButton) {
      if (mouseButton === Qt.RightButton && root.daemonRunning && root.dialModes.length > 1) {
        root.runMxcc(["dial", "next"])
      } else {
        root.toggle()
      }
    }
  }

  Row {
    id: barRow
    visible: false
    spacing: Style.space(6)
    Text {
      textFormat: Text.PlainText
      text: root.glyph
      font.family: root.bar ? root.bar.fontFamily : Style.font.family
      font.pixelSize: Style.bar.iconFont
    }
    Text {
      textFormat: Text.PlainText
      visible: root.barLabel !== ""
      text: root.barLabel
      font.family: root.bar ? root.bar.fontFamily : Style.font.family
      font.pixelSize: Style.font.body
    }
  }

  // ---------------------------------------------------------------- popup

  KeyboardPanel {
    id: popup
    anchorItem: barButton
    owner: root
    bar: root.bar
    open: root.opened
    contentWidth: popup.fittedContentWidth(Style.space(436))
    contentHeight: popup.fittedContentHeight(body.implicitHeight + Style.space(28))

    PanelKeyCatcher {
      anchors.fill: parent
      blocked: root.recordingChord
        || editLabelField.activeFocus
        || editValueField.activeFocus
        || editIconField.activeFocus
        || editImageField.activeFocus
        || editLongValueField.activeFocus
        || newFolderField.activeFocus
      onCloseRequested: {
        if (root.editingTarget !== "") root.cancelEditing()
        else root.close()
      }

      // Hidden keystroke catcher for interactive shortcut recording
      Item {
        id: chordCatcher
        focus: root.recordingChord
        Keys.onPressed: function(event) {
          if (!root.recordingChord) return
          if (event.key === Qt.Key_Escape) {
            root.recordingChord = false
            event.accepted = true
            return
          }
          if (event.key === Qt.Key_Control || event.key === Qt.Key_Shift || event.key === Qt.Key_Alt || event.key === Qt.Key_Meta || event.key === Qt.Key_Super_L || event.key === Qt.Key_Super_R || event.key === Qt.Key_AltGr) {
            event.accepted = true
            return
          }
          var baseKey = root.qtKeyToMxKey(event.key)
          if (baseKey !== "") {
            var mods = []
            if (event.modifiers & Qt.ControlModifier) mods.push("ctrl")
            if (event.modifiers & Qt.AltModifier) mods.push("alt")
            if (event.modifiers & Qt.ShiftModifier) mods.push("shift")
            if (event.modifiers & Qt.MetaModifier) mods.push("super")
            mods.push(baseKey)
            editValueField.text = mods.join("+")
            root.recordingChord = false
            event.accepted = true
          }
        }
      }

      Column {
        id: body
        width: parent.width
        spacing: Style.space(9)

        // ---- header: hardware badges + active window + brightness
        Column {
          width: parent.width
          spacing: Style.space(6)

          Row {
            width: parent.width
            spacing: Style.space(8)

            Text {
              textFormat: Text.PlainText
              text: strings.t("panel.title")
              color: Commons.Color.popups.text
              font.family: root.bar ? root.bar.fontFamily : Style.font.family
              font.pixelSize: Style.font.title
              font.bold: true
              anchors.verticalCenter: parent.verticalCenter
            }

            Item { width: Math.max(Style.space(4), parent.width - titleMeasure.implicitWidth - badgesRow.implicitWidth - Style.space(16)); height: 1 }

            Text {
              id: titleMeasure
              visible: false
              textFormat: Text.PlainText
              text: strings.t("panel.title")
              font.family: root.bar ? root.bar.fontFamily : Style.font.family
              font.pixelSize: Style.font.title
              font.bold: true
            }

            Row {
              id: badgesRow
              spacing: Style.space(6)
              anchors.verticalCenter: parent.verticalCenter

              Rectangle {
                height: Style.space(22)
                width: kpRow.implicitWidth + Style.space(12)
                radius: height / 2
                color: root.keypadConnected
                  ? Qt.rgba(Commons.Color.accent.r, Commons.Color.accent.g, Commons.Color.accent.b, 0.16)
                  : Qt.rgba(Commons.Color.popups.text.r, Commons.Color.popups.text.g, Commons.Color.popups.text.b, 0.06)
                Row {
                  id: kpRow
                  anchors.centerIn: parent
                  spacing: Style.space(5)
                  Rectangle {
                    width: Style.space(6); height: Style.space(6); radius: width / 2
                    anchors.verticalCenter: parent.verticalCenter
                    color: root.keypadConnected ? Commons.Color.accent : Qt.darker(Commons.Color.popups.text, 2.0)
                  }
                  Text {
                    textFormat: Text.PlainText
                    text: strings.t("panel.keypad")
                    color: root.keypadConnected ? Commons.Color.popups.text : Qt.darker(Commons.Color.popups.text, 1.6)
                    font.family: root.bar ? root.bar.fontFamily : Style.font.family
                    font.pixelSize: Style.font.caption
                    font.bold: root.keypadConnected
                  }
                }
              }

              Rectangle {
                height: Style.space(22)
                width: dpRow.implicitWidth + Style.space(12)
                radius: height / 2
                color: root.dialpadConnected
                  ? Qt.rgba(Commons.Color.accent.r, Commons.Color.accent.g, Commons.Color.accent.b, 0.16)
                  : Qt.rgba(Commons.Color.popups.text.r, Commons.Color.popups.text.g, Commons.Color.popups.text.b, 0.06)
                Row {
                  id: dpRow
                  anchors.centerIn: parent
                  spacing: Style.space(5)
                  Rectangle {
                    width: Style.space(6); height: Style.space(6); radius: width / 2
                    anchors.verticalCenter: parent.verticalCenter
                    color: root.dialpadConnected
                      ? (root.dialpadBattery >= 0 && root.dialpadBattery <= 15 ? Commons.Color.urgent : Commons.Color.accent)
                      : Qt.darker(Commons.Color.popups.text, 2.0)
                  }
                  Text {
                    textFormat: Text.PlainText
                    text: root.dialpadConnected && root.dialpadBattery >= 0
                      ? strings.t("panel.dialpad") + " " + Commons.I18n.formatNumber(root.dialpadBattery) + "%"
                      : strings.t("panel.dialpad")
                    color: root.dialpadConnected ? Commons.Color.popups.text : Qt.darker(Commons.Color.popups.text, 1.6)
                    font.family: root.bar ? root.bar.fontFamily : Style.font.family
                    font.pixelSize: Style.font.caption
                    font.bold: root.dialpadConnected
                  }
                }
              }
            }
          }

          Row {
            width: parent.width
            spacing: Style.space(8)
            visible: root.daemonRunning

            Text {
              textFormat: Text.PlainText
              width: root.activeWindowClass !== "" && !root.hasProfileForWindow
                ? Math.max(Style.space(80), parent.width - createProfileBtn.implicitWidth - Style.space(8))
                : parent.width
              elide: Text.ElideRight
              anchors.verticalCenter: parent.verticalCenter
              color: Qt.darker(Commons.Color.popups.text, 1.5)
              font.family: root.bar ? root.bar.fontFamily : Style.font.family
              font.pixelSize: Style.font.caption
              text: root.activeWindowClass !== ""
                ? strings.t("panel.window").arg(root.activeWindowClass)
                : (!root.anyConnected ? strings.t("panel.noDevice") : "")
            }

            Button {
              id: createProfileBtn
              visible: root.activeWindowClass !== "" && !root.hasProfileForWindow
              text: strings.t("panel.createProfile").arg(root.activeWindowClass)
              fontSize: Style.font.caption
              bordered: true
              horizontalPadding: Style.space(8)
              verticalPadding: Style.space(3)
              onClicked: root.runMxcc(["create-profile", "--window-class", root.activeWindowClass])
            }
          }

          Row {
            width: parent.width
            spacing: Style.space(8)
            visible: root.daemonRunning && root.keypadConnected

            Text {
              id: brightLabel
              textFormat: Text.PlainText
              anchors.verticalCenter: parent.verticalCenter
              color: Qt.darker(Commons.Color.popups.text, 1.45)
              font.family: root.bar ? root.bar.fontFamily : Style.font.family
              font.pixelSize: Style.font.caption
              text: "\uf185  " + strings.t("panel.brightness").arg(Commons.I18n.formatNumber(Math.round(brightSlider.liveValue)))
            }

            PanelSlider {
              id: brightSlider
              bar: root.bar
              width: Math.max(Style.space(100), parent.width - brightLabel.implicitWidth - Style.space(12))
              minimum: 0
              maximum: 100
              step: 5
              integer: true
              value: root.keypadBrightness
              onReleased: function(v) {
                var rounded = Math.max(0, Math.min(100, Math.round(v)))
                if (rounded !== root.keypadBrightness) {
                  root.runMxcc(["brightness", String(rounded)])
                }
              }
            }
          }

          Text {
            textFormat: Text.PlainText
            width: parent.width
            wrapMode: Text.WordWrap
            visible: !root.daemonRunning
            color: Commons.Color.warning
            font.family: root.bar ? root.bar.fontFamily : Style.font.family
            font.pixelSize: Style.font.body
            text: strings.t("panel.daemonDown") + " — " + strings.t("panel.startHint")
          }
        }

        PanelSeparator { visible: root.daemonRunning }

        // ---- profiles strip
        Column {
          width: parent.width
          spacing: Style.space(6)
          visible: root.daemonRunning && root.profileList.length > 0

          Row {
            width: parent.width
            spacing: Style.space(8)
            PanelSectionHeader {
              text: strings.t("panel.profiles")
              anchors.verticalCenter: parent.verticalCenter
            }
            Text {
              textFormat: Text.PlainText
              visible: root.isPinned
              text: "(" + strings.t("panel.pinned") + ")"
              color: Commons.Color.accent
              font.family: root.bar ? root.bar.fontFamily : Style.font.family
              font.pixelSize: Style.font.caption
              anchors.verticalCenter: parent.verticalCenter
            }
          }

          Flow {
            width: parent.width
            spacing: Style.space(5)

            Repeater {
              model: root.profileList
              delegate: Button {
                required property var modelData
                text: String(modelData.name || modelData.id)
                fontSize: Style.font.caption
                selected: String(modelData.id) === root.profileId
                bordered: true
                horizontalPadding: Style.space(8)
                verticalPadding: Style.space(3)
                onClicked: root.runMxcc(["set", String(modelData.id)])
              }
            }

            Button {
              visible: root.isPinned
              text: strings.t("panel.auto")
              iconText: "\uf021"
              iconSize: Style.font.caption
              fontSize: Style.font.caption
              bordered: true
              horizontalPadding: Style.space(8)
              verticalPadding: Style.space(3)
              onClicked: root.runMxcc(["set", "auto"])
            }

            Button {
              visible: !root.profileBuiltin && root.profileId !== ""
              text: strings.t("panel.resetProfile")
              iconText: "\uf0e2"
              iconSize: Style.font.caption
              fontSize: Style.font.caption
              bordered: true
              horizontalPadding: Style.space(8)
              verticalPadding: Style.space(3)
              onClicked: root.runMxcc(["reset-profile", root.profileId])
            }
          }
        }

        PanelSeparator { visible: root.daemonRunning }

        // ---- keypad 3x3 LCD preview + page/folder switcher + swap
        Column {
          width: parent.width
          spacing: Style.space(6)
          visible: root.daemonRunning && root.keyList.length === 9

          Row {
            width: parent.width
            spacing: Style.space(6)

            PanelSectionHeader {
              text: root.folderId !== ""
                ? strings.t("panel.folderTitle").arg(root.folderName || root.folderId)
                : (root.pageCount > 1
                  ? strings.t("panel.pages").arg(Commons.I18n.formatNumber(root.pageIndex + 1)).arg(Commons.I18n.formatNumber(root.pageCount)).arg(root.pageName)
                  : strings.t("panel.keypadSingle"))
              anchors.verticalCenter: parent.verticalCenter
            }

            Button {
              visible: root.folderId !== ""
              text: strings.t("panel.folderBack")
              iconText: "\uf060"
              iconSize: Style.font.caption
              fontSize: Style.font.caption
              bordered: true
              horizontalPadding: Style.space(8)
              verticalPadding: Style.space(2)
              onClicked: root.runMxcc(["folder", "back"])
            }

            Button {
              text: strings.t("panel.swapKeys")
              iconText: "\uf0ec"
              iconSize: Style.font.caption
              fontSize: Style.font.caption
              bordered: true
              selected: root.swapMode
              horizontalPadding: Style.space(7)
              verticalPadding: Style.space(2)
              onClicked: {
                root.swapMode = !root.swapMode
                root.swapFirstKey = -1
                if (root.swapMode) root.cancelEditing()
              }
            }
          }

          // Page pills + quick folder pills + structure actions in Edit mode
          Flow {
            width: parent.width
            spacing: Style.space(4)
            visible: root.folderId === "" && (root.pageCount > 1 || root.folderList.length > 0 || root.editMode)

            Button {
              visible: root.pageCount > 1
              iconText: "\uf104"
              iconSize: Style.font.caption
              bordered: true
              horizontalPadding: Style.space(7)
              verticalPadding: Style.space(3)
              onClicked: root.runMxcc(["page", "prev"])
            }

            Repeater {
              model: root.pageCount > 1 ? root.pageList : []
              delegate: Button {
                required property var modelData
                text: (Number(modelData.index) + 1) + " · " + String(modelData.name || "")
                fontSize: Style.font.caption
                selected: Number(modelData.index) === root.pageIndex
                bordered: true
                horizontalPadding: Style.space(8)
                verticalPadding: Style.space(3)
                onClicked: root.runMxcc(["page", String(modelData.index)])
              }
            }

            Button {
              visible: root.pageCount > 1
              iconText: "\uf105"
              iconSize: Style.font.caption
              bordered: true
              horizontalPadding: Style.space(7)
              verticalPadding: Style.space(3)
              onClicked: root.runMxcc(["page", "next"])
            }

            Repeater {
              model: root.folderList
              delegate: Button {
                required property var modelData
                text: String(modelData.name || modelData.id)
                iconText: "\uf07b"
                iconSize: Style.font.caption
                fontSize: Style.font.caption
                bordered: true
                horizontalPadding: Style.space(8)
                verticalPadding: Style.space(3)
                onClicked: root.runMxcc(["folder", String(modelData.id)])
              }
            }

            Button {
              visible: root.editMode && root.pageCount < 15
              text: strings.t("panel.addPage")
              fontSize: Style.font.caption
              bordered: true
              horizontalPadding: Style.space(7)
              verticalPadding: Style.space(3)
              onClicked: root.runMxcc(["add-page", "--profile", root.profileId])
            }

            Button {
              visible: root.editMode && root.pageCount > 1
              text: strings.t("panel.removePage")
              fontSize: Style.font.caption
              bordered: true
              horizontalPadding: Style.space(7)
              verticalPadding: Style.space(3)
              onClicked: root.runMxcc(["remove-page", "--profile", root.profileId, "--page", String(root.pageIndex)])
            }

            Button {
              visible: root.editMode
              text: strings.t("panel.addFolder")
              fontSize: Style.font.caption
              bordered: true
              selected: root.addingFolder
              horizontalPadding: Style.space(7)
              verticalPadding: Style.space(3)
              onClicked: root.addingFolder = !root.addingFolder
            }
          }

          // Inline new-folder creation row
          Row {
            visible: root.addingFolder && root.editMode
            width: parent.width
            spacing: Style.space(6)

            TextField {
              id: newFolderField
              width: Math.max(Style.space(120), parent.width - saveFolderBtn.implicitWidth - Style.space(8))
              placeholderText: strings.t("panel.folderNameHint")
              verticalPadding: Style.space(3)
              onAccepted: saveFolderBtn.clicked()
            }

            Button {
              id: saveFolderBtn
              text: strings.t("panel.save")
              fontSize: Style.font.caption
              bordered: true
              selected: true
              horizontalPadding: Style.space(8)
              verticalPadding: Style.space(3)
              onClicked: {
                var nm = newFolderField.text.trim()
                if (nm !== "") {
                  root.runMxcc(["add-folder", nm, "--profile", root.profileId, "--name", nm])
                  newFolderField.text = ""
                  root.addingFolder = false
                }
              }
            }
          }

          // Interactive 3x3 key grid mirroring the physical LCD
          Grid {
            width: parent.width
            columns: 3
            columnSpacing: Style.space(6)
            rowSpacing: Style.space(6)

            Repeater {
              model: root.keyList
              delegate: Rectangle {
                id: keyTile
                required property var modelData
                required property int index

                readonly property color keyAccent: root.resolveSemanticColor(String(modelData.color || ""))
                readonly property bool isActiveKey: !!modelData.active
                readonly property bool isEditingThis: root.editingTarget === "key" && root.editingKeyIndex === index
                readonly property bool isSwapSource: root.swapMode && root.swapFirstKey === index
                readonly property bool hasColor: String(modelData.color || "") !== ""
                readonly property bool isFolderKey: String(modelData.bindingValue || "").indexOf("folder:open:") === 0
                readonly property real barProgress: typeof modelData.progress === "number" ? modelData.progress : -1

                width: (body.width - Style.space(12)) / 3
                height: Style.space(50)
                radius: Math.min(8, Style.cornerRadius + 2)
                color: isActiveKey
                  ? keyAccent
                  : (keyMouse.containsMouse
                    ? Qt.rgba(Commons.Color.popups.text.r, Commons.Color.popups.text.g, Commons.Color.popups.text.b, 0.13)
                    : (hasColor
                      ? Qt.rgba(keyAccent.r, keyAccent.g, keyAccent.b, 0.12)
                      : Qt.rgba(Commons.Color.popups.text.r, Commons.Color.popups.text.g, Commons.Color.popups.text.b, 0.06)))
                border.width: (isEditingThis || isSwapSource) ? 2 : 1
                border.color: isSwapSource
                  ? Commons.Color.warning
                  : (isEditingThis
                    ? Commons.Color.accent
                    : (hasColor
                      ? Qt.rgba(keyAccent.r, keyAccent.g, keyAccent.b, 0.45)
                      : Qt.rgba(Commons.Color.popups.text.r, Commons.Color.popups.text.g, Commons.Color.popups.text.b, 0.14)))

                scale: keyMouse.pressed ? 0.96 : 1.0
                Behavior on scale {
                  NumberAnimation { duration: Style.duration(120); easing.type: Easing.OutCubic }
                }

                Rectangle {
                  visible: keyTile.hasColor && !keyTile.isActiveKey
                  anchors.top: parent.top
                  anchors.topMargin: Style.space(3)
                  anchors.horizontalCenter: parent.horizontalCenter
                  width: parent.width * 0.48
                  height: Style.space(2)
                  radius: 1
                  color: keyTile.keyAccent
                }

                Rectangle {
                  visible: keyTile.isFolderKey
                  anchors.top: parent.top
                  anchors.right: parent.right
                  anchors.topMargin: Style.space(4)
                  anchors.rightMargin: Style.space(5)
                  width: Style.space(5)
                  height: Style.space(5)
                  radius: width / 2
                  color: keyTile.isActiveKey ? Commons.Color.background : keyTile.keyAccent
                }

                // Live widget progress bar preview matching physical LCD
                Rectangle {
                  visible: keyTile.barProgress >= 0
                  anchors.bottom: parent.bottom
                  anchors.bottomMargin: Style.space(3)
                  anchors.horizontalCenter: parent.horizontalCenter
                  width: parent.width - Style.space(16)
                  height: Style.space(3)
                  radius: 2
                  color: Qt.rgba(Commons.Color.popups.text.r, Commons.Color.popups.text.g, Commons.Color.popups.text.b, 0.16)

                  Rectangle {
                    width: parent.width * Math.max(0, Math.min(1, keyTile.barProgress))
                    height: parent.height
                    radius: parent.radius
                    color: keyTile.isActiveKey ? Commons.Color.background : keyTile.keyAccent
                  }
                }

                Column {
                  anchors.centerIn: parent
                  width: parent.width - Style.space(10)
                  spacing: Style.space(2)

                  Text {
                    visible: String(modelData.iconGlyph || "") !== ""
                    anchors.horizontalCenter: parent.horizontalCenter
                    textFormat: Text.PlainText
                    text: String(modelData.iconGlyph || "")
                    color: keyTile.isActiveKey ? Commons.Color.background : keyTile.keyAccent
                    font.family: root.bar ? root.bar.fontFamily : Style.font.family
                    font.pixelSize: Style.font.subtitle
                  }

                  Text {
                    anchors.horizontalCenter: parent.horizontalCenter
                    width: parent.width
                    horizontalAlignment: Text.AlignHCenter
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    text: String(modelData.label || ("#" + (index + 1)))
                    color: keyTile.isActiveKey ? Commons.Color.background : Commons.Color.popups.text
                    font.family: root.bar ? root.bar.fontFamily : Style.font.family
                    font.pixelSize: Style.font.caption
                    font.bold: keyTile.isActiveKey
                  }
                }

                MouseArea {
                  id: keyMouse
                  anchors.fill: parent
                  hoverEnabled: true
                  cursorShape: Qt.PointingHandCursor
                  acceptedButtons: Qt.LeftButton | Qt.RightButton
                  onEntered: root.hoveredKeyIndex = keyTile.index
                  onExited: if (root.hoveredKeyIndex === keyTile.index) root.hoveredKeyIndex = -1
                  onClicked: function(mouse) {
                    if (root.swapMode) {
                      if (root.swapFirstKey < 0) {
                        root.swapFirstKey = keyTile.index
                      } else {
                        var a = root.swapFirstKey
                        root.swapFirstKey = -1
                        root.swapMode = false
                        if (a !== keyTile.index) {
                          var sargs = ["swap-keys", String(a), String(keyTile.index), "--profile", root.profileId, "--page", String(root.pageIndex)]
                          if (root.folderId !== "") {
                            sargs.push("--folder")
                            sargs.push(root.folderId)
                          }
                          root.runMxcc(sargs)
                        }
                      }
                    } else if (mouse.button === Qt.RightButton || root.editMode) {
                      root.startEditingKey(keyTile.index)
                    } else {
                      root.runMxcc(["trigger", "key", String(keyTile.index)])
                    }
                  }
                }
              }
            }
          }

          Text {
            textFormat: Text.PlainText
            width: parent.width
            elide: Text.ElideRight
            color: root.swapMode ? Commons.Color.warning : Qt.darker(Commons.Color.popups.text, 1.6)
            font.family: root.bar ? root.bar.fontFamily : Style.font.family
            font.pixelSize: Style.font.caption
            text: {
              if (root.swapMode) {
                return root.swapFirstKey < 0
                  ? strings.t("panel.swapPickFirst")
                  : strings.t("panel.swapPickSecond").arg(Commons.I18n.formatNumber(root.swapFirstKey + 1))
              }
              if (root.hoveredKeyIndex >= 0 && root.hoveredKeyIndex < root.keyList.length) {
                var hk = root.keyList[root.hoveredKeyIndex]
                var hval = String(hk.bindingValue || "")
                var hlp = String(hk.longPressLabel || "")
                var line = hval !== "" ? String(hk.label || "") + "  ·  " + hval : String(hk.label || "")
                if (hlp !== "") line += "  ·  " + strings.t("panel.holdPrefix").arg(hlp)
                if (line !== "") return line
              }
              return root.editMode ? strings.t("panel.editModeHint") : strings.t("panel.editHint")
            }
          }

          // Actions Ring slice editor strip (visible in Edit mode)
          Column {
            visible: root.editMode
            width: parent.width
            spacing: Style.space(4)

            PanelSectionHeader { text: strings.t("panel.ringSection") }

            Flow {
              width: parent.width
              spacing: Style.space(4)

              Repeater {
                model: root.rootRingItems
                delegate: Button {
                  required property var modelData
                  required property int index
                  text: String(modelData.label || ("#" + (index + 1)))
                  iconText: String(modelData.iconGlyph || "")
                  iconSize: Style.font.caption
                  fontSize: Style.font.caption
                  bordered: true
                  selected: root.editingTarget === "ring" && !root.editingRingAppend && root.editingRingIndex === index
                  horizontalPadding: Style.space(7)
                  verticalPadding: Style.space(3)
                  onClicked: root.startEditingRing(index, false)
                }
              }

              Button {
                visible: root.rootRingItems.length < 8
                text: "+"
                fontSize: Style.font.caption
                bordered: true
                selected: root.editingTarget === "ring" && root.editingRingAppend
                horizontalPadding: Style.space(8)
                verticalPadding: Style.space(3)
                onClicked: root.startEditingRing(root.rootRingItems.length, true)
              }
            }
          }

          // ---- universal inline studio editor (Keys, Dialpad buttons, Dial, Roller, Actions Ring)
          Rectangle {
            id: editorCard
            visible: root.editingTarget !== ""
            width: parent.width
            implicitHeight: editorCol.implicitHeight + Style.space(16)
            radius: Style.cornerRadius
            color: Qt.rgba(Commons.Color.popups.text.r, Commons.Color.popups.text.g, Commons.Color.popups.text.b, 0.06)
            border.width: 1
            border.color: Qt.rgba(Commons.Color.accent.r, Commons.Color.accent.g, Commons.Color.accent.b, 0.45)

            Column {
              id: editorCol
              anchors.fill: parent
              anchors.margins: Style.space(8)
              spacing: Style.space(6)

              Row {
                width: parent.width
                spacing: Style.space(6)

                Text {
                  textFormat: Text.PlainText
                  anchors.verticalCenter: parent.verticalCenter
                  text: {
                    if (root.editingTarget === "button") return strings.t("panel.editButtonTitle").arg(root.editingButtonName)
                    if (root.editingTarget === "dial") return strings.t("panel.editDialTitle").arg(root.dialModeName)
                    if (root.editingTarget === "wheel") return strings.t("panel.editWheelTitle")
                    if (root.editingTarget === "ring") return strings.t("panel.editRingTitle").arg(Commons.I18n.formatNumber(root.editingRingIndex + 1))
                    return strings.t("panel.editKeyTitle").arg(Commons.I18n.formatNumber(root.editingKeyIndex + 1))
                  }
                  color: Commons.Color.accent
                  font.family: root.bar ? root.bar.fontFamily : Style.font.family
                  font.pixelSize: Style.font.body
                  font.bold: true
                }

                Button {
                  text: strings.t("panel.catalog")
                  iconText: "\uf009"
                  iconSize: Style.font.caption
                  fontSize: Style.font.caption
                  bordered: true
                  selected: root.showActionPicker
                  horizontalPadding: Style.space(7)
                  verticalPadding: Style.space(2)
                  onClicked: root.showActionPicker = !root.showActionPicker
                }
              }

              // Direction sub-selector for Dial / Roller editing
              Row {
                visible: root.editingTarget === "dial" || root.editingTarget === "wheel"
                spacing: Style.space(4)

                Button {
                  text: "CCW (-)"
                  fontSize: Style.font.caption
                  bordered: true
                  selected: root.editingDirection === "ccw"
                  horizontalPadding: Style.space(7)
                  verticalPadding: Style.space(2)
                  onClicked: {
                    if (root.editingTarget === "dial") root.startEditingDial("ccw")
                    else root.startEditingWheel("ccw")
                  }
                }
                Button {
                  text: "CW (+)"
                  fontSize: Style.font.caption
                  bordered: true
                  selected: root.editingDirection === "cw"
                  horizontalPadding: Style.space(7)
                  verticalPadding: Style.space(2)
                  onClicked: {
                    if (root.editingTarget === "dial") root.startEditingDial("cw")
                    else root.startEditingWheel("cw")
                  }
                }
                Button {
                  visible: root.editingTarget === "dial"
                  text: "Press"
                  fontSize: Style.font.caption
                  bordered: true
                  selected: root.editingDirection === "press"
                  horizontalPadding: Style.space(7)
                  verticalPadding: Style.space(2)
                  onClicked: root.startEditingDial("press")
                }
              }

              // Guided Categorized Action Picker
              Column {
                visible: root.showActionPicker && root.actionCatalog.length > 0
                width: parent.width
                spacing: Style.space(4)

                Flow {
                  width: parent.width
                  spacing: Style.space(4)
                  Repeater {
                    model: root.pickerCategories
                    delegate: Button {
                      required property var modelData
                      required property int index
                      text: modelData
                      fontSize: Style.font.caption
                      bordered: true
                      selected: root.pickerCategory === modelData || (root.pickerCategory === "" && index === 0)
                      horizontalPadding: Style.space(7)
                      verticalPadding: Style.space(2)
                      onClicked: root.pickerCategory = modelData
                    }
                  }
                }

                Flow {
                  width: parent.width
                  spacing: Style.space(4)
                  Repeater {
                    model: root.filteredCatalog
                    delegate: Button {
                      required property var modelData
                      visible: root.editingTarget === "key" || String(modelData.type || "") !== "widget"
                      text: String(modelData.label || "")
                      fontSize: Style.font.caption
                      bordered: true
                      horizontalPadding: Style.space(7)
                      verticalPadding: Style.space(2)
                      onClicked: root.applyCatalogPreset(modelData)
                    }
                  }
                }
              }

              TextField {
                id: editLabelField
                width: parent.width
                placeholderText: strings.t("panel.editLabel")
                verticalPadding: Style.space(4)
                onAccepted: root.saveEditing()
              }

              Flow {
                width: parent.width
                spacing: Style.space(4)
                Button {
                  text: strings.t("panel.typeShortcut")
                  fontSize: Style.font.caption
                  bordered: true
                  selected: root.editType === "shortcut"
                  horizontalPadding: Style.space(8)
                  verticalPadding: Style.space(3)
                  onClicked: root.editType = "shortcut"
                }
                Button {
                  text: strings.t("panel.typeCommand")
                  fontSize: Style.font.caption
                  bordered: true
                  selected: root.editType === "command"
                  horizontalPadding: Style.space(8)
                  verticalPadding: Style.space(3)
                  onClicked: root.editType = "command"
                }
                Button {
                  text: strings.t("panel.typeAction")
                  fontSize: Style.font.caption
                  bordered: true
                  selected: root.editType === "action"
                  horizontalPadding: Style.space(8)
                  verticalPadding: Style.space(3)
                  onClicked: root.editType = "action"
                }
                Button {
                  visible: root.editingTarget === "key"
                  text: strings.t("panel.typeWidget")
                  fontSize: Style.font.caption
                  bordered: true
                  selected: root.editType === "widget"
                  horizontalPadding: Style.space(8)
                  verticalPadding: Style.space(3)
                  onClicked: root.editType = "widget"
                }
              }

              // Value field + interactive keystroke recorder button
              Row {
                width: parent.width
                spacing: Style.space(6)

                TextField {
                  id: editValueField
                  width: root.editType === "shortcut"
                    ? Math.max(Style.space(120), parent.width - recordBtn.implicitWidth - Style.space(6))
                    : parent.width
                  placeholderText: root.recordingChord ? strings.t("panel.pressKeys") : strings.t("panel.editValue")
                  verticalPadding: Style.space(4)
                  onAccepted: root.saveEditing()
                }

                Button {
                  id: recordBtn
                  visible: root.editType === "shortcut"
                  anchors.verticalCenter: parent.verticalCenter
                  text: root.recordingChord ? strings.t("panel.recordingKeys") : strings.t("panel.recordKeys")
                  iconText: "\uf111"
                  iconSize: Style.font.caption
                  fontSize: Style.font.caption
                  bordered: true
                  selected: root.recordingChord
                  horizontalPadding: Style.space(8)
                  verticalPadding: Style.space(4)
                  onClicked: {
                    root.recordingChord = !root.recordingChord
                    if (root.recordingChord) chordCatcher.forceActiveFocus()
                  }
                }
              }

              TextField {
                id: editIconField
                visible: root.editingTarget === "key" || root.editingTarget === "button" || root.editingTarget === "ring"
                width: parent.width
                placeholderText: strings.t("panel.editIcon")
                verticalPadding: Style.space(4)
                onAccepted: root.saveEditing()
              }

              Flow {
                width: parent.width
                spacing: Style.space(4)
                visible: (root.editingTarget === "key" || root.editingTarget === "button" || root.editingTarget === "ring") && root.filteredIcons.length > 0

                Repeater {
                  model: root.filteredIcons
                  delegate: Rectangle {
                    required property var modelData
                    readonly property bool isChosen: editIconField.text === modelData.name
                    width: Style.space(26)
                    height: Style.space(24)
                    radius: Style.space(5)
                    color: isChosen
                      ? Commons.Color.accent
                      : Qt.rgba(Commons.Color.popups.text.r, Commons.Color.popups.text.g, Commons.Color.popups.text.b, 0.08)
                    border.width: 1
                    border.color: isChosen
                      ? Commons.Color.accent
                      : Qt.rgba(Commons.Color.popups.text.r, Commons.Color.popups.text.g, Commons.Color.popups.text.b, 0.16)

                    Text {
                      anchors.centerIn: parent
                      textFormat: Text.PlainText
                      text: modelData.glyph !== "" ? modelData.glyph : modelData.name.slice(0, 2)
                      color: isChosen ? Commons.Color.background : Commons.Color.popups.text
                      font.family: root.bar ? root.bar.fontFamily : Style.font.family
                      font.pixelSize: Style.font.body
                    }

                    MouseArea {
                      anchors.fill: parent
                      cursorShape: Qt.PointingHandCursor
                      onClicked: editIconField.text = modelData.name
                    }
                  }
                }
              }

              TextField {
                id: editImageField
                visible: root.editingTarget === "key"
                width: parent.width
                placeholderText: strings.t("panel.editImage")
                verticalPadding: Style.space(4)
                onAccepted: root.saveEditing()
              }

              Column {
                visible: root.editingTarget === "button"
                width: parent.width
                spacing: Style.space(4)

                Row {
                  spacing: Style.space(4)
                  Button {
                    text: strings.t("panel.typeAction")
                    fontSize: Style.font.caption
                    bordered: true
                    selected: root.editLongType === "action"
                    horizontalPadding: Style.space(7)
                    verticalPadding: Style.space(2)
                    onClicked: root.editLongType = "action"
                  }
                  Button {
                    text: strings.t("panel.typeShortcut")
                    fontSize: Style.font.caption
                    bordered: true
                    selected: root.editLongType === "shortcut"
                    horizontalPadding: Style.space(7)
                    verticalPadding: Style.space(2)
                    onClicked: root.editLongType = "shortcut"
                  }
                  Button {
                    text: strings.t("panel.typeCommand")
                    fontSize: Style.font.caption
                    bordered: true
                    selected: root.editLongType === "command"
                    horizontalPadding: Style.space(7)
                    verticalPadding: Style.space(2)
                    onClicked: root.editLongType = "command"
                  }
                }

                TextField {
                  id: editLongValueField
                  width: parent.width
                  placeholderText: strings.t("panel.editLongValue")
                  verticalPadding: Style.space(4)
                  onAccepted: root.saveEditing()
                }
              }

              Row {
                visible: root.editingTarget === "key" || root.editingTarget === "button" || root.editingTarget === "ring"
                spacing: Style.space(6)
                Repeater {
                  model: root.colorChoices
                  delegate: Rectangle {
                    required property var modelData
                    width: Style.space(20)
                    height: Style.space(20)
                    radius: width / 2
                    color: modelData.id === ""
                      ? Qt.rgba(Commons.Color.popups.text.r, Commons.Color.popups.text.g, Commons.Color.popups.text.b, 0.20)
                      : root.resolveSemanticColor(modelData.id)
                    border.width: root.editColor === modelData.id ? 2 : 1
                    border.color: root.editColor === modelData.id
                      ? Commons.Color.popups.text
                      : Qt.rgba(Commons.Color.popups.text.r, Commons.Color.popups.text.g, Commons.Color.popups.text.b, 0.25)

                    MouseArea {
                      anchors.fill: parent
                      cursorShape: Qt.PointingHandCursor
                      onClicked: root.editColor = modelData.id
                    }
                  }
                }
              }

              Row {
                spacing: Style.space(6)
                Button {
                  text: strings.t("panel.save")
                  fontSize: Style.font.caption
                  bordered: true
                  selected: true
                  horizontalPadding: Style.space(10)
                  verticalPadding: Style.space(4)
                  onClicked: root.saveEditing()
                }
                Button {
                  visible: root.editingTarget === "ring" && !root.editingRingAppend && root.rootRingItems.length > 1
                  text: strings.t("panel.removeSlice")
                  fontSize: Style.font.caption
                  bordered: true
                  horizontalPadding: Style.space(8)
                  verticalPadding: Style.space(4)
                  onClicked: {
                    root.runMxcc(["set-ring-item", "--profile", root.profileId, "--index", String(root.editingRingIndex), "--remove"])
                    root.cancelEditing()
                  }
                }
                Button {
                  text: strings.t("panel.cancel")
                  fontSize: Style.font.caption
                  bordered: true
                  horizontalPadding: Style.space(10)
                  verticalPadding: Style.space(4)
                  onClicked: root.cancelEditing()
                }
              }
            }
          }
        }

        PanelSeparator { visible: root.daemonRunning && (root.dialModes.length > 0 || root.buttonList.length > 0) }

        // ---- dial modes, sensitivity + acceleration, clickable dial/roller editors & dialpad buttons
        Column {
          width: parent.width
          spacing: Style.space(6)
          visible: root.daemonRunning && (root.dialModes.length > 0 || root.buttonList.length > 0)

          PanelSectionHeader { text: strings.t("panel.dialSection") }

          Flow {
            width: parent.width
            spacing: Style.space(5)
            visible: root.dialModes.length > 0

            Repeater {
              model: root.dialModes
              delegate: Button {
                required property var modelData
                text: String(modelData.name || modelData.id)
                iconText: String(modelData.iconGlyph || "")
                iconSize: Style.font.caption
                fontSize: Style.font.caption
                selected: String(modelData.id) === root.dialModeId
                bordered: true
                horizontalPadding: Style.space(8)
                verticalPadding: Style.space(3)
                onClicked: root.runMxcc(["dial", String(modelData.id)])
              }
            }
          }

          // Active dial & roller summaries (right-click or Edit mode opens inline editor!)
          Row {
            width: parent.width
            spacing: Style.space(10)
            visible: !!(root.dialInfo.cw || root.dialInfo.ccw || root.wheelInfo.cw)

            Rectangle {
              visible: !!(root.dialInfo.cw || root.dialInfo.ccw)
              height: Style.space(22)
              width: dialSumText.implicitWidth + Style.space(10)
              radius: Style.space(5)
              color: dialSumMouse.containsMouse
                ? Qt.rgba(Commons.Color.popups.text.r, Commons.Color.popups.text.g, Commons.Color.popups.text.b, 0.10)
                : "transparent"
              border.width: root.editingTarget === "dial" ? 1 : 0
              border.color: Commons.Color.accent

              Text {
                id: dialSumText
                anchors.centerIn: parent
                textFormat: Text.PlainText
                color: Qt.darker(Commons.Color.popups.text, 1.35)
                font.family: root.bar ? root.bar.fontFamily : Style.font.family
                font.pixelSize: Style.font.caption
                text: "\uf013  " + String(root.dialInfo.ccw || "-") + " / " + String(root.dialInfo.cw || "-")
              }

              MouseArea {
                id: dialSumMouse
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                acceptedButtons: Qt.LeftButton | Qt.RightButton
                onClicked: function(mouse) {
                  if (mouse.button === Qt.RightButton || root.editMode) root.startEditingDial("cw")
                }
              }
            }

            Rectangle {
              visible: !!(root.wheelInfo.cw || root.wheelInfo.ccw)
              height: Style.space(22)
              width: wheelSumText.implicitWidth + Style.space(10)
              radius: Style.space(5)
              color: wheelSumMouse.containsMouse
                ? Qt.rgba(Commons.Color.popups.text.r, Commons.Color.popups.text.g, Commons.Color.popups.text.b, 0.10)
                : "transparent"
              border.width: root.editingTarget === "wheel" ? 1 : 0
              border.color: Commons.Color.accent

              Text {
                id: wheelSumText
                anchors.centerIn: parent
                textFormat: Text.PlainText
                color: Qt.darker(Commons.Color.popups.text, 1.35)
                font.family: root.bar ? root.bar.fontFamily : Style.font.family
                font.pixelSize: Style.font.caption
                text: strings.t("panel.roller") + ": " + String(root.wheelInfo.ccw || "-") + " / " + String(root.wheelInfo.cw || "-")
              }

              MouseArea {
                id: wheelSumMouse
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                acceptedButtons: Qt.LeftButton | Qt.RightButton
                onClicked: function(mouse) {
                  if (mouse.button === Qt.RightButton || root.editMode) root.startEditingWheel("cw")
                }
              }
            }
          }

          Row {
            width: parent.width
            spacing: Style.space(6)
            visible: root.dialModes.length > 0

            Text {
              id: stepLabel
              textFormat: Text.PlainText
              anchors.verticalCenter: parent.verticalCenter
              color: Qt.darker(Commons.Color.popups.text, 1.45)
              font.family: root.bar ? root.bar.fontFamily : Style.font.family
              font.pixelSize: Style.font.caption
              text: strings.t("panel.dialStep").arg(Commons.I18n.formatNumber(Math.round(dialSlider.liveValue)))
            }

            PanelSlider {
              id: dialSlider
              bar: root.bar
              width: Math.max(Style.space(80), parent.width - stepLabel.implicitWidth - accelBtn.implicitWidth - Style.space(16))
              minimum: 1
              maximum: 30
              step: 1
              integer: true
              value: root.dialStep
              onReleased: function(v) {
                var rounded = Math.max(1, Math.min(30, Math.round(v)))
                if (rounded !== root.dialStep) {
                  root.runMxcc(["step", "dial", String(rounded)])
                }
              }
            }

            Button {
              id: accelBtn
              anchors.verticalCenter: parent.verticalCenter
              text: strings.t("panel.accel")
              iconText: "\uf0e7"
              iconSize: Style.font.caption
              fontSize: Style.font.caption
              bordered: true
              selected: root.dialAccel
              horizontalPadding: Style.space(7)
              verticalPadding: Style.space(3)
              onClicked: root.runMxcc(["accel", root.dialAccel ? "off" : "on"])
            }
          }

          // 4 round dialpad buttons (shows both Long-Press and Hold-and-Turn Clutch!)
          Grid {
            width: parent.width
            columns: 2
            columnSpacing: Style.space(6)
            rowSpacing: Style.space(5)
            visible: root.buttonList.length > 0

            Repeater {
              model: root.buttonList
              delegate: Rectangle {
                id: btnTile
                required property var modelData
                readonly property bool isEditingThis: root.editingTarget === "button" && root.editingButtonName === String(modelData.name)
                readonly property string lpLabel: String(modelData.longPressLabel || "")
                readonly property string hdLabel: String(modelData.holdDialLabel || "")
                readonly property string subMeta: {
                  var parts = []
                  if (lpLabel !== "") parts.push(strings.t("panel.holdPrefix").arg(lpLabel))
                  if (hdLabel !== "") parts.push(strings.t("panel.clutchPrefix").arg(hdLabel))
                  return parts.join(" · ")
                }
                readonly property color btnAccent: root.resolveSemanticColor(String(modelData.color || ""))

                width: (body.width - Style.space(6)) / 2
                height: subMeta !== "" ? Style.space(42) : Style.space(30)
                radius: Math.min(7, Style.cornerRadius + 1)
                color: btnMouse.containsMouse
                  ? Qt.rgba(Commons.Color.popups.text.r, Commons.Color.popups.text.g, Commons.Color.popups.text.b, 0.13)
                  : Qt.rgba(Commons.Color.popups.text.r, Commons.Color.popups.text.g, Commons.Color.popups.text.b, 0.06)
                border.width: isEditingThis ? 2 : 1
                border.color: isEditingThis
                  ? Commons.Color.accent
                  : Qt.rgba(Commons.Color.popups.text.r, Commons.Color.popups.text.g, Commons.Color.popups.text.b, 0.16)

                scale: btnMouse.pressed ? 0.97 : 1.0
                Behavior on scale {
                  NumberAnimation { duration: Style.duration(120); easing.type: Easing.OutCubic }
                }

                Column {
                  anchors.centerIn: parent
                  width: parent.width - Style.space(12)
                  spacing: Style.space(1)

                  Row {
                    anchors.horizontalCenter: parent.horizontalCenter
                    spacing: Style.space(5)

                    Text {
                      visible: String(btnTile.modelData.iconGlyph || "") !== ""
                      textFormat: Text.PlainText
                      text: String(btnTile.modelData.iconGlyph || "")
                      color: btnTile.btnAccent
                      font.family: root.bar ? root.bar.fontFamily : Style.font.family
                      font.pixelSize: Style.font.caption
                    }

                    Text {
                      textFormat: Text.PlainText
                      text: String(btnTile.modelData.label || btnTile.modelData.name)
                      color: Commons.Color.popups.text
                      font.family: root.bar ? root.bar.fontFamily : Style.font.family
                      font.pixelSize: Style.font.caption
                    }
                  }

                  Text {
                    visible: btnTile.subMeta !== ""
                    anchors.horizontalCenter: parent.horizontalCenter
                    width: parent.width
                    horizontalAlignment: Text.AlignHCenter
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    text: btnTile.subMeta
                    color: Qt.darker(Commons.Color.popups.text, 1.55)
                    font.family: root.bar ? root.bar.fontFamily : Style.font.family
                    font.pixelSize: Math.max(9, Style.font.caption - 2)
                  }
                }

                MouseArea {
                  id: btnMouse
                  anchors.fill: parent
                  hoverEnabled: true
                  cursorShape: Qt.PointingHandCursor
                  acceptedButtons: Qt.LeftButton | Qt.RightButton
                  onClicked: function(mouse) {
                    if (mouse.button === Qt.RightButton || root.editMode) {
                      root.startEditingButton(btnTile.modelData)
                    } else {
                      root.runMxcc(["trigger", "button", String(btnTile.modelData.name)])
                    }
                  }
                }
              }
            }
          }
        }

        Text {
          textFormat: Text.PlainText
          visible: root.lastNotice !== "" && root.lastError === ""
          width: parent.width
          elide: Text.ElideMiddle
          color: Commons.Color.accent
          font.family: root.bar ? root.bar.fontFamily : Style.font.family
          font.pixelSize: Style.font.caption
          text: root.lastNotice
        }

        Text {
          textFormat: Text.PlainText
          visible: root.lastError !== ""
          width: parent.width
          wrapMode: Text.WordWrap
          color: Commons.Color.urgent
          font.family: root.bar ? root.bar.fontFamily : Style.font.family
          font.pixelSize: Style.font.caption
          text: root.lastError
        }

        PanelSeparator { visible: root.daemonRunning }

        // ---- footer actions
        Flow {
          width: parent.width
          spacing: Style.space(5)
          visible: root.daemonRunning

          Button {
            text: root.editMode ? strings.t("panel.editing") : strings.t("panel.edit")
            iconText: "\uf044"
            iconSize: Style.font.caption
            fontSize: Style.font.caption
            bordered: true
            selected: root.editMode
            horizontalPadding: Style.space(8)
            verticalPadding: Style.space(4)
            onClicked: {
              root.editMode = !root.editMode
              if (!root.editMode) {
                root.cancelEditing()
                root.addingFolder = false
              }
            }
          }

          Button {
            visible: root.ringItems.length > 0
            text: strings.t("panel.ring")
            iconText: "\uf192"
            iconSize: Style.font.caption
            fontSize: Style.font.caption
            bordered: true
            selected: root.ringOpen
            horizontalPadding: Style.space(8)
            verticalPadding: Style.space(4)
            onClicked: {
              root.close()
              root.runMxcc(["ring", "toggle"])
            }
          }

          Button {
            text: strings.t("panel.backup")
            iconText: "\uf019"
            iconSize: Style.font.caption
            fontSize: Style.font.caption
            bordered: true
            horizontalPadding: Style.space(8)
            verticalPadding: Style.space(4)
            onClicked: root.runMxcc(["export"])
          }

          Button {
            text: strings.t("panel.repaint")
            iconText: "\uf021"
            iconSize: Style.font.caption
            fontSize: Style.font.caption
            bordered: true
            horizontalPadding: Style.space(8)
            verticalPadding: Style.space(4)
            onClicked: root.runMxcc(["repaint"])
          }

          Button {
            text: strings.t("panel.reload")
            fontSize: Style.font.caption
            bordered: true
            horizontalPadding: Style.space(8)
            verticalPadding: Style.space(4)
            onClicked: root.runMxcc(["reload"])
          }

          Button {
            text: strings.t("panel.identify")
            fontSize: Style.font.caption
            bordered: true
            enabled: root.keypadConnected
            horizontalPadding: Style.space(8)
            verticalPadding: Style.space(4)
            onClicked: root.runMxcc(["identify"])
          }
        }
      }
    }
  }
}
