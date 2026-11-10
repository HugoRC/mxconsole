import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// The MX Creative Console widget: a bar icon showing whether the console is
// attached, and a popup that names the active profile and lets you switch it.
//
// This file is hosted inside the running Omarchy shell. It never talks to the
// hardware itself — the mxconsole daemon owns the device and writes a status
// file, and this reads that file. Switching profiles is delegated back to the
// daemon through the mxcc command line, so the two halves stay decoupled and
// the widget cannot drift out of step with what the keys are actually doing.
Panel {
  id: root
  moduleName: "hugo.mxconsole"
  ipcTarget: "hugo.mxconsole"

  // Strings follow Setup > Language; a missing translation falls back to
  // English, then to the key.
  Commons.Translations {
    id: strings
    directory: Qt.resolvedUrl("i18n")
  }

  // Panel does not define these the way BarWidget does, and this widget is a
  // bar button, so lift them off the host bar the same way the built-ins do.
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

  readonly property string profileId: root.status && root.status.profile ? root.status.profile : ""
  readonly property string profileName: root.status && root.status.profileName ? root.status.profileName : ""
  readonly property var profileList: root.status && root.status.profiles ? root.status.profiles : []
  readonly property var keyList: root.status && root.status.keys ? root.status.keys : []
  readonly property var buttonList: root.status && root.status.buttons ? root.status.buttons : []
  readonly property var windowInfo: root.status && root.status.window ? root.status.window : ({})

  readonly property int pollInterval: Math.max(1000, Number(root.setting("pollIntervalMs", 4000)))
  readonly property bool showProfileName: root.setting("showProfileName", false) === true

  // A 3x3 grid glyph reads as the keypad; it dims when nothing is attached so
  // the bar shows "installed but unplugged" at a glance.
  readonly property string glyph: "\uf0ce"
  readonly property color iconColor: root.anyConnected ? root.barForeground : Qt.darker(root.barForeground, 1.6)

  readonly property string barLabel: {
    if (!root.daemonRunning) return ""
    if (root.showProfileName && root.profileName !== "") return root.profileName
    return ""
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

  // The daemon only rewrites the file on a state change, so a slow poll is
  // enough to notice it starting after the shell did, and cheap enough to
  // leave running.
  Timer {
    interval: root.pollInterval
    running: true
    repeat: true
    onTriggered: root.refresh()
  }

  // ---------------------------------------------------------------- commands

  property string pendingToast: ""

  function runMxcc(args) {
    commandRunner.argv = [root.mxccPath].concat(args)
    commandRunner.running = true
  }

  Process {
    id: commandRunner
    property var argv: []
    running: false
    command: argv
    onExited: function(code) {
      root.pendingToast = ""
      root.refresh()
    }
  }

  // ------------------------------------------------------------------- bar

  WidgetButton {
    id: barButton
    anchors.fill: parent
    bar: root.bar
    text: root.barLabel !== "" ? root.glyph + "  " + root.barLabel : root.glyph
    fontSize: Style.bar.iconFont
    foreground: root.iconColor
    tooltipText: root.anyConnected
      ? (root.profileName !== "" ? root.profileName : strings.t("panel.title"))
      : strings.t("bar.open")
    onPressed: root.toggle()
  }

  // Row is only used to measure the label's width; the button paints the text.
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
    contentWidth: popup.fittedContentWidth(Style.space(360))
    contentHeight: popup.fittedContentHeight(body.implicitHeight + Style.space(28))

    PanelKeyCatcher {
      anchors.fill: parent
      onCloseRequested: root.close()

      Column {
        id: body
        width: parent.width
        spacing: Style.space(12)

        // ---- header: what is attached
        Column {
          width: parent.width
          spacing: Style.space(4)

          Text {
            textFormat: Text.PlainText
            text: strings.t("panel.title")
            color: root.barForeground
            font.family: root.bar ? root.bar.fontFamily : Style.font.family
            font.pixelSize: Style.font.title
            font.bold: true
          }

          Text {
            textFormat: Text.PlainText
            width: parent.width
            wrapMode: Text.WordWrap
            color: Qt.darker(root.barForeground, 1.5)
            font.family: root.bar ? root.bar.fontFamily : Style.font.family
            font.pixelSize: Style.font.body
            text: {
              if (!root.daemonRunning) return strings.t("panel.daemonDown")
              if (!root.anyConnected) return strings.t("panel.noDevice")
              var parts = []
              if (root.keypadConnected) parts.push("keypad")
              if (root.dialpadConnected) parts.push("dialpad")
              return strings.t("panel.connected").arg(parts.join(" + "))
            }
          }
        }

        PanelSeparator { }

        // ---- the active profile and the nine keys
        Column {
          width: parent.width
          spacing: Style.space(6)

          Row {
            width: parent.width
            spacing: Style.space(8)

            Text {
              textFormat: Text.PlainText
              text: strings.t("panel.profile")
              color: Qt.darker(root.barForeground, 1.5)
              font.family: root.bar ? root.bar.fontFamily : Style.font.family
              font.pixelSize: Style.font.body
            }

            Text {
              textFormat: Text.PlainText
              text: root.profileName !== "" ? root.profileName : strings.t("panel.none")
              color: root.barForeground
              font.family: root.bar ? root.bar.fontFamily : Style.font.family
              font.pixelSize: Style.font.body
              font.bold: true
            }

            Text {
              textFormat: Text.PlainText
              visible: !!(root.status && root.status.pinned)
              text: strings.t("panel.pinned")
              color: Qt.darker(root.barForeground, 1.4)
              font.family: root.bar ? root.bar.fontFamily : Style.font.family
              font.pixelSize: Style.font.caption
            }
          }

          // The key map, in the layout it appears on the device.
          Grid {
            width: parent.width
            columns: 3
            columnSpacing: Style.space(4)
            rowSpacing: Style.space(4)
            visible: root.keyList.length === 9

            Repeater {
              model: root.keyList
              delegate: Rectangle {
                required property var modelData
                width: (body.width - Style.space(8)) / 3
                height: Style.space(30)
                color: Qt.rgba(root.barForeground.r, root.barForeground.g, root.barForeground.b, 0.06)
                radius: Math.min(4, Style.cornerRadius)

                Text {
                  anchors.centerIn: parent
                  textFormat: Text.PlainText
                  width: parent.width - Style.space(8)
                  elide: Text.ElideRight
                  horizontalAlignment: Text.AlignHCenter
                  text: String(modelData.label || "")
                  color: root.barForeground
                  font.family: root.bar ? root.bar.fontFamily : Style.font.family
                  font.pixelSize: Style.font.caption
                }
              }
            }
          }

          // The dialpad's own four buttons, listed separately because they
          // only exist when that half of the console is connected.
          Column {
            width: parent.width
            spacing: Style.space(4)
            visible: root.dialpadConnected && root.buttonList.length > 0

            Text {
              textFormat: Text.PlainText
              text: strings.t("panel.dialpad")
              color: Qt.darker(root.barForeground, 1.5)
              font.family: root.bar ? root.bar.fontFamily : Style.font.family
              font.pixelSize: Style.font.caption
            }

            Grid {
              width: parent.width
              columns: 2
              columnSpacing: Style.space(4)
              rowSpacing: Style.space(4)

              Repeater {
                model: root.buttonList

                delegate: Rectangle {
                  required property var modelData
                  width: (body.width - Style.space(4)) / 2
                  height: Style.space(28)
                  color: Qt.rgba(root.barForeground.r, root.barForeground.g, root.barForeground.b, 0.06)
                  radius: Math.min(4, Style.cornerRadius)

                  Text {
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    width: parent.width - Style.space(8)
                    elide: Text.ElideRight
                    horizontalAlignment: Text.AlignHCenter
                    text: String(modelData.label || "")
                    color: root.barForeground
                    font.family: root.bar ? root.bar.fontFamily : Style.font.family
                    font.pixelSize: Style.font.caption
                  }
                }
              }
            }
          }
        }

        PanelSeparator { }

        // ---- profile list
        Column {
          width: parent.width
          spacing: Style.space(2)

          Repeater {
            model: root.profileList
            delegate: Rectangle {
              required property var modelData
              width: parent.width
              height: Style.space(30)
              color: (modelData.id === root.profileId)
                ? Qt.rgba(root.barForeground.r, root.barForeground.g, root.barForeground.b, 0.08)
                : "transparent"
              radius: Math.min(4, Style.cornerRadius)

              Text {
                anchors.verticalCenter: parent.verticalCenter
                anchors.left: parent.left
                anchors.leftMargin: Style.space(8)
                textFormat: Text.PlainText
                text: String(modelData.name || modelData.id)
                color: root.barForeground
                font.family: root.bar ? root.bar.fontFamily : Style.font.family
                font.pixelSize: Style.font.body
                font.bold: modelData.id === root.profileId
              }

              MouseArea {
                anchors.fill: parent
                cursorShape: Qt.PointingHandCursor
                onClicked: root.runMxcc(["set", String(modelData.id)])
              }
            }
          }
        }

        PanelSeparator { }

        Row {
          width: parent.width
          spacing: Style.space(8)

          Button {
            text: strings.t("panel.auto")
            bordered: true
            onClicked: root.runMxcc(["set", "auto"])
          }

          Button {
            text: strings.t("panel.reload")
            bordered: true
            onClicked: root.runMxcc(["reload"])
          }

          Button {
            text: strings.t("panel.identify")
            bordered: true
            enabled: root.keypadConnected
            onClicked: root.runMxcc(["identify"])
          }
        }

        Text {
          textFormat: Text.PlainText
          width: parent.width
          wrapMode: Text.WordWrap
          visible: !root.daemonRunning
          color: Qt.darker(root.barForeground, 1.5)
          font.family: root.bar ? root.bar.fontFamily : Style.font.family
          font.pixelSize: Style.font.caption
          text: strings.t("panel.startHint")
        }
      }
    }
  }
}
