import QtQuick
import Quickshell
import Quickshell.Wayland
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// Radial Actions Ring 2.0 overlay (Logi Options+ parity + nested Sub-Rings),
// rendered natively in the Omarchy shell at the cursor position.
// Usable with mouse, keyboard (arrows / Tab / 1-8 / Enter / Backspace / Esc),
// OR one-handed via the MX Dialpad wheel + buttons.
OverlayWindow {
  id: overlay

  property bool ringOpen: false
  property int ringX: 640
  property int ringY: 400
  property int ringDepth: 0
  property string ringTitle: ""
  property int ringSelectedIndex: 0
  property string profileName: ""
  property string fontFamily: Style.font.family
  property string hintText: "Clic / Enter · Esc"
  property string backText: "Volver"
  property var items: []
  property var colorResolver: null

  signal activateRequested(int index)
  signal backRequested()
  signal closeRequested()

  shown: ringOpen
  shownLayer: WlrLayer.Overlay
  shownKeyboardFocus: WlrKeyboardFocus.Exclusive

  property int activeIndex: 0
  property bool hasMouseHover: false

  onRingSelectedIndexChanged: {
    overlay.activeIndex = overlay.ringSelectedIndex
    overlay.hasMouseHover = false
  }

  onRingDepthChanged: {
    overlay.activeIndex = overlay.ringSelectedIndex
    overlay.hasMouseHover = false
  }

  onRingOpenChanged: {
    if (ringOpen) {
      overlay.activeIndex = overlay.ringSelectedIndex
      overlay.hasMouseHover = false
      keyTrap.forceActiveFocus()
    }
  }

  function resolveColor(role) {
    if (colorResolver) return colorResolver(role)
    if (!role || role === "accent") return Commons.Color.accent
    if (role.charAt(0) === "#") return role
    if (role === "red") return Commons.Color.urgent
    if (role === "yellow") return Commons.Color.warning
    if (role === "muted") return Commons.Color.muted
    var map = {
      orange: "#d08770",
      green: "#a3be8c",
      cyan: "#88c0d0",
      blue: "#81a1c1",
      purple: "#b48ead"
    }
    return map[role] || Commons.Color.accent
  }

  readonly property int itemCount: items ? items.length : 0
  readonly property real orbitRadius: itemCount <= 6 ? Style.space(122) : Style.space(136)
  readonly property real bubbleWidth: Style.space(88)
  readonly property real bubbleHeight: Style.space(62)
  readonly property real outerMargin: orbitRadius + Math.max(bubbleWidth, bubbleHeight) / 2 + Style.space(22)

  readonly property real centerX: {
    var w = overlay.width > 0 ? overlay.width : 1280
    var minX = Math.min(w / 2, outerMargin)
    var maxX = Math.max(w / 2, w - outerMargin)
    return Math.max(minX, Math.min(maxX, ringX))
  }

  readonly property real centerY: {
    var h = overlay.height > 0 ? overlay.height : 800
    var minY = Math.min(h / 2, outerMargin)
    var maxY = Math.max(h / 2, h - outerMargin)
    return Math.max(minY, Math.min(maxY, ringY))
  }

  readonly property var activeItem: {
    if (itemCount <= 0) return null
    var idx = ((activeIndex % itemCount) + itemCount) % itemCount
    return items[idx]
  }

  Item {
    id: keyTrap
    anchors.fill: parent
    focus: overlay.ringOpen

    Keys.onPressed: function(event) {
      if (!overlay.ringOpen) return
      if (event.key === Qt.Key_Escape) {
        overlay.closeRequested()
        event.accepted = true
      } else if (event.key === Qt.Key_Backspace) {
        if (overlay.ringDepth > 0) overlay.backRequested()
        else overlay.closeRequested()
        event.accepted = true
      } else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter || event.key === Qt.Key_Space) {
        if (overlay.itemCount > 0) overlay.activateRequested(overlay.activeIndex)
        else overlay.closeRequested()
        event.accepted = true
      } else if (event.key === Qt.Key_Right || event.key === Qt.Key_Down || event.key === Qt.Key_Tab) {
        if (overlay.itemCount > 0) overlay.activeIndex = (overlay.activeIndex + 1) % overlay.itemCount
        event.accepted = true
      } else if (event.key === Qt.Key_Left || event.key === Qt.Key_Up || event.key === Qt.Key_Backtab) {
        if (overlay.itemCount > 0) overlay.activeIndex = (overlay.activeIndex - 1 + overlay.itemCount) % overlay.itemCount
        event.accepted = true
      } else if (event.key >= Qt.Key_1 && event.key <= Qt.Key_8) {
        var idx = event.key - Qt.Key_1
        if (idx < overlay.itemCount) {
          overlay.activateRequested(idx)
          event.accepted = true
        }
      }
    }

    Rectangle {
      anchors.fill: parent
      color: Qt.rgba(0, 0, 0, 0.28)
      MouseArea {
        anchors.fill: parent
        acceptedButtons: Qt.LeftButton | Qt.RightButton
        onClicked: function(mouse) {
          if (mouse.button === Qt.RightButton && overlay.ringDepth > 0) {
            overlay.backRequested()
          } else {
            overlay.closeRequested()
          }
        }
      }
    }

    Item {
      id: ringGroup
      x: overlay.centerX
      y: overlay.centerY
      width: 1
      height: 1

      scale: overlay.contentRevealed ? 1.0 : 0.86
      Behavior on scale {
        NumberAnimation { duration: Style.duration(160); easing.type: Easing.OutCubic }
      }

      Rectangle {
        x: -overlay.orbitRadius
        y: -overlay.orbitRadius
        width: overlay.orbitRadius * 2
        height: overlay.orbitRadius * 2
        radius: overlay.orbitRadius
        color: "transparent"
        border.width: 2
        border.color: Qt.rgba(Commons.Color.popups.text.r, Commons.Color.popups.text.g, Commons.Color.popups.text.b, 0.14)
      }

      // Central hub showing active slice + back button when inside a sub-ring
      Rectangle {
        id: hub
        readonly property real hubSize: Style.space(118)
        readonly property color hubAccent: overlay.activeItem
          ? overlay.resolveColor(String(overlay.activeItem.color || ""))
          : Commons.Color.accent

        x: -hubSize / 2
        y: -hubSize / 2
        width: hubSize
        height: hubSize
        radius: hubSize / 2
        color: Commons.Color.popups.background
        border.width: 2
        border.color: Qt.rgba(hubAccent.r, hubAccent.g, hubAccent.b, 0.72)

        Column {
          anchors.centerIn: parent
          width: parent.width - Style.space(16)
          spacing: Style.space(2)

          Text {
            visible: !!(overlay.activeItem && String(overlay.activeItem.iconGlyph || "") !== "")
            anchors.horizontalCenter: parent.horizontalCenter
            textFormat: Text.PlainText
            text: overlay.activeItem ? String(overlay.activeItem.iconGlyph || "") : ""
            color: hub.hubAccent
            font.family: overlay.fontFamily
            font.pixelSize: Style.font.title
          }

          Text {
            anchors.horizontalCenter: parent.horizontalCenter
            width: parent.width
            horizontalAlignment: Text.AlignHCenter
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: overlay.activeItem
              ? String(overlay.activeItem.label || "")
              : (overlay.ringTitle !== "" ? overlay.ringTitle : overlay.profileName)
            color: Commons.Color.popups.text
            font.family: overlay.fontFamily
            font.pixelSize: Style.font.caption
            font.bold: true
          }

          Text {
            anchors.horizontalCenter: parent.horizontalCenter
            width: parent.width
            horizontalAlignment: Text.AlignHCenter
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: overlay.ringDepth > 0
              ? ("\uf060 " + overlay.backText)
              : (overlay.ringTitle !== "" ? overlay.ringTitle : overlay.profileName)
            color: overlay.ringDepth > 0
              ? Commons.Color.accent
              : Qt.darker(Commons.Color.popups.text, 1.55)
            font.family: overlay.fontFamily
            font.pixelSize: Math.max(9, Style.font.caption - 2)
            font.bold: overlay.ringDepth > 0
          }
        }

        MouseArea {
          anchors.fill: parent
          cursorShape: Qt.PointingHandCursor
          onClicked: {
            if (overlay.ringDepth > 0) overlay.backRequested()
            else if (overlay.itemCount > 0) overlay.activateRequested(overlay.activeIndex)
            else overlay.closeRequested()
          }
        }
      }

      // Radial slice bubbles
      Repeater {
        model: overlay.items
        delegate: Rectangle {
          id: slice
          required property var modelData
          required property int index

          readonly property real angleRad: (overlay.itemCount > 0
            ? (index / overlay.itemCount) * Math.PI * 2 - Math.PI / 2
            : 0)
          readonly property bool isSelected: index === overlay.activeIndex
          readonly property bool isSubmenu: !!modelData.hasSubmenu
          readonly property color sliceAccent: overlay.resolveColor(String(modelData.color || ""))

          x: Math.cos(angleRad) * overlay.orbitRadius - width / 2
          y: Math.sin(angleRad) * overlay.orbitRadius - height / 2
          width: overlay.bubbleWidth
          height: overlay.bubbleHeight
          radius: Math.min(14, Style.cornerRadius + 6)

          color: isSelected
            ? sliceAccent
            : Commons.Color.popups.background
          border.width: isSelected ? 2 : 1
          border.color: isSelected
            ? Commons.Color.popups.text
            : Qt.rgba(sliceAccent.r, sliceAccent.g, sliceAccent.b, 0.48)

          scale: sliceMouse.pressed ? 0.94 : (isSelected ? 1.07 : 1.0)
          Behavior on scale {
            NumberAnimation { duration: Style.duration(120); easing.type: Easing.OutCubic }
          }

          Rectangle {
            visible: !slice.isSelected && String(slice.modelData.color || "") !== ""
            anchors.top: parent.top
            anchors.topMargin: Style.space(3)
            anchors.horizontalCenter: parent.horizontalCenter
            width: parent.width * 0.44
            height: Style.space(2)
            radius: 1
            color: slice.sliceAccent
          }

          // Corner indicator for nested sub-rings
          Text {
            visible: slice.isSubmenu
            anchors.top: parent.top
            anchors.right: parent.right
            anchors.topMargin: Style.space(3)
            anchors.rightMargin: Style.space(5)
            textFormat: Text.PlainText
            text: "\uf054"
            color: slice.isSelected ? Commons.Color.background : slice.sliceAccent
            font.family: overlay.fontFamily
            font.pixelSize: Math.max(8, Style.font.caption - 3)
          }

          Column {
            anchors.centerIn: parent
            width: parent.width - Style.space(10)
            spacing: Style.space(2)

            Text {
              visible: String(slice.modelData.iconGlyph || "") !== ""
              anchors.horizontalCenter: parent.horizontalCenter
              textFormat: Text.PlainText
              text: String(slice.modelData.iconGlyph || "")
              color: slice.isSelected ? Commons.Color.background : slice.sliceAccent
              font.family: overlay.fontFamily
              font.pixelSize: Style.font.subtitle
            }

            Text {
              anchors.horizontalCenter: parent.horizontalCenter
              width: parent.width
              horizontalAlignment: Text.AlignHCenter
              elide: Text.ElideRight
              textFormat: Text.PlainText
              text: String(slice.modelData.label || ("#" + (slice.index + 1)))
              color: slice.isSelected ? Commons.Color.background : Commons.Color.popups.text
              font.family: overlay.fontFamily
              font.pixelSize: Style.font.caption
              font.bold: slice.isSelected
            }
          }

          MouseArea {
            id: sliceMouse
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onEntered: {
              overlay.activeIndex = slice.index
              overlay.hasMouseHover = true
            }
            onClicked: overlay.activateRequested(slice.index)
          }
        }
      }

      // Subtle hint pill below the ring
      Rectangle {
        y: overlay.orbitRadius + overlay.bubbleHeight / 2 + Style.space(14)
        x: -width / 2
        height: Style.space(22)
        width: hintLabel.implicitWidth + Style.space(16)
        radius: height / 2
        color: Qt.rgba(Commons.Color.popups.background.r, Commons.Color.popups.background.g, Commons.Color.popups.background.b, 0.88)
        border.width: 1
        border.color: Qt.rgba(Commons.Color.popups.text.r, Commons.Color.popups.text.g, Commons.Color.popups.text.b, 0.14)

        Text {
          id: hintLabel
          anchors.centerIn: parent
          textFormat: Text.PlainText
          text: overlay.ringTitle !== "" && overlay.ringDepth > 0
            ? (overlay.ringTitle + "  ·  " + overlay.hintText)
            : overlay.hintText
          color: Qt.darker(Commons.Color.popups.text, 1.35)
          font.family: overlay.fontFamily
          font.pixelSize: Math.max(10, Style.font.caption - 1)
        }
      }
    }
  }
}
