// Chameleon Partitioner's window: Kirigami, in the style of the other Chameleon apps.
// What it shows and does comes from the Python side (the "backend" object, Backend in chameleon_partitioner.py):
// nothing here touches a disk, and every change is only planned until Apply Changes.
import QtQuick
import QtQuick.Controls as Controls
import QtQuick.Layouts
import org.kde.kirigami as Kirigami

Kirigami.ApplicationWindow {
    id: root

    required property var backend
    readonly property var pageData: backend.page
    readonly property string pageKind: pageData.kind || "message"

    title: backend.appName
    width: Kirigami.Units.gridUnit * 64
    height: Kirigami.Units.gridUnit * 42
    minimumWidth: Kirigami.Units.gridUnit * 30
    minimumHeight: Kirigami.Units.gridUnit * 24

    // Rounder cards than Kirigami's default, as in the other Chameleon apps
    readonly property real cardRadius: Kirigami.Units.cornerRadius * 2.5
    readonly property color dangerColor: Kirigami.Theme.negativeTextColor
    property bool quitting: false

    function showMessage(text, kind) {
        banner.text = text;
        banner.type = kind === "error" ? Kirigami.MessageType.Error
                    : kind === "warning" ? Kirigami.MessageType.Warning
                    : Kirigami.MessageType.Information;
        banner.visible = true;
    }

    // Changes that need no dialog (delete, unmount…): planned right away, as they can be undone
    function planNow(kind) {
        const problem = backend.plan(kind, {});
        if (problem !== "")
            showMessage(problem, "error");
    }

    // Rescan, Discard All and Quit forget planned changes: ask first
    function forgetChanges(purpose) {
        if (backend.opsCount === 0) {
            confirmDialog.run(purpose);
            return;
        }
        confirmDialog.purpose = purpose;
        confirmDialog.open();
    }

    pageStack.globalToolBar.style: Kirigami.ApplicationHeaderStyle.ToolBar
    pageStack.defaultColumnWidth: Kirigami.Units.gridUnit * 16
    pageStack.initialPage: [sidebarPage, detailPage]

    onClosing: close => {
        if (!backend.canClose()) {
            close.accepted = false;
            return;
        }
        if (backend.opsCount > 0 && !quitting) {
            close.accepted = false;
            forgetChanges("quit");
        }
    }

    Connections {
        target: root.backend
        function onNotice(title, text, kind) {
            root.showMessage((title ? title + ": " : "") + text, kind);
        }
        function onProgressChanged() {
            if (root.backend.progress.open && !progressDialog.visible)
                progressDialog.open();
            else if (!root.backend.progress.open && progressDialog.visible)
                progressDialog.close();
        }
    }

    // ===================================================================== building blocks

    // A card like FormCard's
    component Card: Rectangle {
        Kirigami.Theme.colorSet: Kirigami.Theme.View
        Kirigami.Theme.inherit: false
        Layout.fillWidth: true
        color: Kirigami.Theme.backgroundColor
        radius: root.cardRadius
        border.color: Kirigami.ColorUtils.linearInterpolation(Kirigami.Theme.backgroundColor, Kirigami.Theme.textColor, 0.15)
    }

    component SectionHeading: Kirigami.Heading {
        level: 4
        Layout.fillWidth: true
        Layout.topMargin: Kirigami.Units.smallSpacing
        wrapMode: Text.Wrap
    }

    // Wrapping text: a modest natural width, so long text wraps instead of widening its dialog
    component Hint: Controls.Label {
        Layout.fillWidth: true
        Layout.preferredWidth: Kirigami.Units.gridUnit * 16
        wrapMode: Text.Wrap
        color: Kirigami.Theme.disabledTextColor
    }

    // A button that says why it's disabled when the pointer rests on it
    component ActionButton: Item {
        id: actionButton
        property alias text: button.text
        property alias iconName: button.icon.name
        property var rule: ({ ok: true, why: "" })
        signal clicked()
        implicitWidth: button.implicitWidth
        implicitHeight: button.implicitHeight
        Controls.Button {
            id: button
            anchors.fill: parent
            enabled: actionButton.rule.ok === true
            onClicked: actionButton.clicked()
        }
        HoverHandler { id: hover }
        Controls.ToolTip.visible: hover.hovered && !button.enabled && (actionButton.rule.why || "") !== ""
        Controls.ToolTip.text: actionButton.rule.why || ""
        Controls.ToolTip.delay: Kirigami.Units.toolTipDelay
    }

    // Name and value pairs in a card
    component Facts: Card {
        id: factsCard
        property var facts: []
        visible: facts.length > 0
        implicitHeight: factsGrid.implicitHeight + Kirigami.Units.largeSpacing * 2
        GridLayout {
            id: factsGrid
            anchors.fill: parent
            anchors.margins: Kirigami.Units.largeSpacing
            columns: 2
            columnSpacing: Kirigami.Units.largeSpacing * 2
            rowSpacing: Kirigami.Units.smallSpacing
            Repeater {
                model: factsCard.facts.length * 2
                delegate: Kirigami.SelectableLabel {
                    required property int index
                    readonly property var fact: factsCard.facts[Math.floor(index / 2)]
                    Layout.fillWidth: index % 2 === 1
                    Layout.alignment: Qt.AlignTop
                    text: index % 2 === 0 ? fact[0] + ":" : fact[1]
                    font.weight: index % 2 === 0 ? Font.DemiBold : Font.Normal
                    wrapMode: Text.Wrap
                }
            }
        }
    }

    // A disk drawn as a bar of coloured partitions; free space is striped
    component PartitionBar: Item {
        id: bar
        property var segments: []
        property string selectedKey: ""
        signal picked(string key)
        readonly property real gap: 3
        readonly property real minimum: Kirigami.Units.gridUnit * 2
        // Segment widths: proportional, but every one at least `minimum` wide
        readonly property var widths: {
            const n = segments.length;
            if (n === 0 || width <= 0)
                return [];
            const avail = Math.max(width - gap * (n - 1), n);
            const total = segments.reduce((a, s) => a + Math.max(s.size, 1), 0);
            const w = segments.map(s => Math.max(s.size, 1) / total * avail);
            const small = [];
            for (let i = 0; i < n; i++)
                if (w[i] < minimum)
                    small.push(i);
            if (small.length > 0 && small.length < n) {
                let need = 0, bigTotal = 0;
                for (const i of small)
                    need += minimum - w[i];
                for (let i = 0; i < n; i++)
                    if (!small.includes(i))
                        bigTotal += w[i];
                for (let i = 0; i < n; i++)
                    w[i] = small.includes(i) ? minimum : w[i] - need * w[i] / bigTotal;
            }
            return w;
        }
        Layout.fillWidth: true
        implicitHeight: Kirigami.Units.gridUnit * 3.5

        Row {
            spacing: bar.gap
            Repeater {
                model: bar.segments
                delegate: Rectangle {
                    id: segment
                    required property var modelData
                    required property int index
                    readonly property bool free: modelData.colour === ""
                    readonly property color base: free ? Kirigami.Theme.alternateBackgroundColor : modelData.colour
                    readonly property color ink: free ? Kirigami.Theme.textColor
                        : (Kirigami.ColorUtils.brightnessForColor(base) === Kirigami.ColorUtils.Dark ? "#ffffff" : "#1b1e20")
                    width: bar.widths[index] || 0
                    height: bar.height
                    radius: Kirigami.Units.cornerRadius * 1.5
                    clip: true
                    gradient: Gradient {
                        GradientStop { position: 0; color: segment.free ? segment.base : Qt.lighter(segment.base, 1.12) }
                        GradientStop { position: 1; color: segment.free ? segment.base : Qt.darker(segment.base, 1.08) }
                    }
                    border.color: free ? Kirigami.ColorUtils.linearInterpolation(Kirigami.Theme.backgroundColor, Kirigami.Theme.textColor, 0.25) : "transparent"

                    Canvas {        // stripes on free space
                        anchors.fill: parent
                        visible: segment.free
                        onWidthChanged: requestPaint()
                        onPaint: {
                            const ctx = getContext("2d");
                            ctx.clearRect(0, 0, width, height);
                            ctx.strokeStyle = Qt.rgba(Kirigami.Theme.textColor.r, Kirigami.Theme.textColor.g, Kirigami.Theme.textColor.b, 0.16);
                            ctx.lineWidth = 1.5;
                            ctx.beginPath();
                            for (let x = -height; x < width; x += 8) {
                                ctx.moveTo(x, height);
                                ctx.lineTo(x + height, 0);
                            }
                            ctx.stroke();
                        }
                    }
                    Rectangle {     // planned, not on the disk yet
                        anchors.fill: parent
                        anchors.margins: 3
                        visible: segment.modelData.new === true
                        color: "transparent"
                        radius: segment.radius - 2
                        border.width: 2
                        border.color: Qt.rgba(1, 1, 1, 0.85)
                    }
                    Rectangle {     // selected
                        anchors.fill: parent
                        visible: segment.modelData.key !== "" && segment.modelData.key === bar.selectedKey
                        color: "transparent"
                        radius: segment.radius
                        border.width: 3
                        border.color: Kirigami.Theme.highlightColor
                    }
                    ColumnLayout {
                        anchors.fill: parent
                        anchors.margins: Kirigami.Units.smallSpacing * 1.5
                        visible: segment.width > Kirigami.Units.gridUnit * 2.5
                        spacing: 0
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: Kirigami.Units.smallSpacing
                            Kirigami.Icon {     // encrypted
                                visible: segment.modelData.locked === true
                                source: "object-locked"
                                isMask: true
                                color: segment.ink
                                Layout.preferredWidth: Kirigami.Units.iconSizes.small
                                Layout.preferredHeight: Kirigami.Units.iconSizes.small
                            }
                            Controls.Label {
                                Layout.fillWidth: true
                                text: segment.modelData.title
                                font.weight: Font.Bold
                                color: segment.ink
                                elide: Text.ElideRight
                            }
                        }
                        Item { Layout.fillHeight: true }
                        Controls.Label {
                            Layout.fillWidth: true
                            text: segment.modelData.subtitle
                            color: segment.ink
                            elide: Text.ElideRight
                        }
                    }
                    MouseArea {
                        id: segmentMouse
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: segment.modelData.key !== "" ? Qt.PointingHandCursor : Qt.ArrowCursor
                        onClicked: if (segment.modelData.key !== "") bar.picked(segment.modelData.key)
                    }
                    Controls.ToolTip.visible: segmentMouse.containsMouse
                    Controls.ToolTip.text: segment.modelData.title + "\n" + segment.modelData.subtitle
                    Controls.ToolTip.delay: Kirigami.Units.toolTipDelay
                }
            }
        }
    }

    // A table in a card: rows may be nested (depth), have a colour dot, and link to another page
    component DataTable: Card {
        id: table
        property var columns: []
        property var rows: []
        property string selectedKey: ""
        property bool selectable: true
        signal picked(string key)
        signal activated(var link)

        readonly property real pad: Kirigami.Units.largeSpacing * 2
        readonly property real dot: rows.some(r => r.colour !== "" || r.dashed) ? Kirigami.Units.gridUnit : 0
        readonly property real indent: Kirigami.Units.gridUnit
        readonly property real rowHeight: Math.round(Kirigami.Units.gridUnit * 1.6)
        readonly property var natural: {
            const w = columns.map(c => boldMetrics.advanceWidth(c) + pad);
            for (const r of rows) {
                for (let i = 0; i < r.cells.length; i++) {
                    let x = (r.bold ? boldMetrics : metrics).advanceWidth(r.cells[i]) + pad;
                    if (i === 0)
                        x += dot + r.depth * indent;
                    w[i] = Math.max(w[i] || 0, x);
                }
            }
            return w;
        }
        // Natural widths; the last column takes what's left, or all shrink when the window is narrow
        readonly property var widths: {
            const avail = width - 2;
            const total = natural.reduce((a, x) => a + x, 0);
            if (natural.length === 0)
                return [];
            if (total <= avail) {
                const w = natural.slice();
                w[w.length - 1] += avail - total;
                return w;
            }
            return natural.map(x => x * avail / total);
        }
        implicitHeight: tableColumn.implicitHeight + 2 + Kirigami.Units.smallSpacing

        FontMetrics { id: metrics }
        FontMetrics { id: boldMetrics; font.weight: Font.Bold }

        ColumnLayout {
            id: tableColumn
            anchors { left: parent.left; right: parent.right; top: parent.top; margins: 1 }
            spacing: 0
            Row {
                Layout.preferredHeight: table.rowHeight
                Repeater {
                    model: table.columns
                    delegate: Controls.Label {
                        required property string modelData
                        required property int index
                        width: table.widths[index] || 0
                        height: table.rowHeight
                        leftPadding: table.pad / 2
                        verticalAlignment: Text.AlignVCenter
                        text: modelData
                        font.weight: Font.DemiBold
                        elide: Text.ElideRight
                    }
                }
            }
            Kirigami.Separator { Layout.fillWidth: true }
            Repeater {
                model: table.rows
                delegate: Rectangle {
                    id: tableRow
                    required property var modelData
                    required property int index
                    readonly property bool picked: table.selectable && modelData.key === table.selectedKey && table.selectedKey !== ""
                    Layout.fillWidth: true
                    Layout.preferredHeight: table.rowHeight
                    color: picked ? Qt.rgba(Kirigami.Theme.highlightColor.r, Kirigami.Theme.highlightColor.g,
                                            Kirigami.Theme.highlightColor.b, modelData.own ? 0.35 : 0.18)
                         : index % 2 === 1 ? Kirigami.Theme.alternateBackgroundColor : "transparent"
                    Row {
                        anchors.fill: parent
                        Repeater {
                            model: tableRow.modelData.cells
                            delegate: Item {
                                id: cell
                                required property string modelData
                                required property int index
                                width: table.widths[index] || 0
                                height: table.rowHeight
                                Row {
                                    anchors.fill: parent
                                    anchors.leftMargin: table.pad / 2 + (cell.index === 0 ? tableRow.modelData.depth * table.indent : 0)
                                    spacing: 0
                                    Item {
                                        visible: cell.index === 0
                                        width: table.dot
                                        height: parent.height
                                        Rectangle {
                                            anchors.verticalCenter: parent.verticalCenter
                                            width: Math.round(Kirigami.Units.gridUnit * 0.55)
                                            height: width
                                            radius: 3
                                            visible: tableRow.modelData.colour !== "" || tableRow.modelData.dashed
                                            color: tableRow.modelData.colour !== "" ? tableRow.modelData.colour : "transparent"
                                            border.color: tableRow.modelData.colour !== "" ? "transparent" : Kirigami.Theme.disabledTextColor
                                        }
                                    }
                                    Controls.Label {
                                        width: parent.width - (cell.index === 0 ? table.dot : 0) - table.pad / 2
                                        height: parent.height
                                        verticalAlignment: Text.AlignVCenter
                                        text: cell.modelData
                                        elide: Text.ElideRight
                                        font.weight: tableRow.modelData.bold ? Font.Bold : Font.Normal
                                        color: (tableRow.modelData.colours[cell.index] || "") !== "" ? tableRow.modelData.colours[cell.index]
                                             : tableRow.modelData.dim ? Kirigami.Theme.disabledTextColor : Kirigami.Theme.textColor
                                    }
                                }
                            }
                        }
                    }
                    MouseArea {
                        anchors.fill: parent
                        cursorShape: tableRow.modelData.link.length > 0 ? Qt.PointingHandCursor : Qt.ArrowCursor
                        onClicked: if (table.selectable) table.picked(tableRow.modelData.key)
                        onDoubleClicked: if (tableRow.modelData.link.length > 0) table.activated(tableRow.modelData.link)
                    }
                }
            }
            Controls.Label {
                Layout.fillWidth: true
                Layout.preferredHeight: table.rowHeight
                visible: table.rows.length === 0
                leftPadding: table.pad / 2
                verticalAlignment: Text.AlignVCenter
                text: qsTr("None")
                color: Kirigami.Theme.disabledTextColor
            }
        }
    }

    // ===================================================================== the list of drives
    Kirigami.ScrollablePage {
        id: sidebarPage
        objectName: "sidebarPage"
        title: qsTr("Disks")
        padding: 0

        ListView {
            id: sidebar
            objectName: "sidebar"
            model: root.backend.sidebar
            spacing: 2
            topMargin: Kirigami.Units.smallSpacing
            bottomMargin: Kirigami.Units.smallSpacing
            delegate: Item {
                id: entry
                required property var modelData
                readonly property bool current: !modelData.header && modelData.kind === root.backend.currentKind
                                                && modelData.name === root.backend.currentName
                width: ListView.view.width
                height: modelData.header ? sectionHeader.implicitHeight : drive.implicitHeight

                Kirigami.ListSectionHeader {
                    id: sectionHeader
                    visible: entry.modelData.header
                    width: parent.width
                    text: entry.modelData.title
                }
                Rectangle {     // blue inside the computer, purple when plugged in
                    anchors.fill: parent
                    anchors.leftMargin: Kirigami.Units.smallSpacing
                    anchors.rightMargin: Kirigami.Units.smallSpacing
                    visible: !entry.modelData.header && entry.modelData.place !== ""
                    radius: Kirigami.Units.cornerRadius * 1.5
                    color: entry.modelData.place === "external" ? Qt.rgba(155 / 255, 89 / 255, 182 / 255, 0.22)
                                                                : Qt.rgba(41 / 255, 128 / 255, 185 / 255, 0.16)
                }
                Controls.ItemDelegate {
                    id: drive
                    visible: !entry.modelData.header
                    anchors.fill: parent
                    anchors.leftMargin: Kirigami.Units.smallSpacing
                    anchors.rightMargin: Kirigami.Units.smallSpacing
                    highlighted: entry.current
                    onClicked: {
                        root.backend.select(entry.modelData.kind, entry.modelData.name);
                        if (!root.pageStack.wideMode)
                            root.pageStack.currentIndex = 1;
                    }
                    Controls.ToolTip.visible: hovered && (entry.modelData.tip || "") !== ""
                    Controls.ToolTip.text: entry.modelData.tip || ""
                    Controls.ToolTip.delay: Kirigami.Units.toolTipDelay
                    contentItem: RowLayout {
                        spacing: Kirigami.Units.largeSpacing
                        Kirigami.Icon {
                            Layout.preferredWidth: Kirigami.Units.iconSizes.medium
                            Layout.preferredHeight: Kirigami.Units.iconSizes.medium
                            source: entry.modelData.icon || "drive-harddisk"
                            fallback: "drive-harddisk"
                        }
                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: 0
                            Controls.Label {
                                Layout.fillWidth: true
                                text: entry.modelData.title
                                elide: Text.ElideRight
                                color: drive.highlighted ? Kirigami.Theme.highlightedTextColor : Kirigami.Theme.textColor
                            }
                            Controls.Label {
                                Layout.fillWidth: true
                                text: entry.modelData.subtitle || ""
                                elide: Text.ElideRight
                                font: Kirigami.Theme.smallFont
                                color: drive.highlighted ? Kirigami.Theme.highlightedTextColor : Kirigami.Theme.textColor
                                opacity: 0.7
                            }
                        }
                        Rectangle {     // health problems
                            visible: entry.modelData.problem === true
                            Layout.preferredWidth: Math.round(Kirigami.Units.gridUnit * 0.6)
                            Layout.preferredHeight: Layout.preferredWidth
                            radius: width / 2
                            color: root.dangerColor
                            border.color: "white"
                            border.width: 1.5
                        }
                    }
                }
            }
        }

        footer: Controls.Label {
            padding: Kirigami.Units.largeSpacing
            visible: text !== ""
            text: root.backend.statusText
            wrapMode: Text.Wrap
            font: Kirigami.Theme.smallFont
            color: Kirigami.Theme.disabledTextColor
        }
    }

    // ===================================================================== the selected drive, group or Btrfs
    Kirigami.Page {
        id: detailPage
        objectName: "detailPage"
        title: root.pageKind === "message" ? root.backend.appName : root.pageData.title
        padding: 0

        actions: [
            Kirigami.Action {
                text: qsTr("Rescan")
                icon.name: "view-refresh"
                shortcut: "F5"
                enabled: root.backend.canRescan
                onTriggered: root.forgetChanges("rescan")
            },
            Kirigami.Action {
                text: qsTr("New")
                icon.name: "list-add"
                enabled: root.backend.ready
                Kirigami.Action {
                    text: qsTr("RAID Array…")
                    icon.name: "drive-multidisk"
                    onTriggered: planDialog.start("newRaid")
                }
                Kirigami.Action {
                    text: qsTr("LVM Volume Group…")
                    icon.name: "drive-multipartition"
                    onTriggered: planDialog.start("newVg")
                }
            },
            Kirigami.Action {
                text: qsTr("Undo")
                icon.name: "edit-undo"
                shortcut: StandardKey.Undo
                tooltip: qsTr("Undo the last planned change")
                enabled: root.backend.opsCount > 0
                onTriggered: root.backend.undo()
            },
            Kirigami.Action {
                text: qsTr("Discard All")
                icon.name: "edit-clear-history"
                tooltip: qsTr("Forget all planned changes")
                enabled: root.backend.opsCount > 0
                onTriggered: root.forgetChanges("discard")
            },
            Kirigami.Action {
                text: root.backend.opsCount > 0 ? qsTr("Apply Changes (%1)").arg(root.backend.opsCount) : qsTr("Apply Changes")
                icon.name: "dialog-ok-apply"
                enabled: root.backend.opsCount > 0
                onTriggered: applyDialog.open()
            },
            Kirigami.Action {
                text: qsTr("About Chameleon Partitioner")
                icon.name: "help-about"
                displayHint: Kirigami.DisplayHint.AlwaysHide
                onTriggered: aboutDialog.open()
            }
        ]

        header: ColumnLayout {
            spacing: 0
            Kirigami.InlineMessage {
                id: banner
                Layout.fillWidth: true
                Layout.margins: Kirigami.Units.smallSpacing
                visible: false
                showCloseButton: true
                position: Kirigami.InlineMessage.Position.Header
            }
            Kirigami.InlineMessage {
                Layout.fillWidth: true
                Layout.margins: Kirigami.Units.smallSpacing
                visible: root.backend.warnings.length > 0
                type: Kirigami.MessageType.Warning
                position: Kirigami.InlineMessage.Position.Header
                text: "<b>" + qsTr("Some devices couldn't be read completely:") + "</b><ul style='margin:0'>"
                      + root.backend.warnings.map(w => "<li>" + w.replace(/&/g, "&amp;").replace(/</g, "&lt;") + "</li>").join("")
                      + "</ul>"
            }
        }

        Kirigami.PlaceholderMessage {
            anchors.centerIn: parent
            width: parent.width - Kirigami.Units.gridUnit * 4
            visible: root.pageKind === "message"
            icon.name: root.pageData.icon || "drive-harddisk"
            text: root.pageData.title || ""
            explanation: root.pageData.text || ""
            helpfulAction: Kirigami.Action {
                text: qsTr("Try Again")
                icon.name: "view-refresh"
                enabled: root.pageData.retry === true
                onTriggered: root.backend.start()
            }
            Controls.BusyIndicator {
                Layout.alignment: Qt.AlignHCenter
                visible: root.pageKind === "message" && root.pageData.retry !== true
                running: visible
            }
        }

        Controls.ScrollView {
            id: scroll
            anchors.fill: parent
            visible: root.pageKind !== "message"
            contentWidth: availableWidth
            Controls.ScrollBar.horizontal.policy: Controls.ScrollBar.AlwaysOff

            ColumnLayout {
                id: content
                x: Kirigami.Units.gridUnit
                width: scroll.availableWidth - Kirigami.Units.gridUnit * 2
                spacing: Kirigami.Units.largeSpacing

                Item { Layout.preferredHeight: Kirigami.Units.smallSpacing }

                // ----- what it is, where it is, and changes to the whole device
                RowLayout {
                    Layout.fillWidth: true
                    spacing: Kirigami.Units.largeSpacing
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: Kirigami.Units.smallSpacing
                        Kirigami.SelectableLabel {
                            Layout.fillWidth: true
                            text: root.pageData.subtitle || ""
                            wrapMode: Text.Wrap
                            color: Kirigami.Theme.disabledTextColor
                        }
                        Rectangle {
                            visible: (root.pageData.place || "") !== ""
                            implicitWidth: placeLabel.implicitWidth + Kirigami.Units.largeSpacing * 2
                            implicitHeight: placeLabel.implicitHeight + Kirigami.Units.smallSpacing * 2
                            radius: height / 2
                            color: root.pageData.external ? Qt.rgba(155 / 255, 89 / 255, 182 / 255, 0.4)
                                                          : Qt.rgba(41 / 255, 128 / 255, 185 / 255, 0.32)
                            Controls.Label {
                                id: placeLabel
                                anchors.centerIn: parent
                                text: root.pageData.place || ""
                            }
                        }
                    }
                    ActionButton {
                        Layout.alignment: Qt.AlignTop
                        visible: root.pageData.table !== null && root.pageData.table !== undefined
                        text: qsTr("New Partition Table…")
                        iconName: "document-new"
                        rule: root.pageData.table || ({ ok: false, why: "" })
                        onClicked: planDialog.start("table")
                    }
                    ActionButton {
                        Layout.alignment: Qt.AlignTop
                        visible: root.pageData.deleteRaid !== null && root.pageData.deleteRaid !== undefined
                        text: qsTr("Delete RAID")
                        iconName: "edit-delete"
                        rule: root.pageData.deleteRaid || ({ ok: false, why: "" })
                        onClicked: root.planNow("deleteRaid")
                    }
                    ActionButton {
                        Layout.alignment: Qt.AlignTop
                        visible: root.pageKind === "vg"
                        text: qsTr("Delete Volume Group")
                        iconName: "edit-delete"
                        rule: root.pageData.deleteGroup || ({ ok: false, why: "" })
                        onClicked: root.planNow("deleteGroup")
                    }
                }

                // ----- the bar, and what can be done with the selected part
                Card {
                    visible: root.pageKind === "disk" || root.pageKind === "vg"
                    implicitHeight: barColumn.implicitHeight + Kirigami.Units.largeSpacing * 2
                    ColumnLayout {
                        id: barColumn
                        anchors.fill: parent
                        anchors.margins: Kirigami.Units.largeSpacing
                        spacing: Kirigami.Units.largeSpacing
                        PartitionBar {
                            objectName: "partitionBar"
                            segments: root.pageData.segments || []
                            selectedKey: root.backend.selectedKey
                            onPicked: key => root.backend.selectRow(key)
                        }
                        Flow {
                            Layout.fillWidth: true
                            spacing: Kirigami.Units.smallSpacing
                            readonly property var can: root.backend.selection
                            ActionButton {
                                visible: root.pageData.partitionButtons === true
                                text: qsTr("New Partition…")
                                iconName: "list-add"
                                rule: parent.can.newPartition || ({ ok: false })
                                onClicked: planDialog.start("newPartition")
                            }
                            ActionButton {
                                visible: root.pageData.volumeButtons === true
                                text: qsTr("New Volume…")
                                iconName: "list-add"
                                rule: root.pageData.newVolume || ({ ok: false })
                                onClicked: planDialog.start("newVolume")
                            }
                            ActionButton {
                                text: qsTr("Format…")
                                iconName: "edit-clear-all"
                                rule: parent.can.format || ({ ok: false })
                                onClicked: planDialog.start("format")
                            }
                            ActionButton {
                                text: qsTr("Mount Point…")
                                iconName: "folder-open"
                                rule: parent.can.mount || ({ ok: false })
                                onClicked: planDialog.start("mount")
                            }
                            ActionButton {
                                text: parent.can.unmountText || qsTr("Unmount")
                                iconName: "media-eject"
                                rule: parent.can.unmount || ({ ok: false })
                                onClicked: root.planNow("unmount")
                            }
                            ActionButton {
                                visible: root.pageData.partitionButtons === true
                                text: qsTr("Delete")
                                iconName: "edit-delete"
                                rule: parent.can.delete || ({ ok: false })
                                onClicked: root.planNow("delete")
                            }
                            ActionButton {
                                visible: root.pageData.volumeButtons === true
                                text: qsTr("Delete Volume")
                                iconName: "edit-delete"
                                rule: parent.can.deleteVolume || ({ ok: false })
                                onClicked: root.planNow("deleteVolume")
                            }
                        }
                    }
                }

                DataTable {
                    objectName: "table"
                    visible: root.pageKind === "disk" || root.pageKind === "vg"
                    columns: root.pageData.columns || []
                    rows: root.pageData.rows || []
                    selectedKey: root.backend.selectedKey
                    onPicked: key => root.backend.selectRow(key)
                    onActivated: link => root.backend.select(link[0], link[1])
                }
                Hint {
                    visible: root.pageData.hasLinks === true
                    text: qsTr("Double-click a row marked with LVM, RAID or Btrfs to open it.")
                }

                Facts {
                    visible: root.pageKind === "vg" || root.pageKind === "btrfs"
                    facts: root.pageData.facts || []
                }

                // ----- RAID
                ColumnLayout {
                    readonly property var raid: root.pageData.raid || null
                    visible: raid !== null
                    Layout.fillWidth: true
                    spacing: Kirigami.Units.largeSpacing
                    SectionHeading { text: qsTr("RAID") }
                    Card {
                        implicitHeight: raidColumn.implicitHeight + Kirigami.Units.largeSpacing * 2
                        ColumnLayout {
                            id: raidColumn
                            anchors.fill: parent
                            anchors.margins: Kirigami.Units.largeSpacing
                            spacing: Kirigami.Units.smallSpacing
                            Controls.Label {
                                Layout.fillWidth: true
                                Layout.preferredWidth: Kirigami.Units.gridUnit * 16
                                text: root.pageData.raid ? root.pageData.raid.state : ""
                                color: root.pageData.raid && root.pageData.raid.stateColour !== ""
                                       ? root.pageData.raid.stateColour : Kirigami.Theme.textColor
                                font.weight: Font.DemiBold
                                wrapMode: Text.Wrap
                            }
                            GridLayout {
                                columns: 2
                                columnSpacing: Kirigami.Units.largeSpacing * 2
                                Controls.Label { text: qsTr("Level:"); font.weight: Font.DemiBold }
                                Controls.Label { text: root.pageData.raid ? root.pageData.raid.level : "" }
                                Controls.Label {
                                    visible: !!root.pageData.raid && root.pageData.raid.uuid !== ""
                                    text: qsTr("UUID:")
                                    font.weight: Font.DemiBold
                                }
                                Kirigami.SelectableLabel {
                                    visible: !!root.pageData.raid && root.pageData.raid.uuid !== ""
                                    text: root.pageData.raid ? root.pageData.raid.uuid : ""
                                }
                            }
                        }
                    }
                    SectionHeading { text: qsTr("Drives in this array") }
                    Flow {
                        Layout.fillWidth: true
                        spacing: Kirigami.Units.smallSpacing
                        ActionButton {
                            text: qsTr("Add Drive…")
                            iconName: "list-add"
                            rule: root.pageData.raid ? root.pageData.raid.addDrive : ({ ok: false })
                            onClicked: planDialog.start("addDrive")
                        }
                        ActionButton {
                            text: qsTr("Replace Drive…")
                            iconName: "view-refresh"
                            rule: root.backend.member.replace || ({ ok: false })
                            onClicked: planDialog.start("replaceDrive")
                        }
                        ActionButton {
                            text: qsTr("Remove Drive")
                            iconName: "list-remove"
                            rule: root.backend.member.remove || ({ ok: false })
                            onClicked: root.planNow("removeDrive")
                        }
                    }
                    DataTable {
                        objectName: "members"
                        columns: root.pageData.raid ? root.pageData.raid.columns : []
                        rows: root.pageData.raid ? root.pageData.raid.rows : []
                        selectedKey: root.backend.selectedMember
                        onPicked: key => root.backend.selectMember(key)
                    }
                }

                // ----- drive health
                ColumnLayout {
                    readonly property var health: root.pageData.health || null
                    visible: health !== null
                    Layout.fillWidth: true
                    spacing: Kirigami.Units.largeSpacing
                    SectionHeading { text: qsTr("Drive Health") }
                    Card {
                        id: healthCard
                        readonly property var health: parent.health || ({ status: "", text: "", problems: [], facts: [] })
                        implicitHeight: healthColumn.implicitHeight + Kirigami.Units.largeSpacing * 2
                        ColumnLayout {
                            id: healthColumn
                            anchors.fill: parent
                            anchors.margins: Kirigami.Units.largeSpacing
                            spacing: Kirigami.Units.largeSpacing
                            RowLayout {
                                spacing: Kirigami.Units.largeSpacing
                                Controls.BusyIndicator {
                                    visible: healthCard.health.status === "checking"
                                    running: visible
                                    Layout.preferredWidth: Kirigami.Units.iconSizes.medium
                                    Layout.preferredHeight: Kirigami.Units.iconSizes.medium
                                }
                                Kirigami.Icon {
                                    visible: healthCard.health.status === "good" || healthCard.health.status === "problem"
                                    source: healthCard.health.status === "good" ? "data-success" : "data-warning"
                                    Layout.preferredWidth: Kirigami.Units.iconSizes.medium
                                    Layout.preferredHeight: Kirigami.Units.iconSizes.medium
                                }
                                Controls.Label {
                                    Layout.fillWidth: true
                                    Layout.preferredWidth: Kirigami.Units.gridUnit * 16
                                    text: healthCard.health.text
                                    wrapMode: Text.Wrap
                                    font.weight: healthCard.health.status === "good" || healthCard.health.status === "problem"
                                                 ? Font.Bold : Font.Normal
                                    color: healthCard.health.status === "good" ? Kirigami.Theme.positiveTextColor
                                         : healthCard.health.status === "problem" ? root.dangerColor : Kirigami.Theme.textColor
                                }
                            }
                            Repeater {
                                model: healthCard.health.problems
                                delegate: Controls.Label {
                                    required property string modelData
                                    Layout.fillWidth: true
                                    Layout.leftMargin: Kirigami.Units.gridUnit * 2
                                    text: "• " + modelData
                                    wrapMode: Text.Wrap
                                }
                            }
                            GridLayout {
                                visible: healthCard.health.facts.length > 0
                                columns: 2
                                columnSpacing: Kirigami.Units.largeSpacing * 2
                                rowSpacing: Kirigami.Units.smallSpacing
                                Repeater {
                                    model: healthCard.health.facts.length * 2
                                    delegate: Kirigami.SelectableLabel {        // serial numbers get copied
                                        required property int index
                                        readonly property var fact: healthCard.health.facts[Math.floor(index / 2)]
                                        Layout.fillWidth: index % 2 === 1
                                        text: index % 2 === 0 ? fact[0] + ":" : fact[1]
                                        font.weight: index % 2 === 0 ? Font.DemiBold : Font.Normal
                                    }
                                }
                            }
                        }
                    }
                }

                // ----- Btrfs
                SectionHeading {
                    visible: root.pageKind === "btrfs"
                    text: qsTr("Subvolumes (%1)").arg((root.pageData.subvolumes || []).length)
                }
                DataTable {
                    visible: root.pageKind === "btrfs"
                    selectable: false
                    columns: root.pageData.subvolumeColumns || []
                    rows: root.pageData.subvolumes || []
                }
                SectionHeading {
                    visible: root.pageKind === "btrfs" && (root.pageData.snapshots || []).length > 0
                    text: qsTr("Snapshots (%1)").arg((root.pageData.snapshots || []).length)
                }
                Hint {
                    visible: root.pageKind === "btrfs" && (root.pageData.snapshots || []).length > 0
                    text: qsTr("Snapper snapshots. Chameleon Updater's Disk Space & Snapshots window can remove old ones.")
                }
                DataTable {
                    visible: root.pageKind === "btrfs" && (root.pageData.snapshots || []).length > 0
                    selectable: false
                    columns: root.pageData.snapshotColumns || []
                    rows: root.pageData.snapshots || []
                }

                Item { Layout.preferredHeight: Kirigami.Units.largeSpacing }
            }
        }

        // ----- what's planned so far
        footer: Rectangle {
            visible: root.backend.opsCount > 0
            implicitHeight: planColumn.implicitHeight + Kirigami.Units.largeSpacing * 2
            color: Qt.rgba(Kirigami.Theme.highlightColor.r, Kirigami.Theme.highlightColor.g, Kirigami.Theme.highlightColor.b, 0.12)
            Kirigami.Separator { anchors { left: parent.left; right: parent.right; top: parent.top } }
            ColumnLayout {
                id: planColumn
                anchors.fill: parent
                anchors.margins: Kirigami.Units.largeSpacing
                anchors.leftMargin: Kirigami.Units.gridUnit
                anchors.rightMargin: Kirigami.Units.gridUnit
                spacing: Kirigami.Units.smallSpacing
                RowLayout {
                    Layout.fillWidth: true
                    Kirigami.Icon {
                        source: "document-edit"
                        Layout.preferredWidth: Kirigami.Units.iconSizes.small
                        Layout.preferredHeight: Kirigami.Units.iconSizes.small
                    }
                    Controls.Label {
                        Layout.fillWidth: true
                        Layout.preferredWidth: Kirigami.Units.gridUnit * 16
                        text: qsTr("<b>Planned changes</b>: nothing is written until you click <b>Apply Changes</b>.")
                        wrapMode: Text.Wrap
                    }
                }
                Controls.ScrollView {
                    Layout.fillWidth: true
                    Layout.preferredHeight: Math.min(planList.implicitHeight, Kirigami.Units.gridUnit * 6)
                    ColumnLayout {
                        id: planList
                        width: parent.width
                        spacing: 0
                        Repeater {
                            model: root.backend.plannedChanges
                            delegate: Controls.Label {
                                required property string modelData
                                required property int index
                                Layout.fillWidth: true
                                text: (index + 1) + ". " + modelData
                                wrapMode: Text.Wrap
                            }
                        }
                    }
                }
            }
        }
    }

    // ===================================================================== dialogs

    Kirigami.PromptDialog {
        id: confirmDialog
        objectName: "confirmDialog"
        property string purpose: ""

        function run(what) {
            if (what === "rescan")
                root.backend.rescan();
            else if (what === "discard")
                root.backend.discard();
            else if (what === "quit") {
                root.quitting = true;
                root.close();
            }
        }

        title: purpose === "quit" ? qsTr("Quit") : purpose === "rescan" ? qsTr("Rescan") : qsTr("Discard All")
        subtitle: (root.backend.opsCount === 1 ? qsTr("Forget the planned change?") : qsTr("Forget the %1 planned changes?").arg(root.backend.opsCount))
                  + " " + qsTr("Nothing has been written to your disks yet.")
        standardButtons: Kirigami.Dialog.Cancel
        customFooterActions: [
            Kirigami.Action {
                text: confirmDialog.purpose === "quit" ? qsTr("Forget and Quit") : qsTr("Forget Changes")
                icon.name: "edit-clear-history"
                onTriggered: {
                    const what = confirmDialog.purpose;
                    confirmDialog.close();
                    confirmDialog.run(what);
                }
            }
        ]
    }

    // Every "Plan It" dialog: which fields show depends on the kind of change (mode)
    Kirigami.Dialog {
        id: planDialog
        objectName: "planDialog"
        padding: Kirigami.Units.largeSpacing

        property string mode: ""
        property var info: ({})
        property var picks: ({})
        property string choice: ""
        property string error: ""
        readonly property bool withContent: ["newPartition", "newVolume", "format", "newRaid"].includes(mode)
        readonly property bool withSize: mode === "newPartition" || mode === "newVolume"
        readonly property bool withName: mode === "newVolume" || mode === "newVg"
        readonly property bool withChecklist: mode === "newRaid" || mode === "newVg"
        readonly property bool withChoice: mode === "addDrive" || mode === "replaceDrive"
        readonly property var fsRows: info.filesystems ? info.filesystems.rows : []
        readonly property string fs: fsRows.length > 0 && fsBox.currentIndex >= 0 ? fsRows[fsBox.currentIndex].key : ""
        readonly property var levels: info.levels || []
        readonly property var level: levels.length > 0 && levelBox.currentIndex >= 0 ? levels[levelBox.currentIndex] : ({})
        readonly property var picked: Object.keys(picks).filter(k => picks[k] === true)
        readonly property var summary: mode === "newRaid" ? root.backend.raidSummary(level.key || "", picked) : ({ text: "", erases: false })

        function start(kind) {
            const i = root.backend.dialogInfo(kind);
            if (i.error) {
                root.showMessage(i.error, "information");
                return;
            }
            mode = kind;
            info = i;
            picks = {};
            choice = "";
            error = "";
            nameField.text = "";
            allBox.checked = true;
            unitBox.currentIndex = Math.max(0, ["MiB", "GiB", "TiB"].indexOf(i.unit || "GiB"));
            amountField.text = i.maxSize ? (i.maxSize / [2 ** 20, 2 ** 30, 2 ** 40][unitBox.currentIndex]).toFixed(2) : "";
            fsBox.currentIndex = i.filesystems ? i.filesystems.current : 0;
            labelField.text = "";
            encryptBox.checked = false;
            password1.text = "";
            password2.text = "";
            levelBox.currentIndex = 0;
            gptButton.checked = true;
            open();
            Qt.callLater(() => mountBox.editText = kind === "mount" ? (i.current || "") : "");
        }

        function submit() {
            const args = {
                name: nameField.text, all: allBox.checked, amount: amountField.text, unit: unitBox.currentText,
                fs: fs, label: labelField.text, mount: mountBox.editText, encrypt: encryptBox.checked,
                password: password1.text, password2: password2.text, level: level.key || "",
                devices: picked, device: choice, msdos: msdosButton.checked
            };
            const problem = root.backend.plan(mode, args);
            if (problem !== "")
                error = problem;
            else
                close();
        }

        title: info.title || ""
        preferredWidth: Kirigami.Units.gridUnit * (withChecklist || withChoice ? 38 : 30)
        standardButtons: Kirigami.Dialog.Cancel
        customFooterActions: [
            Kirigami.Action {
                text: qsTr("Plan It")
                icon.name: "dialog-ok"
                onTriggered: planDialog.submit()
            }
        ]

        ColumnLayout {
            spacing: Kirigami.Units.largeSpacing

            Controls.Label {
                Layout.fillWidth: true
                Layout.preferredWidth: Kirigami.Units.gridUnit * 16
                visible: planDialog.withChoice
                text: planDialog.info.intro || ""
                wrapMode: Text.Wrap
            }
            Hint {
                visible: planDialog.mode === "replaceDrive"
                text: planDialog.info.after || ""
            }
            Hint {
                visible: planDialog.withChoice
                text: planDialog.info.hint || ""
            }
            Hint {
                visible: planDialog.mode === "newVg"
                text: qsTr("A volume group pools devices into one space; then you create volumes in it, and can grow them later.")
            }

            Kirigami.FormLayout {
                Layout.fillWidth: true

                Controls.TextField {
                    id: nameField
                    visible: planDialog.withName
                    Kirigami.FormData.label: qsTr("Name:")
                    placeholderText: planDialog.mode === "newVg" ? qsTr("e.g. data") : qsTr("e.g. media")
                }
                ColumnLayout {
                    visible: planDialog.withSize
                    Kirigami.FormData.label: qsTr("Size:")
                    RowLayout {
                        Controls.TextField {
                            id: amountField
                            enabled: !allBox.checked
                            validator: DoubleValidator { bottom: 0; decimals: 2; notation: DoubleValidator.StandardNotation }
                            horizontalAlignment: Text.AlignRight
                        }
                        Controls.ComboBox {
                            id: unitBox
                            enabled: !allBox.checked
                            model: ["MiB", "GiB", "TiB"]
                        }
                    }
                    Controls.CheckBox {
                        id: allBox
                        text: qsTr("Use all free space (%1)").arg(planDialog.info.maxText || "")
                    }
                }
                Controls.ComboBox {
                    id: levelBox
                    visible: planDialog.mode === "newRaid"
                    Kirigami.FormData.label: qsTr("Level:")
                    model: planDialog.levels
                    textRole: "name"
                }
                Hint {
                    visible: planDialog.mode === "newRaid"
                    Layout.maximumWidth: Kirigami.Units.gridUnit * 22
                    text: planDialog.level.hint || ""
                }
                Controls.RadioButton {
                    id: gptButton
                    visible: planDialog.mode === "table"
                    Kirigami.FormData.label: qsTr("Type:")
                    text: qsTr("GPT (recommended)")
                    checked: true
                }
                Controls.RadioButton {
                    id: msdosButton
                    visible: planDialog.mode === "table"
                    enabled: planDialog.info.msdos === true
                    text: qsTr("MS-DOS (MBR): only for very old computers")
                }
                Hint {
                    visible: planDialog.mode === "table"
                    Layout.maximumWidth: Kirigami.Units.gridUnit * 22
                    text: qsTr("MS-DOS tables hold disks up to 2 TiB and 4 primary partitions.")
                }
            }

            // ----- devices for a RAID array or volume group
            Kirigami.Heading {
                level: 4
                visible: planDialog.withChecklist
                text: qsTr("Devices")
            }
            Card {
                visible: planDialog.withChecklist || planDialog.withChoice
                implicitHeight: candidateColumn.implicitHeight + Kirigami.Units.smallSpacing * 2
                Controls.ButtonGroup { id: choiceGroup }
                ColumnLayout {
                    id: candidateColumn
                    anchors.fill: parent
                    anchors.margins: Kirigami.Units.smallSpacing
                    spacing: 0
                    Repeater {
                        model: planDialog.info.candidates || []
                        delegate: RowLayout {
                            id: candidate
                            required property var modelData
                            Layout.fillWidth: true
                            spacing: Kirigami.Units.largeSpacing
                            Controls.CheckBox {
                                visible: planDialog.withChecklist
                                checked: planDialog.picks[candidate.modelData.name] === true
                                text: candidate.modelData.short
                                onToggled: {
                                    const copy = Object.assign({}, planDialog.picks);
                                    copy[candidate.modelData.name] = checked;
                                    planDialog.picks = copy;
                                }
                            }
                            Controls.RadioButton {
                                visible: planDialog.withChoice
                                checked: planDialog.choice === candidate.modelData.name
                                text: candidate.modelData.short
                                Controls.ButtonGroup.group: choiceGroup
                                onToggled: if (checked) planDialog.choice = candidate.modelData.name
                            }
                            Controls.Label {
                                text: candidate.modelData.sizeText
                                Layout.minimumWidth: Kirigami.Units.gridUnit * 4
                            }
                            Controls.Label {
                                Layout.fillWidth: true
                                text: candidate.modelData.text
                                elide: Text.ElideRight
                                color: candidate.modelData.erases ? root.dangerColor : Kirigami.Theme.textColor
                            }
                        }
                    }
                    Controls.Label {
                        visible: (planDialog.info.candidates || []).length === 0
                        Layout.fillWidth: true
                        Layout.preferredWidth: Kirigami.Units.gridUnit * 16
                        padding: Kirigami.Units.smallSpacing
                        text: planDialog.withChoice ? qsTr("No free drive is large enough. Plug one in and click Rescan.")
                                                    : qsTr("No free disk or partition can be used.")
                        color: root.dangerColor
                        wrapMode: Text.Wrap
                    }
                }
            }
            Controls.Label {
                Layout.fillWidth: true
                Layout.preferredWidth: Kirigami.Units.gridUnit * 16
                visible: planDialog.mode === "newRaid"
                text: planDialog.summary.text + (planDialog.summary.erases ? qsTr(" · erases what's on the red devices") : "")
                color: planDialog.summary.erases ? root.dangerColor : Kirigami.Theme.textColor
                wrapMode: Text.Wrap
            }

            // ----- what goes on it
            Kirigami.Heading {
                level: 4
                visible: planDialog.mode === "newRaid"
                text: qsTr("On the new array")
            }
            Kirigami.FormLayout {
                Layout.fillWidth: true
                visible: planDialog.withContent || planDialog.mode === "mount"

                Controls.ComboBox {
                    id: fsBox
                    visible: planDialog.withContent
                    Kirigami.FormData.label: qsTr("Filesystem:")
                    model: planDialog.fsRows
                    textRole: "name"
                }
                Hint {
                    visible: planDialog.withContent
                    Layout.maximumWidth: Kirigami.Units.gridUnit * 20
                    text: planDialog.fsRows.length > 0 && fsBox.currentIndex >= 0 ? planDialog.fsRows[fsBox.currentIndex].hint : ""
                }
                Controls.TextField {
                    id: labelField
                    visible: planDialog.withContent
                    enabled: planDialog.fs !== ""
                    Kirigami.FormData.label: qsTr("Label:")
                    placeholderText: qsTr("Optional, e.g. Backup")
                }
                Controls.ComboBox {
                    id: mountBox
                    visible: planDialog.withContent || planDialog.mode === "mount"
                    enabled: planDialog.mode === "mount" || (planDialog.fs !== "" && planDialog.fs !== "swap")
                    Kirigami.FormData.label: qsTr("Mount point:")
                    editable: true
                    model: planDialog.mode === "mount" ? (planDialog.info.mounts || []) : [""].concat(planDialog.info.mounts || [])
                    Layout.minimumWidth: Kirigami.Units.gridUnit * 14
                }
                Hint {
                    visible: planDialog.withContent || planDialog.mode === "mount"
                    Layout.maximumWidth: Kirigami.Units.gridUnit * 20
                    text: planDialog.mode === "mount"
                          ? qsTr("Leave empty to stop mounting it at startup. The files on it aren't changed.")
                          : qsTr("Mounted there at every startup (saved in /etc/fstab). Leave empty to open it from Dolphin when needed.")
                }
                Controls.CheckBox {
                    id: encryptBox
                    visible: planDialog.withContent
                    enabled: planDialog.fs !== ""
                    Kirigami.FormData.label: qsTr("Encryption:")
                    text: qsTr("Encrypt (LUKS2)")
                }
                Kirigami.PasswordField {
                    id: password1
                    visible: planDialog.withContent && encryptBox.checked && planDialog.fs !== ""
                    Kirigami.FormData.label: qsTr("Password:")
                    placeholderText: qsTr("At least 8 characters")
                }
                Kirigami.PasswordField {
                    id: password2
                    visible: password1.visible
                    placeholderText: qsTr("Type it again")
                }
                Hint {
                    visible: password1.visible
                    Layout.maximumWidth: Kirigami.Units.gridUnit * 20
                    text: qsTr("Without the password nobody can read the data, not even you: keep it safe.") + " "
                          + (mountBox.editText.trim() !== "" && planDialog.fs !== "swap"
                             ? qsTr("You'll be asked for it at every startup.") : qsTr("Dolphin asks for it when you open the drive."))
                }
            }

            Controls.Label {
                Layout.fillWidth: true
                Layout.preferredWidth: Kirigami.Units.gridUnit * 16
                visible: (planDialog.mode === "format" && planDialog.info.erases === true)
                         || (planDialog.mode === "table" && (planDialog.info.erases || "") !== "")
                text: planDialog.mode === "table" ? planDialog.info.erases || "" : qsTr("Formatting erases everything on it.")
                color: root.dangerColor
                font.weight: Font.Bold
                wrapMode: Text.Wrap
            }
            Kirigami.InlineMessage {
                Layout.fillWidth: true
                visible: planDialog.error !== ""
                type: Kirigami.MessageType.Error
                text: planDialog.error
            }
            Controls.Label {
                Layout.fillWidth: true
                Layout.preferredWidth: Kirigami.Units.gridUnit * 16
                text: qsTr("This is only planned: nothing is written until you click <b>Apply Changes</b>.")
                wrapMode: Text.Wrap
                color: Kirigami.Theme.disabledTextColor
            }
        }
    }

    // The full list of steps libstorage-ng will run; erasing steps need a tick to continue
    Kirigami.Dialog {
        id: applyDialog
        objectName: "applyDialog"
        padding: Kirigami.Units.largeSpacing
        readonly property var steps: root.backend.applySteps
        readonly property bool danger: steps.some(s => s.danger)

        title: qsTr("Apply Changes")
        preferredWidth: Kirigami.Units.gridUnit * 36
        standardButtons: Kirigami.Dialog.Cancel
        onOpened: understood.checked = false
        customFooterActions: [
            Kirigami.Action {
                text: qsTr("Apply")
                icon.name: "dialog-ok-apply"
                enabled: (!applyDialog.danger || understood.checked) && !root.backend.preview
                onTriggered: {
                    applyDialog.close();
                    root.backend.commit();
                }
            }
        ]

        ColumnLayout {
            spacing: Kirigami.Units.largeSpacing
            Kirigami.Heading {
                level: 3
                Layout.fillWidth: true
                Layout.preferredWidth: Kirigami.Units.gridUnit * 16
                text: (applyDialog.steps.length === 1 ? qsTr("Apply 1 step to your disks?") : qsTr("Apply %1 steps to your disks?").arg(applyDialog.steps.length))
                wrapMode: Text.Wrap
            }
            Card {
                implicitHeight: stepColumn.implicitHeight + Kirigami.Units.largeSpacing * 2
                ColumnLayout {
                    id: stepColumn
                    anchors.fill: parent
                    anchors.margins: Kirigami.Units.largeSpacing
                    spacing: Kirigami.Units.smallSpacing
                    Repeater {
                        model: applyDialog.steps
                        delegate: RowLayout {
                            required property var modelData
                            required property int index
                            Layout.fillWidth: true
                            Kirigami.Icon {
                                source: "dialog-warning"
                                visible: parent.modelData.danger
                                Layout.preferredWidth: Kirigami.Units.iconSizes.small
                                Layout.preferredHeight: Kirigami.Units.iconSizes.small
                                Layout.alignment: Qt.AlignTop
                            }
                            Controls.Label {
                                Layout.fillWidth: true
                                Layout.preferredWidth: Kirigami.Units.gridUnit * 16
                                text: (parent.index + 1) + ".  " + parent.modelData.text
                                color: parent.modelData.danger ? root.dangerColor : Kirigami.Theme.textColor
                                wrapMode: Text.Wrap
                            }
                        }
                    }
                }
            }
            Controls.Label {
                Layout.fillWidth: true
                Layout.preferredWidth: Kirigami.Units.gridUnit * 16
                visible: applyDialog.danger
                text: qsTr("<b>Red steps erase data.</b> Files on those partitions can't be recovered afterwards. Make sure you have a backup.")
                color: root.dangerColor
                wrapMode: Text.Wrap
            }
            Controls.CheckBox {
                id: understood
                visible: applyDialog.danger
                text: qsTr("I understand that the data in the red steps will be erased")
            }
            Kirigami.InlineMessage {
                Layout.fillWidth: true
                visible: root.backend.preview
                type: Kirigami.MessageType.Warning
                text: qsTr("Preview: this is a saved disk layout, so these steps can't be applied.")
            }
        }
    }

    // Each step while changes are written; it can't be closed until they're done
    Kirigami.Dialog {
        id: progressDialog
        objectName: "progressDialog"
        padding: Kirigami.Units.largeSpacing
        readonly property var progress: root.backend.progress

        title: qsTr("Applying Changes")
        preferredWidth: Kirigami.Units.gridUnit * 34
        closePolicy: Controls.Popup.NoAutoClose
        showCloseButton: false
        standardButtons: Kirigami.Dialog.NoButton
        customFooterActions: [
            Kirigami.Action {
                text: qsTr("Close")
                icon.name: "dialog-close"
                enabled: progressDialog.progress.done === true
                onTriggered: root.backend.closeProgress()
            }
        ]

        ColumnLayout {
            spacing: Kirigami.Units.largeSpacing
            Controls.Label {
                Layout.fillWidth: true
                Layout.preferredWidth: Kirigami.Units.gridUnit * 16
                wrapMode: Text.Wrap
                font.weight: Font.Bold
                text: !progressDialog.progress.done ? qsTr("Applying changes… don't turn off the computer or unplug any disk.")
                    : progressDialog.progress.ok ? qsTr("All changes were applied.")
                    : qsTr("Applying stopped with an error. The steps before it were done; the list now shows your disks as they are.")
                color: !progressDialog.progress.done ? Kirigami.Theme.textColor
                     : progressDialog.progress.ok ? Kirigami.Theme.positiveTextColor : root.dangerColor
            }
            Controls.ProgressBar {
                Layout.fillWidth: true
                indeterminate: !progressDialog.progress.done
                value: progressDialog.progress.done ? 1 : 0
            }
            Controls.ScrollView {
                Layout.fillWidth: true
                Layout.preferredHeight: Kirigami.Units.gridUnit * 12
                Controls.TextArea {
                    readOnly: true
                    text: progressDialog.progress.log || ""
                    wrapMode: Text.Wrap
                    font.family: "monospace"
                    onTextChanged: cursorPosition = length
                }
            }
        }
    }

    Kirigami.PromptDialog {
        id: aboutDialog
        title: qsTr("About %1").arg(root.backend.appName)
        standardButtons: Kirigami.Dialog.Close
        preferredWidth: Kirigami.Units.gridUnit * 28

        ColumnLayout {
            spacing: Kirigami.Units.largeSpacing
            Kirigami.Heading {
                level: 2
                text: root.backend.appName + " " + root.backend.version
            }
            Controls.Label {
                Layout.fillWidth: true
                Layout.preferredWidth: Kirigami.Units.gridUnit * 16
                wrapMode: Text.Wrap
                text: qsTr("See your disks, partitions, LVM, RAID, encryption and Btrfs, and the health of your drives.")
            }
            Controls.Label {
                Layout.fillWidth: true
                Layout.preferredWidth: Kirigami.Units.gridUnit * 16
                wrapMode: Text.Wrap
                text: qsTr("Uses libstorage-ng, the storage library YaST uses. Changes are only planned until you click Apply Changes and confirm the list of steps.")
            }
            Controls.Label {
                Layout.fillWidth: true
                Layout.preferredWidth: Kirigami.Units.gridUnit * 16
                wrapMode: Text.Wrap
                text: qsTr("Licence: GPL-2.0-only") + "<br><a href='https://github.com/nhaas11/chameleon-partitioner'>github.com/nhaas11/chameleon-partitioner</a>"
                onLinkActivated: link => Qt.openUrlExternally(link)
            }
            Controls.Label {
                Layout.fillWidth: true
                text: qsTr("Not an official openSUSE product.")
                color: Kirigami.Theme.disabledTextColor
            }
        }
    }
}
