#!/usr/bin/python3
# SPDX-License-Identifier: GPL-2.0-only
"""Chameleon Partitioner: see your disks, partitions, LVM, RAID, encryption and Btrfs.

The window runs as you. Disks are read and changed by chameleon-partitioner-helper,
which runs as root through pkexec and uses libstorage-ng, the storage library
YaST uses. Changes are planned first and written only after you confirm the
full list of steps.
"""

import html
import json
import os
import re
import sys

from PyQt6.QtCore import QModelIndex, QPointF, QProcess, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QLinearGradient, QFont, QIcon, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QFrame,
    QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
    QMenu, QRadioButton, QScrollArea, QSizePolicy, QSplitter, QStackedWidget, QStyledItemDelegate, QToolBar, QToolButton, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

VERSION = "0.1.1"
APP_NAME = "Chameleon Partitioner"
HERE = os.path.dirname(os.path.abspath(__file__))
INSTALLED_HELPER = "/usr/libexec/chameleon-partitioner/chameleon-partitioner-helper"


def helper_path():
    if HERE.startswith("/usr/") and os.path.exists(INSTALLED_HELPER):
        return INSTALLED_HELPER
    local = os.path.join(HERE, "chameleon-partitioner-helper")
    return local if os.path.exists(local) else INSTALLED_HELPER


# ---------------------------------------------------------------- formatting


def human_size(n):
    if n is None:
        return ""
    n = float(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if n < 1024 or unit == "PiB":
            if unit == "B":
                return f"{n:.0f} B"
            return f"{n:.1f} {unit}" if n < 100 else f"{n:.0f} {unit}"
        n /= 1024


def short(name):
    return name.replace("/dev/mapper/", "").replace("/dev/", "")


FS_NAMES = {
    "vfat": "FAT", "exfat": "exFAT", "ntfs": "NTFS", "ntfs-3g": "NTFS", "btrfs": "Btrfs", "ext2": "ext2",
    "ext3": "ext3", "ext4": "ext4", "xfs": "XFS", "swap": "Swap", "f2fs": "F2FS", "iso9660": "ISO 9660",
    "udf": "UDF", "jfs": "JFS", "reiserfs": "ReiserFS", "squashfs": "SquashFS", "bcachefs": "bcachefs",
}

COLOURS = {
    "btrfs": "#27ae60", "ext2": "#3d8ee0", "ext3": "#3d8ee0", "ext4": "#3d8ee0", "xfs": "#8e6cd8",
    "vfat": "#f39c1f", "exfat": "#e0b422", "ntfs": "#16a5a0", "ntfs-3g": "#16a5a0", "swap": "#e05a5a",
    "lvm-pv": "#d4a017", "raid-member": "#c0569b", "encryption": "#6c7a99", "bcache": "#7f8c8d",
    "other": "#95a5a6", "extended": "#95a5a6",
}

KIND_TEXT = {"lvm-pv": "LVM physical volume", "raid-member": "RAID member", "bcache": "bcache",
             "extended": "Extended partition"}


def inner(content):
    """Follow encryption down to what's stored inside it."""
    while content and content.get("kind") == "encryption":
        if not content.get("content"):
            return content
        content = content["content"]
    return content


def content_colour(content):
    c = inner(content)
    if not c:
        return None
    if c["kind"] == "filesystem":
        return COLOURS.get(c["type"], COLOURS["other"])
    return COLOURS.get(c["kind"], COLOURS["other"])


def content_text(content):
    """One-line description, e.g. 'Btrfs', 'Encrypted (LUKS2) › LVM: data'."""
    if not content:
        return ""
    k = content["kind"]
    if k == "encryption":
        rest = content_text(content.get("content"))
        lock = f"Encrypted ({content['type'].upper()})"
        return f"{lock} › {rest}" if rest else lock
    if k == "filesystem":
        return FS_NAMES.get(content["type"], content["type"])
    if k == "lvm-pv":
        return f"LVM: {content['vg']}" if content.get("vg") else "LVM physical volume"
    if k == "raid-member":
        return f"RAID: {short(content['raid'])}"
    return KIND_TEXT.get(k, k)


def mount_of(content):
    c = inner(content)
    if c and c.get("kind") == "filesystem" and c.get("mount"):
        return c["mount"]
    return None


PREVIEW = False      # True when showing a saved layout: its mount points aren't this computer's


def usage(mount):
    """(used, total) bytes for an active mount point, else None."""
    if PREVIEW or not mount or not mount.get("active") or not mount["path"].startswith("/"):
        return None
    try:
        st = os.statvfs(mount["path"])
    except OSError:
        return None
    total = st.f_blocks * st.f_frsize
    if not total:
        return None
    return total - st.f_bfree * st.f_frsize, total


def usage_text(mount):
    u = usage(mount)
    if not u:
        return ""
    used, total = u
    return f"{human_size(used)} used ({used * 100 // total}%)"


def parse_mdstat(text):
    """{'/dev/md0': {'up': 5, 'total': 5, 'action': 'resync', 'percent': 1.2, 'finish': '228.3min'}}"""
    out, current = {}, None
    for line in text.splitlines():
        m = re.match(r"^(md\S+)\s*:\s*(\S+)", line)
        if m:
            current = {"state": m.group(2), "up": None, "total": None, "action": "", "percent": None, "finish": "",
                       "replacing": "(R)" in line}
            out["/dev/" + m.group(1)] = current
            continue
        if current is None:
            continue
        m = re.search(r"\[(\d+)/(\d+)\]\s*\[([U_]+)\]", line)
        if m:
            current["total"], current["up"] = int(m.group(1)), int(m.group(2))
        m = re.search(r"(resync|recovery|reshape|check|repair)\s*=\s*([\d.]+)%.*?finish=([\d.]+min)", line)
        if m:
            current["action"], current["percent"], current["finish"] = m.group(1), float(m.group(2)), m.group(3)
        elif re.search(r"(resync|recovery)\s*=\s*(DELAYED|PENDING)", line):
            current["action"] = "waiting"
    return out


def read_member_states(md_name):
    """{'/dev/sdd': 'want_replacement', ...}: the kernel's live state of each member (no root needed)."""
    out = {}
    base = f"/sys/block/{os.path.basename(os.path.realpath(md_name))}/md"
    try:
        entries = os.listdir(base)
    except OSError:
        return out
    for e in entries:
        if not e.startswith("dev-"):
            continue
        try:
            with open(f"{base}/{e}/state") as f:
                words = [w.strip() for w in f.read().split(",")]
        except OSError:
            continue
        state = next((w for w in ("faulty", "replacement", "want_replacement", "spare") if w in words),
                     words[0] if words else "")
        out["/dev/" + e[4:]] = state
    return out


def read_mdstat():
    try:
        with open("/proc/mdstat") as f:
            return parse_mdstat(f.read())
    except OSError:
        return {}


def raid_status_text(st):
    """(text, colour) for one array's live state."""
    if not st:
        return "", None
    if st["up"] is not None and st["total"] and st["up"] < st["total"]:
        missing = st["total"] - st["up"]
        text = f"⚠ Degraded: {missing} of {st['total']} devices missing or failed. Replace it soon."
        if st["action"] == "recovery":
            text = f"Rebuilding onto a new device: {st['percent']:.1f}% (about {fmt_minutes(st['finish'])} left)"
            return text, "#f67400"
        return text, "#da4453"
    if st.get("replacing") and st["action"] == "recovery":
        return (f"Copying onto the replacement drive: {st['percent']:.1f}% (about {fmt_minutes(st['finish'])} "
                "left). The array stays protected while it copies.", "#f67400")
    if st.get("replacing"):
        return "Waiting to copy onto the replacement drive.", "#f67400"
    if st["action"] in ("resync", "recovery", "reshape"):
        return (f"Building redundancy: {st['percent']:.1f}% (about {fmt_minutes(st['finish'])} left). "
                "It can already be used; it's protected once this finishes.", "#f67400")
    if st["action"] in ("check", "repair"):
        return f"Checking: {st['percent']:.1f}% (about {fmt_minutes(st['finish'])} left)", None
    if st["action"] == "waiting":
        return "Waiting to build redundancy (another array is syncing first).", "#f67400"
    return "✔ Healthy: all devices working.", "#27ae60"


def fmt_minutes(finish):
    try:
        m = float(finish.replace("min", ""))
    except ValueError:
        return finish
    if m < 60:
        return f"{m:.0f} min"
    return f"{int(m // 60)} h {int(m % 60)} min"


def disk_title(dev):
    if dev["kind"] == "raid":
        return f"RAID {short(dev['name'])}"
    return dev["model"] or disk_kind_text(dev)


def disk_kind_text(dev):
    if dev["kind"] == "raid":
        return dev.get("level", "RAID").replace("RAID", "RAID ")
    if dev.get("transport") == "USB":
        return "USB drive"
    if dev.get("nvme"):
        return "NVMe SSD"
    if dev.get("rotational"):
        return "Hard disk"
    if dev["kind"] == "disk":
        return "SSD"
    return dev["kind"].capitalize()


# Background tints that tell drives inside the computer from plugged-in ones (sidebar and disk page).
# Translucent, so they read on light and dark themes.
INTERNAL_TINT = (41, 128, 185, 40)      # blue
EXTERNAL_TINT = (155, 89, 182, 56)      # purple


def is_external(dev):
    """Plugged in from outside (USB, FireWire) rather than built into the computer."""
    return dev.get("kind") == "disk" and dev.get("transport") in ("USB", "SBP")


def place_tint(dev):
    """(QColor, words) for a disk, or (None, "") for anything else."""
    if dev.get("kind") != "disk":
        return None, ""
    if is_external(dev):
        return QColor(*EXTERNAL_TINT), "USB · plugged in" if dev.get("transport") == "USB" else "External · plugged in"
    return QColor(*INTERNAL_TINT), "Inside this computer"


def place_tag(dev):
    """A small coloured label saying where the drive is, or None."""
    colour, words = place_tint(dev)
    if colour is None:
        return None
    tag = QLabel(words)
    tag.setStyleSheet(f"QLabel {{ background: rgba({colour.red()}, {colour.green()}, {colour.blue()}, "
                      f"{min(255, colour.alpha() * 2)}); border-radius: 4px; padding: 2px 8px; }}")
    tag.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
    return tag


HEALTH_ROLE = Qt.ItemDataRole.UserRole + 5     # sidebar: "problem" puts a red dot on the drive


class SidebarDelegate(QStyledItemDelegate):
    """Draws a red dot at the right of drives whose health check found problems."""

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        if index.data(HEALTH_ROLE) != "problem":
            return
        d = 10
        r = option.rect
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor("white"), 1.5))
        painter.setBrush(QColor("#da4453"))
        painter.drawEllipse(QRectF(r.right() - d - 12, r.center().y() - d / 2, d, d))
        painter.restore()


def disk_icon(dev):
    if dev["kind"] == "raid":
        return "drive-multidisk"
    if dev.get("transport") == "USB":
        return "drive-removable-media-usb"
    if dev.get("rotational"):
        return "drive-harddisk"
    return "drive-harddisk-solidstate"


# ---------------------------------------------------------------- partition bar


class PartitionBar(QWidget):
    """A disk drawn as a bar of coloured partitions; free space is striped."""

    clicked = pyqtSignal(object)

    MIN_SEGMENT = 34

    def __init__(self, parent=None):
        super().__init__(parent)
        self.segments = []       # dicts: size, colour (None = free), title, subtitle, key, locked
        self.selected = None
        self._rects = []
        self.setMinimumHeight(64)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMouseTracking(True)

    def sizeHint(self):
        return QSize(600, 64)

    def set_segments(self, segments):
        self.segments = segments
        self.selected = None
        self.update()

    def select(self, key):
        self.selected = key
        self.update()

    def _layout(self):
        """Segment widths: proportional, but every segment at least MIN_SEGMENT wide."""
        w = self.width() - 2
        n = len(self.segments)
        if not n:
            return []
        gap = 2
        avail = max(w - gap * (n - 1), n)
        total = sum(max(s["size"], 1) for s in self.segments)
        widths = [max(s["size"], 1) / total * avail for s in self.segments]
        small = [i for i, x in enumerate(widths) if x < self.MIN_SEGMENT]
        if small and len(small) < n:
            need = sum(self.MIN_SEGMENT - widths[i] for i in small)
            big = [i for i in range(n) if i not in small]
            big_total = sum(widths[i] for i in big)
            for i in small:
                widths[i] = self.MIN_SEGMENT
            for i in big:
                widths[i] -= need * widths[i] / big_total
        rects, x = [], 1.0
        for wd in widths:
            rects.append(QRectF(x, 1, wd, self.height() - 2))
            x += wd + gap
        return rects

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = self.palette()
        self._rects = self._layout()
        outer = QPainterPath()
        outer.addRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 7, 7)
        p.setClipPath(outer)
        for seg, r in zip(self.segments, self._rects):
            if seg["colour"]:
                base = QColor(seg["colour"])
                grad = QLinearGradient(r.topLeft(), r.bottomLeft())
                grad.setColorAt(0, base.lighter(115))
                grad.setColorAt(1, base.darker(108))
                p.fillRect(r, grad)
                text_colour = QColor("#ffffff") if base.lightnessF() < 0.62 else QColor("#1b1e20")
            else:
                p.fillRect(r, pal.color(QPalette.ColorRole.AlternateBase))
                p.save()
                p.setClipRect(r)
                stripe = QColor(pal.color(QPalette.ColorRole.WindowText))
                stripe.setAlphaF(0.16)
                p.setPen(QPen(stripe, 1.5))
                step = 8
                x = r.left() - r.height()
                while x < r.right():
                    p.drawLine(QPointF(x, r.bottom()), QPointF(x + r.height(), r.top()))
                    x += step
                p.restore()
                text_colour = pal.color(QPalette.ColorRole.WindowText)
            if seg.get("new"):
                p.save()
                p.setPen(QPen(QColor(255, 255, 255, 230), 2, Qt.PenStyle.DashLine))
                p.drawRect(r.adjusted(2, 2, -2, -2))
                p.restore()
            if seg["key"] is not None and seg["key"] == self.selected:
                p.save()
                p.setPen(QPen(pal.color(QPalette.ColorRole.Highlight), 3))
                p.drawRoundedRect(r.adjusted(1.5, 1.5, -1.5, -1.5), 5, 5)
                p.restore()
            if r.width() > 46:
                p.setPen(text_colour)
                inner_r = r.adjusted(7, 6, -6, -6)
                f = QFont(self.font())
                f.setBold(True)
                p.setFont(f)
                fm = p.fontMetrics()
                title = ("🔒 " if seg.get("locked") else "") + seg["title"]
                p.drawText(inner_r, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
                           fm.elidedText(title, Qt.TextElideMode.ElideRight, int(inner_r.width())))
                f.setBold(False)
                p.setFont(f)
                fm = p.fontMetrics()
                p.drawText(inner_r, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom,
                           fm.elidedText(seg["subtitle"], Qt.TextElideMode.ElideRight, int(inner_r.width())))
        p.setClipping(False)
        p.setPen(QPen(pal.color(QPalette.ColorRole.Mid), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(outer)

    def _segment_at(self, pos):
        for seg, r in zip(self.segments, self._rects):
            if r.contains(QPointF(pos)):
                return seg
        return None

    def mouseMoveEvent(self, event):
        seg = self._segment_at(event.position())
        self.setToolTip(f"{seg['title']}\n{seg['subtitle']}" if seg else "")
        self.setCursor(Qt.CursorShape.PointingHandCursor if seg and seg["key"] is not None
                       else Qt.CursorShape.ArrowCursor)

    def mousePressEvent(self, event):
        seg = self._segment_at(event.position())
        if seg and seg["key"] is not None:
            self.clicked.emit(seg["key"])


# ---------------------------------------------------------------- pages


def heading(text, subtitle="", tag=None):
    box = QWidget()
    lay = QVBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(2)
    title = QLabel(text)
    f = title.font()
    f.setPointSizeF(f.pointSizeF() * 1.5)
    f.setBold(True)
    title.setFont(f)
    title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    lay.addWidget(title)
    if subtitle:
        sub = QLabel(subtitle)
        sub.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        sub.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(sub)
    if tag is not None:
        lay.addSpacing(4)
        lay.addWidget(tag)
    return box


def section(text):
    label = QLabel(text)
    f = label.font()
    f.setBold(True)
    label.setFont(f)
    return label


class Table(QTreeWidget):
    """The rows under a bar: one row per partition, nested rows for what's inside."""

    def __init__(self, columns):
        super().__init__()
        self.setColumnCount(len(columns))
        self.setHeaderLabels(columns)
        self.setRootIsDecorated(True)
        self.setUniformRowHeights(True)
        self.setAlternatingRowColors(True)
        self.setSizeAdjustPolicy(QTreeWidget.SizeAdjustPolicy.AdjustToContents)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.header().setStretchLastSection(True)
        self.itemExpanded.connect(lambda _: self.fit())
        self.itemCollapsed.connect(lambda _: self.fit())

    def fit(self):
        self.setRootIsDecorated(any(self.topLevelItem(i).childCount() for i in range(self.topLevelItemCount())))
        for i in range(self.columnCount() - 1):
            self.resizeColumnToContents(i)
            self.setColumnWidth(i, self.columnWidth(i) + 14)
        it = self.model()
        def count(parent):
            n = 0
            for r in range(it.rowCount(parent)):
                n += 1
                idx = it.index(r, 0, parent)
                if self.isExpanded(idx):
                    n += count(idx)
            return n
        rows = count(QModelIndex())
        row_h = self.sizeHintForRow(0) if rows else 24
        self.setFixedHeight(self.header().sizeHint().height() + max(rows, 1) * row_h + 2 * self.frameWidth() + 4)


def colour_dot(colour):
    pm = QPixmap(12, 12)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(colour) if colour else QColor(0, 0, 0, 0))
    if not colour:
        p.setPen(QPen(QColor("#888888"), 1, Qt.PenStyle.DashLine))
    p.drawRoundedRect(QRectF(1, 1, 10, 10), 3, 3)
    p.end()
    return QIcon(pm)


class Page(QScrollArea):
    """Scrollable page with a heading, a bar, a table and extra sections."""

    navigate = pyqtSignal(str, str)       # kind, name

    def __init__(self):
        super().__init__()
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        self.lay = QVBoxLayout(body)
        self.lay.setContentsMargins(22, 18, 22, 18)
        self.lay.setSpacing(12)
        self.setWidget(body)

    def finish(self):
        self.lay.addStretch(1)


def content_rows(parent, content, link_cb):
    """Add nested rows for encryption > LVM/filesystem under `parent`."""
    if not content or content["kind"] != "encryption":
        return
    row = QTreeWidgetItem(parent)
    row.setText(0, short(content["name"]))
    row.setText(2, "Encrypted volume" + (" (open)" if content.get("active") else " (locked)"))
    row.setText(3, content_text(content.get("content")) or "Nothing inside yet")
    inside = content.get("content")
    m = mount_of(inside)
    if m:
        row.setText(5, m["path"])
        row.setText(6, usage_text(m))
    if inside:
        row.setIcon(0, colour_dot(content_colour(inside)))
        if inside["kind"] == "lvm-pv":
            row.setData(0, Qt.ItemDataRole.UserRole, ("vg", inside.get("vg", "")))
        if inside["kind"] == "filesystem" and inside["type"] == "btrfs":
            row.setData(0, Qt.ItemDataRole.UserRole, ("btrfs", str(inside.get("btrfs"))))
        content_rows(row, inside, link_cb)
    parent.setExpanded(True)


class DevicePage(Page):
    """A disk or RAID: its partitions, free space and health."""

    def __init__(self, dev, window):
        super().__init__()
        self.dev = dev
        self.window_ = window
        bits = [human_size(dev["size"]), disk_kind_text(dev)]
        if dev["pt"]:
            bits.append(f"{dev['pt']} partition table")
        elif dev["content"] is None:
            bits.append("no partition table")
        bits.insert(0, short(dev["name"]))
        if not dev["model"] and dev["kind"] != "raid":
            bits.remove(disk_kind_text(dev))
        if dev.get("read_only"):
            bits.append("read-only")
        self.header_row = QHBoxLayout()
        self.header_row.addWidget(heading(disk_title(dev), " · ".join(bits), place_tag(dev)), 1)
        self.lay.addLayout(self.header_row)

        self.bar = PartitionBar()
        self.lay.addWidget(self.bar)
        self.actions_row = ActionRow(window, self)
        self.lay.addLayout(self.actions_row)
        if self.actions_row.table:                       # whole-disk action: next to the title
            self.actions_row.removeWidget(self.actions_row.table)
            self.header_row.addWidget(self.actions_row.table, 0, Qt.AlignmentFlag.AlignTop)
        self.table = Table(["Device", "Size", "Type", "Contents", "Label", "Mount Point", "Used"])
        self.lay.addWidget(self.table)
        self.items = {}
        segs = []
        parents = {}
        dim = self.palette().color(QPalette.ColorRole.PlaceholderText)
        if dev["segments"]:
            extended = next((s for s in dev["segments"] if s.get("type") == "extended"), None)

            def parent_for(s):
                if extended and s is not extended and extended["start"] <= s["start"] < extended["start"] + extended["size"]:
                    return parents.get(extended["name"], self.table)
                return self.table

            for s in dev["segments"]:
                if s["kind"] == "free":
                    key = f"free:{s['start']}"
                    segs.append({"size": s["size"], "colour": None, "title": "Free space",
                                 "subtitle": human_size(s["size"]), "key": key})
                    row = QTreeWidgetItem(parent_for(s))
                    row.setText(0, "Free space")
                    row.setText(1, human_size(s["size"]))
                    row.setText(3, "" if s.get("possible", True) else "No more partitions fit in this table")
                    row.setIcon(0, colour_dot(None))
                    for c in range(7):
                        row.setForeground(c, dim)
                    row.setData(0, Qt.ItemDataRole.UserRole + 1, key)
                    row.setData(0, Qt.ItemDataRole.UserRole + 2, {"what": "free", "seg": s})
                    self.items[key] = row
                    continue
                c = s["content"]
                colour = content_colour(c) or COLOURS["other"]
                text = content_text(c)
                m = mount_of(c)
                label = (inner(c) or {}).get("label", "") if c else ""
                new = s.get("new") or bool(inner(c) and inner(c).get("new"))
                subtitle = " · ".join(x for x in (human_size(s["size"]),
                                                   m["path"] if m else (text or s["id"])) if x)
                if s["type"] != "extended":
                    segs.append({"size": s["size"], "colour": colour if c else COLOURS["other"],
                                 "title": short(s["name"]), "subtitle": subtitle, "key": s["name"],
                                 "locked": bool(c and c["kind"] == "encryption"), "new": new})
                row = QTreeWidgetItem(parent_for(s))
                row.setText(0, short(s["name"]))
                row.setText(1, human_size(s["size"]))
                row.setText(2, s["id"] if s["type"] != "logical" else f"{s['id']} (logical)")
                row.setText(3, (text or ("" if s["type"] == "extended" else "Not formatted"))
                            + ("  · planned" if new else ""))
                row.setText(4, label or s.get("label", ""))
                row.setText(5, m["path"] if m else "")
                row.setText(6, usage_text(m))
                row.setIcon(0, colour_dot(colour if s["type"] != "extended" else None))
                if new:
                    f = row.font(0)
                    f.setBold(True)
                    for col in range(7):
                        row.setFont(col, f)
                row.setData(0, Qt.ItemDataRole.UserRole + 1, s["name"])
                row.setData(0, Qt.ItemDataRole.UserRole + 2, {"what": "partition", "seg": s})
                link = self._link(c)
                if link:
                    row.setData(0, Qt.ItemDataRole.UserRole, link)
                content_rows(row, c, None)
                self.items[s["name"]] = row
                parents[s["name"]] = row
                if s["type"] == "extended":
                    row.setExpanded(True)
        else:
            c = dev["content"]
            colour = content_colour(c)
            text = content_text(c)
            m = mount_of(c)
            new = bool(inner(c) and inner(c).get("new"))
            segs.append({"size": dev["size"], "colour": colour,
                         "title": text or "Empty",
                         "subtitle": " · ".join(x for x in (human_size(dev["size"]), m["path"] if m else "") if x)
                         if c else "No partition table", "key": dev["name"],
                         "locked": bool(c and c["kind"] == "encryption"), "new": new})
            row = QTreeWidgetItem(self.table)
            row.setText(0, short(dev["name"]))
            row.setText(1, human_size(dev["size"]))
            row.setText(2, "Whole device")
            row.setText(3, (text or "Empty: no partition table") + ("  · planned" if new else ""))
            row.setText(4, (inner(c) or {}).get("label", "") if c else "")
            row.setText(5, m["path"] if m else "")
            row.setText(6, usage_text(m))
            row.setIcon(0, colour_dot(colour))
            row.setData(0, Qt.ItemDataRole.UserRole + 1, dev["name"])
            row.setData(0, Qt.ItemDataRole.UserRole + 2, {"what": "whole", "seg": dev})
            link = self._link(c)
            if link:
                row.setData(0, Qt.ItemDataRole.UserRole, link)
            content_rows(row, c, None)
            self.items[dev["name"]] = row
        self.bar.set_segments(segs)
        self.bar.clicked.connect(self._bar_clicked)
        self.table.itemSelectionChanged.connect(self._row_selected)
        self.table.itemDoubleClicked.connect(self._row_activated)
        self.table.fit()
        self.actions_row.update_for(None)
        if dev["kind"] == "raid":
            b = QPushButton(QIcon.fromTheme("edit-delete"), "Delete RAID")
            b.clicked.connect(lambda: window.request_change("delete_raid", {"name": dev["name"]}))
            member = (dev["content"] or {}).get("kind") in ("lvm-pv",)
            ActionRow._set(b, not dev["in_use"] and not member,
                           f"It's {dev['in_use']}. Unmount it first." if dev["in_use"]
                           else f"It's part of the volume group {(dev['content'] or {}).get('vg', '')}: delete that first.")
            self.header_row.addWidget(b, 0, Qt.AlignmentFlag.AlignTop)

        hint = QLabel("Double-click a row marked with LVM, RAID or Btrfs to open it.")
        hint.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        if any(self._has_links(self.table.topLevelItem(i)) for i in range(self.table.topLevelItemCount())):
            self.lay.addWidget(hint)

        if dev["kind"] == "raid":
            self.lay.addWidget(section("RAID"))
            form = QFormLayout()
            self.raid_state = QLabel()
            self.raid_state.setWordWrap(True)
            self.lay.addWidget(self.raid_state)
            self.update_raid_state()
            if not dev.get("new") and not PREVIEW:
                self.raid_timer = QTimer(self)
                self.raid_timer.timeout.connect(self.update_raid_state)
                self.raid_timer.start(5000)
            form.addRow("Level:", QLabel(dev.get("level", "").replace("RAID", "RAID ")))
            if dev.get("uuid"):
                u = QLabel(dev["uuid"])
                u.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                form.addRow("UUID:", u)
            self.lay.addLayout(form)
            self.lay.addWidget(section("Drives in this array"))
            row = QHBoxLayout()
            self.add_drive = QPushButton(QIcon.fromTheme("list-add"), "Add Drive…")
            self.add_drive.clicked.connect(self._add_drive)
            self.replace_drive = QPushButton(QIcon.fromTheme("view-refresh"), "Replace Drive…")
            self.replace_drive.clicked.connect(self._replace_drive)
            self.remove_drive = QPushButton(QIcon.fromTheme("list-remove"), "Remove Drive")
            self.remove_drive.clicked.connect(self._remove_drive)
            row.addWidget(self.add_drive)
            row.addWidget(self.replace_drive)
            row.addWidget(self.remove_drive)
            row.addStretch(1)
            self.lay.addLayout(row)
            self.members = Table(["Drive", "Size", "Role"])
            for m in dev.get("member_roles", []):
                m = dict(m)
                r = QTreeWidgetItem(self.members, [short(m["name"]), human_size(m["size"]), ""])
                r.setData(0, Qt.ItemDataRole.UserRole, m)
                self._show_role(r)
                if m["new"]:
                    f = r.font(0)
                    f.setBold(True)
                    for c in range(3):
                        r.setFont(c, f)
            self.lay.addWidget(self.members)
            self.members.fit()
            self.members.itemSelectionChanged.connect(self._member_selected)
            raid0 = dev.get("level") == "RAID0"
            ActionRow._set(self.add_drive, not raid0, "RAID 0 has no redundancy, so it can't take a replacement.")
            self.update_roles()
            self._member_selected()

        if dev["kind"] == "disk":
            self.lay.addWidget(section("Drive health"))
            self.health_box = QVBoxLayout()
            self.health_status = QLabel("Checking drive health…")
            self.health_status.setWordWrap(True)
            self.health_box.addWidget(self.health_status)
            self.health_form = QFormLayout()
            self.health_box.addLayout(self.health_form)
            self.lay.addLayout(self.health_box)
        self.finish()

    ROLE_TEXT = {"active": "Active", "spare": "Hot spare: takes over when a drive fails",
                 "failed": "Failed or replaced: remove it from the array",
                 "replacement": "Replacement: data is being copied onto it",
                 "want_replacement": "Being replaced: keeps working until the copy finishes"}

    def _show_role(self, item):
        m = item.data(0, Qt.ItemDataRole.UserRole)
        item.setText(2, self.ROLE_TEXT.get(m["role"], m["role"]) + ("  · planned" if m["new"] else ""))
        colour = {"failed": "#da4453", "replacement": "#f67400", "want_replacement": "#f67400"}.get(m["role"])
        item.setForeground(2, QColor(colour) if colour else self.members.palette().text())

    def update_roles(self):
        """Follow the kernel's live member states, so a running replacement shows without a rescan."""
        if PREVIEW or self.dev.get("new"):
            return
        live = read_member_states(self.dev["name"])
        role_of = {"faulty": "failed", "replacement": "replacement", "want_replacement": "want_replacement",
                   "spare": "spare", "in_sync": "active"}
        changed = False
        for i in range(self.members.topLevelItemCount()):
            item = self.members.topLevelItem(i)
            m = item.data(0, Qt.ItemDataRole.UserRole)
            role = role_of.get(live.get(m["name"], ""))
            if role and not m["new"] and role != m["role"]:
                m["role"] = role
                item.setData(0, Qt.ItemDataRole.UserRole, m)
                self._show_role(item)
                changed = True
        if changed:
            self.members.fit()
            self._member_selected()

    def _member_selected(self):
        items = self.members.selectedItems()
        m = items[0].data(0, Qt.ItemDataRole.UserRole) if items else None
        ok = bool(m) and (m["role"] in ("spare", "failed") or m["new"])
        ActionRow._set(self.remove_drive, ok,
                       "Select a spare or failed drive. Active drives can't be removed; "
                       "a drive that's unplugged is dropped by the array itself." if m else "Select a drive first.")
        raid0 = self.dev.get("level") == "RAID0"
        can = bool(m) and m["role"] == "active" and not m["new"] and not raid0 and not self.dev.get("new")
        if not m:
            why = "Select the working drive you want to replace."
        elif raid0:
            why = "RAID 0 has no redundancy, so its drives can't be replaced."
        elif self.dev.get("new"):
            why = "The array is only planned; apply it first."
        else:
            why = "Only an active drive can be replaced. Remove a failed drive and use Add Drive instead."
        ActionRow._set(self.replace_drive, can, why)

    def _replace_drive(self):
        items = self.members.selectedItems()
        if not items:
            return
        old = items[0].data(0, Qt.ItemDataRole.UserRole)
        st = read_mdstat().get(self.dev["name"]) if not PREVIEW else None
        if st and st["up"] is not None and st["total"] and st["up"] < st["total"]:
            QMessageBox.information(self, "Replace Drive", "This array is degraded. Use Add Drive to rebuild it "
                                    "first; a working drive can be replaced once it's healthy again.")
            return
        d = ReplaceDriveDialog(self.window_, self.dev, old, self.window_.layout_data)
        if d.exec():
            self.window_.request_change("replace_raid_device", d.result_args())

    def _remove_drive(self):
        items = self.members.selectedItems()
        if items:
            m = items[0].data(0, Qt.ItemDataRole.UserRole)
            self.window_.request_change("remove_raid_device", {"raid": self.dev["name"], "device": m["name"]})

    def _add_drive(self):
        st = read_mdstat().get(self.dev["name"]) if not PREVIEW else None
        degraded = bool(st and st["up"] is not None and st["total"] and st["up"] < st["total"])
        d = AddDriveDialog(self.window_, self.dev, self.window_.layout_data, degraded)
        if d.exec():
            self.window_.request_change("add_raid_device", d.result_args())

    def update_raid_state(self):
        if PREVIEW:
            self.raid_state.setText("Not shown in preview mode.")
            return
        st = read_mdstat().get(self.dev["name"])
        if st is None:
            self.raid_state.setText("Planned: it's created when you apply the changes." if self.dev.get("new")
                                    else "Not running.")
            return
        self.update_roles()
        text, colour = raid_status_text(st)
        self.raid_state.setText(f"<span style='color:{colour}'>{html.escape(text)}</span>" if colour
                                else html.escape(text))

    @staticmethod
    def _link(content):
        c = inner(content)
        if not c:
            return None
        if c["kind"] == "lvm-pv" and c.get("vg"):
            return ("vg", c["vg"])
        if c["kind"] == "raid-member":
            return ("raid", c["raid"])
        if c["kind"] == "filesystem" and c["type"] == "btrfs":
            return ("btrfs", str(c.get("btrfs")))
        return None

    def _has_links(self, item):
        if item.data(0, Qt.ItemDataRole.UserRole):
            return True
        return any(self._has_links(item.child(i)) for i in range(item.childCount()))

    def _bar_clicked(self, key):
        row = self.items.get(key)
        if row:
            self.table.setCurrentItem(row)

    def _row_selected(self):
        items = self.table.selectedItems()
        row = items[0] if items else None
        # the bar shows partitions: for a nested row (encryption…) select the partition above it
        while row is not None and row.data(0, Qt.ItemDataRole.UserRole + 2) is None and row.parent() is not None:
            row = row.parent()
        self.bar.select(row.data(0, Qt.ItemDataRole.UserRole + 1) if row else None)
        self.actions_row.update_for(row.data(0, Qt.ItemDataRole.UserRole + 2) if row else None)

    def select_key(self, key):
        row = self.items.get(key)
        if row:
            self.table.setCurrentItem(row)

    def _row_activated(self, item, _col):
        link = item.data(0, Qt.ItemDataRole.UserRole)
        if link:
            self.navigate.emit(*link)

    def show_health(self, h):
        if not hasattr(self, "health_status"):
            return
        while self.health_form.rowCount():
            self.health_form.removeRow(0)
        if not h.get("available"):
            self.health_status.setText(h.get("reason") or "No health data.")
        elif h["status"] == "good":
            self.health_status.setText("<b style='color:#27ae60'>✔ Healthy</b> — no problems reported by the drive.")
        else:
            lines = "".join(f"<li>{p}</li>" for p in h["problems"])
            self.health_status.setText(f"<b style='color:#da4453'>⚠ Problems found</b><ul>{lines}</ul>")
        for k, v in h.get("facts", []):
            value = QLabel(v)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)   # serials get copied
            self.health_form.addRow(f"{k}:", value)


class VgPage(Page):
    def __init__(self, vg, window):
        super().__init__()
        self.dev = {}
        sub = f"{human_size(vg['size'])} · {human_size(vg['free'])} free · on " + \
              ", ".join(short(p) for p in vg["pvs"])
        self.lay.addWidget(heading(f"Volume group {vg['name']}", sub))
        bar = PartitionBar()
        segs = []
        self.vg = vg
        self.window_ = window
        self.actions_row = ActionRow(window, self, partition_table=False)
        self.new_lv = QPushButton(QIcon.fromTheme("list-add"), "New Volume…")
        self.new_lv.clicked.connect(self._new_lv)
        self.del_lv = QPushButton(QIcon.fromTheme("edit-delete"), "Delete Volume")
        self.del_lv.clicked.connect(self._del_lv)
        self.del_vg = QPushButton(QIcon.fromTheme("edit-delete"), "Delete Volume Group")
        self.del_vg.clicked.connect(lambda: window.request_change("delete_vg", {"name": vg["name"]}))
        self.actions_row.insertWidget(0, self.new_lv)
        self.actions_row.insertWidget(self.actions_row.count() - 1, self.del_lv)
        self.actions_row.addWidget(self.del_vg)
        busy = next((lv["in_use"] for lv in vg["lvs"] if lv.get("in_use")), "")
        ActionRow._set(self.new_lv, vg["free"] > 0, "There's no free space left in this volume group.")
        ActionRow._set(self.del_vg, not busy, f"A volume in it is {busy}. Unmount it first.")
        ActionRow._set(self.del_lv, False, "Select a volume in the list first.")
        table = Table(["Logical Volume", "Size", "Type", "Contents", "Label", "Mount Point", "Used"])
        self.table = table
        for lv in vg["lvs"]:
            c = lv["content"]
            m = mount_of(c)
            colour = content_colour(c) or COLOURS["other"]
            segs.append({"size": lv["size"], "colour": colour, "title": lv["lv_name"],
                         "subtitle": " · ".join(x for x in (human_size(lv["size"]), m["path"] if m else "") if x),
                         "key": lv["name"], "locked": bool(c and c["kind"] == "encryption")})
            row = QTreeWidgetItem(table)
            row.setText(0, lv["lv_name"])
            row.setText(1, human_size(lv["size"]))
            row.setText(2, lv["type"].capitalize() + (f", {lv['stripes']} stripes" if lv.get("stripes", 0) > 1 else ""))
            row.setText(3, content_text(c) or "Not formatted")
            row.setText(4, (inner(c) or {}).get("label", "") if c else "")
            row.setText(5, m["path"] if m else "")
            row.setText(6, usage_text(m))
            row.setIcon(0, colour_dot(colour))
            row.setData(0, Qt.ItemDataRole.UserRole + 2, {"what": "lv", "seg": lv})
            content_rows(row, c, None)
        if vg["free"] > 0:
            segs.append({"size": vg["free"], "colour": None, "title": "Free space",
                         "subtitle": human_size(vg["free"]), "key": None})
        bar.set_segments(segs)
        self.lay.addWidget(bar)
        self.lay.addLayout(self.actions_row)
        self.lay.addWidget(table)
        table.fit()
        table.itemSelectionChanged.connect(self._row_selected)
        self.actions_row.update_for(None)
        form = QFormLayout()
        form.addRow("Extent size:", QLabel(human_size(vg["extent_size"])))
        form.addRow("Physical volumes:", QLabel(", ".join(vg["pvs"])))
        self.lay.addLayout(form)
        self.finish()

    def _row_selected(self):
        items = self.table.selectedItems()
        row = items[0] if items else None
        while row is not None and row.data(0, Qt.ItemDataRole.UserRole + 2) is None and row.parent() is not None:
            row = row.parent()
        target = row.data(0, Qt.ItemDataRole.UserRole + 2) if row else None
        self.actions_row.update_for(target)
        busy = target["seg"].get("in_use") if target else ""
        ActionRow._set(self.del_lv, bool(target) and not busy,
                       f"It's {busy}. Click Unmount first." if busy else "Select a volume in the list first.")

    def _new_lv(self):
        d = FormatDialog(self.window_, f"New Volume in {self.vg['name']}", create=True, max_size=self.vg["free"],
                         name_label="Name:")
        if d.exec():
            args = d.result_args()
            args["vg"] = self.vg["name"]
            self.window_.request_change("create_lv", args)

    def _del_lv(self):
        items = self.table.selectedItems()
        row = items[0] if items else None
        while row is not None and row.data(0, Qt.ItemDataRole.UserRole + 2) is None and row.parent() is not None:
            row = row.parent()
        if row is not None:
            self.window_.request_change("delete_lv", {"name": row.data(0, Qt.ItemDataRole.UserRole + 2)["seg"]["name"]})


class BtrfsPage(Page):
    def __init__(self, fs):
        super().__init__()
        mount = fs.get("mount")
        where = f"mounted at {mount['path']}" if mount else "not mounted"
        title = f"Btrfs {fs['label']}" if fs["label"] else "Btrfs on " + ", ".join(short(d) for d in fs["devices"])
        self.lay.addWidget(heading(title, f"{where} · " + ", ".join(fs["devices"])))
        form = QFormLayout()
        u = usage(mount)
        if u:
            form.addRow("Used:", QLabel(f"{human_size(u[0])} of {human_size(u[1])} ({u[0] * 100 // u[1]}%)"))
        if len(fs["devices"]) > 1 or fs["data_raid"] not in ("", "DEFAULT"):
            form.addRow("Data profile:", QLabel(fs["data_raid"]))
            form.addRow("Metadata profile:", QLabel(fs["metadata_raid"]))
        form.addRow("Quotas:", QLabel("on" if fs["quota"] else "off"))
        uuid = QLabel(fs["uuid"] or "—")
        uuid.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow("UUID:", uuid)
        self.lay.addLayout(form)

        subs = [s for s in fs["subvolumes"] if not s["snapshot"]]
        snaps = [s for s in fs["subvolumes"] if s["snapshot"]]
        self.lay.addWidget(section(f"Subvolumes ({len(subs)})"))
        table = Table(["Subvolume", "ID", "Mount Point", "Notes"])
        for s in subs:
            row = QTreeWidgetItem(table)
            row.setText(0, s["path"])
            row.setText(1, str(s["id"]) if s["id"] >= 0 else "")
            row.setText(2, s["mount"]["path"] if s["mount"] else "")
            row.setText(3, self._notes(s))
        self.lay.addWidget(table)
        table.fit()
        if snaps:
            self.lay.addWidget(section(f"Snapshots ({len(snaps)})"))
            note = QLabel("Snapper snapshots. Chameleon Updater's Disk Space & Snapshots window can remove old ones.")
            note.setForegroundRole(QPalette.ColorRole.PlaceholderText)
            note.setWordWrap(True)
            self.lay.addWidget(note)
            st = Table(["Snapshot", "ID", "Mount Point", "Notes"])
            for s in snaps:
                row = QTreeWidgetItem(st)
                row.setText(0, s["path"])
                row.setText(1, str(s["id"]) if s["id"] >= 0 else "")
                row.setText(2, s["mount"]["path"] if s["mount"] else "")
                row.setText(3, self._notes(s))
            self.lay.addWidget(st)
            st.fit()
        self.finish()

    @staticmethod
    def _notes(s):
        notes = []
        if s["default"]:
            notes.append("default (boots from this)")
        if s["nocow"]:
            notes.append("no copy-on-write")
        return ", ".join(notes)


class MessagePage(QWidget):
    retry = pyqtSignal()

    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.addStretch(1)
        self.icon = QLabel()
        self.icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.icon)
        self.text = QLabel()
        self.text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.text.setWordWrap(True)
        lay.addWidget(self.text)
        self.button = QPushButton(QIcon.fromTheme("view-refresh"), "Try Again")
        self.button.clicked.connect(self.retry.emit)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.button)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addStretch(2)

    def show_message(self, icon, text, button=False):
        self.icon.setPixmap(QIcon.fromTheme(icon).pixmap(64, 64))
        self.text.setText(text)
        self.button.setVisible(button)


# ---------------------------------------------------------------- changes: buttons and dialogs


FILESYSTEMS = [
    ("btrfs", "Btrfs", "Linux. Snapshots and compression; openSUSE's default."),
    ("ext4", "ext4", "Linux. Simple and proven."),
    ("xfs", "XFS", "Linux. Good for large files and big disks."),
    ("exfat", "exFAT", "Works with Windows, macOS and Linux.\nBest for USB drives and memory cards."),
    ("vfat", "FAT32", "Works almost everywhere, but files can't be larger than 4 GiB."),
    ("ntfs", "NTFS", "For disks shared with Windows."),
    ("swap", "Swap", "Extra memory for Linux when RAM runs out; not for files."),
]

UNITS = [("MiB", 2**20), ("GiB", 2**30), ("TiB", 2**40)]


class ActionRow(QHBoxLayout):
    """Buttons above a table: what can be done with the selected row."""

    def __init__(self, window, page, partition_table=True):
        super().__init__()
        self.window_ = window
        self.page = page
        self.target = None
        self.new_part = self._button("list-add", "New Partition…", self._new_partition)
        self.format = self._button("edit-clear-all", "Format…", self._format)
        self.mount = self._button("folder-open", "Mount Point…", self._mount)
        self.unmount = self._button("media-eject", "Unmount", self._unmount)
        self.delete = self._button("edit-delete", "Delete", self._delete)
        self.addStretch(1)
        self.table = None
        if partition_table:
            self.table = self._button("document-new", "New Partition Table…", self._new_table)
        if not partition_table:
            self.new_part.hide()
            self.delete.hide()

    def _button(self, icon, text, slot):
        b = QPushButton(QIcon.fromTheme(icon), text)
        b.clicked.connect(slot)
        self.addWidget(b)
        return b

    @staticmethod
    def _set(button, enabled, why=""):
        button.setEnabled(enabled)
        button.setToolTip("" if enabled else why)

    def update_for(self, target):
        self.target = target
        what = target["what"] if target else None
        seg = target["seg"] if target else {}
        busy = seg.get("in_use", "")
        pick = "Select a partition or free space in the list first."
        busy_why = f"It's {busy}. Click Unmount first; the disk the system runs from can only be changed from a live USB."
        content = inner(seg.get("content")) if what in ("partition", "whole", "lv") else None
        is_fs = bool(content and content.get("kind") == "filesystem")
        if content and content.get("kind") in ("lvm-pv", "raid-member"):
            group = (f"the volume group {content.get('vg')}" if content["kind"] == "lvm-pv"
                     else f"the RAID {short(content.get('raid', ''))}")
            busy = busy or "member"
            busy_why = f"It's part of {group}. Delete that first to reuse it."
        self._set(self.new_part, what == "free" and seg.get("possible", True),
                  pick if what != "free" else "No more partitions fit in this partition table.")
        can_format = what in ("partition", "lv") or (what == "whole" and not seg.get("pt"))
        if what == "partition" and seg.get("type") == "extended":
            can_format = False
        self._set(self.format, can_format and not busy, busy_why if busy else pick)
        self._set(self.mount, is_fs and content.get("type") != "swap" and not busy,
                  busy_why if busy else ("Format it first: there's no filesystem to mount." if what in ("partition", "whole", "lv") else pick))
        self._set(self.delete, what == "partition" and not busy, busy_why if busy else pick)
        m = mount_of(seg.get("content")) if what in ("partition", "whole", "lv") else None
        mounted = bool(m and m.get("active") and m.get("planned_active"))
        self._set(self.unmount, mounted and not m.get("system"),
                  ("It's part of the running system; it can't be unmounted here." if m and m.get("system")
                   else "It isn't mounted.") if what in ("partition", "whole", "lv") else pick)
        self.unmount.setText("Turn Off Swap" if m and m.get("path") == "swap" else "Unmount")
        if self.table:
            dev = getattr(self.page, "dev", {})
            dbusy = dev.get("in_use", "")
            kinds = [(inner(s.get("content")) or {}).get("kind") for s in dev.get("segments", [])] + \
                [(inner(dev.get("content")) or {}).get("kind")]
            member = any(k in ("lvm-pv", "raid-member") for k in kinds)
            self._set(self.table, not dbusy and not member,
                      f"This disk is {dbusy}. Its partition table can only be replaced from a live USB." if dbusy
                      else "Part of this disk belongs to a RAID array or volume group: delete that first.")

    def _new_partition(self):
        dev = self.page.dev
        seg = self.target["seg"]
        d = FormatDialog(self.window_, f"New Partition on {short(dev['name'])}", create=True, max_size=seg["size"],
                         usb=dev.get("transport") == "USB")
        if d.exec():
            args = d.result_args()
            args.update(disk=dev["name"], start=seg["start"])
            self.window_.request_change("create_partition", args)

    def _format(self):
        seg = self.target["seg"]
        name = seg["name"]
        has_data = bool(seg.get("content")) and not (inner(seg.get("content")) or {}).get("new")
        usb = getattr(self.page, "dev", {}).get("transport") == "USB"
        d = FormatDialog(self.window_, f"Format {short(name)}", create=False, erases=has_data, usb=usb)
        if d.exec():
            args = d.result_args()
            args["name"] = name
            self.window_.request_change("format", args)

    def _mount(self):
        seg = self.target["seg"]
        current = (mount_of(seg.get("content")) or {}).get("path", "")
        d = MountDialog(self.window_, short(seg["name"]), current)
        if d.exec():
            self.window_.request_change("set_mount", {"name": seg["name"], "mount": d.path()})

    def _unmount(self):
        self.window_.request_change("unmount", {"name": self.target["seg"]["name"]})

    def _delete(self):
        seg = self.target["seg"]
        self.window_.request_change("delete_partition", {"name": seg["name"]})

    def _new_table(self):
        dev = self.page.dev
        d = TableDialog(self.window_, dev)
        if d.exec():
            self.window_.request_change("new_partition_table", {"disk": dev["name"], "type": d.kind()})


def warning_label(text):
    w = QLabel(text)
    w.setWordWrap(True)
    w.setTextFormat(Qt.TextFormat.RichText)
    w.setStyleSheet("QLabel { color: #da4453; }")
    return w


class ContentFields(QWidget):
    """Filesystem, label, mount point and optional LUKS2 encryption, shared by several dialogs."""

    def __init__(self, usb=False, none_text=None):
        super().__init__()
        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)
        self.form = form
        self.fs = QComboBox()
        for key, name, _ in FILESYSTEMS:
            self.fs.addItem(name, key)
        if none_text:
            self.fs.addItem(none_text, "")
        # USB drives: exFAT works on every computer; internal disks: ext4
        self.fs.setCurrentIndex(self.fs.findData("exfat" if usb else "ext4"))
        self.fs.currentIndexChanged.connect(self._changed)
        form.addRow("Filesystem:", self.fs)
        self.fs_hint = self._hint("")
        form.addRow("", self.fs_hint)
        self.label = QLineEdit()
        self.label.setPlaceholderText("Optional, e.g. Backup")
        form.addRow("Label:", self.label)
        self.mount = QComboBox()
        self.mount.setEditable(True)
        self.mount.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.mount.addItems(["", "/data", "/mnt/backup", "/mnt/storage"])
        self.mount.lineEdit().setPlaceholderText("Not mounted at startup")
        form.addRow("Mount point:", self.mount)
        form.addRow("", self._hint("Mounted there at every startup (saved in /etc/fstab).\n"
                                   "Leave empty to open it from Dolphin when needed."))
        self.encrypt = QCheckBox("Encrypt (LUKS2)")
        form.addRow("Encryption:", self.encrypt)
        self.pw1 = QLineEdit()
        self.pw1.setEchoMode(QLineEdit.EchoMode.Password)
        self.pw1.setPlaceholderText("At least 8 characters")
        self.pw2 = QLineEdit()
        self.pw2.setEchoMode(QLineEdit.EchoMode.Password)
        self.pw2.setPlaceholderText("Type it again")
        form.addRow("Password:", self.pw1)
        form.addRow("", self.pw2)
        self.enc_hint = self._hint("")
        form.addRow("", self.enc_hint)
        self.encrypt.toggled.connect(self._changed)
        self.mount.currentTextChanged.connect(self._changed)
        self._changed()

    @staticmethod
    def _hint(text):
        h = QLabel(text)                 # short lines with explicit breaks: wrapped labels in forms overlap
        h.setWordWrap(False)
        h.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        return h

    def _changed(self, *_):
        key = self.fs.currentData()
        self.fs_hint.setText(next((h for k, _, h in FILESYSTEMS if k == key),
                                  "Nothing on it yet; you can use it later."))
        swap, none = key == "swap", key == ""
        self.mount.setEnabled(not swap and not none)
        self.label.setEnabled(not none)
        self.encrypt.setEnabled(not none)
        on = self.encrypt.isChecked() and not none
        for w in (self.pw1, self.pw2, self.enc_hint):
            w.setVisible(on)
        if self.isVisible():
            QTimer.singleShot(0, self.window().adjustSize)
        if on:
            self.enc_hint.setText(
                "Without the password nobody can read the data, not even you: keep it safe.\n"
                + ("You'll be asked for it at every startup." if self.mount.currentText().strip() and not swap
                   else "Dolphin asks for it when you open the drive."))

    def problem(self):
        if self.encrypt.isChecked() and self.encrypt.isEnabled():
            if len(self.pw1.text()) < 8:
                return "The password must be at least 8 characters."
            if self.pw1.text() != self.pw2.text():
                return "The two passwords are different."
        return ""

    def args(self):
        out = {"fs": self.fs.currentData(),
               "label": self.label.text().strip() if self.label.isEnabled() else "",
               "mount": self.mount.currentText().strip() if self.mount.isEnabled() else ""}
        if self.encrypt.isChecked() and self.encrypt.isEnabled():
            out["password"] = self.pw1.text()
        return out


class SizeField(QWidget):
    def __init__(self, max_size, all_text="Use all free space"):
        super().__init__()
        self.max_size = max_size
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.size = QDoubleSpinBox()
        self.size.setDecimals(2)
        self.unit = QComboBox()
        for name, _ in UNITS:
            self.unit.addItem(name)
        self.unit.setCurrentText("GiB" if max_size >= 2**30 else "MiB")
        row.addWidget(self.size, 1)
        row.addWidget(self.unit)
        lay.addLayout(row)
        self.all = QCheckBox(f"{all_text} ({human_size(max_size)})")
        self.all.setChecked(True)
        lay.addWidget(self.all)
        self.unit.currentIndexChanged.connect(self._unit_changed)
        self.all.toggled.connect(lambda on: (self.size.setEnabled(not on), self.unit.setEnabled(not on)))
        self._unit_changed()
        self.size.setValue(self.size.maximum())
        self.size.setEnabled(False)
        self.unit.setEnabled(False)

    def _unit_changed(self):
        factor = dict(UNITS)[self.unit.currentText()]
        self.size.setMaximum(self.max_size / factor)
        self.size.setMinimum(min(1.0, self.max_size / factor))

    def value(self):
        return 0 if self.all.isChecked() else int(self.size.value() * dict(UNITS)[self.unit.currentText()])


class PlanDialog(QDialog):
    """Base for the 'Plan It' dialogs: checks fields before closing."""

    def finish_layout(self, lay, warning=""):
        if warning:
            lay.addWidget(warning_label(warning))
        note = QLabel("This is only planned: nothing is written until you click <b>Apply Changes</b>.")
        note.setWordWrap(True)
        lay.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Plan It")
        buttons.accepted.connect(self._ok)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.setMinimumWidth(480)

    def problem(self):
        return ""

    def _ok(self):
        p = self.problem()
        if p:
            QMessageBox.warning(self, self.windowTitle(), p)
            return
        self.accept()


class FormatDialog(PlanDialog):
    """New partition or logical volume (with size, and a name for volumes), or format an existing one."""

    def __init__(self, parent, title, create, max_size=0, erases=False, usb=False, name_label=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.create = create
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.name = None
        if name_label:
            self.name = QLineEdit()
            self.name.setPlaceholderText("e.g. media")
            form.addRow(name_label, self.name)
        if create:
            self.size = SizeField(max_size)
            form.addRow("Size:", self.size)
        lay.addLayout(form)
        self.content = ContentFields(usb, "Leave unformatted" if create else None)
        lay.addWidget(self.content)
        self.finish_layout(lay, "<b>Formatting erases everything on it.</b>" if erases else "")

    def problem(self):
        if self.name is not None and not re.fullmatch(r"[A-Za-z0-9_.+-]+", self.name.text().strip()):
            return "Give the volume a name: letters, digits, '_', '-', '.' or '+'."
        return self.content.problem()

    def result_args(self):
        args = self.content.args()
        if self.create:
            args["size"] = self.size.value()
        if self.name is not None:
            args["name"] = self.name.text().strip()
        return args


RAID_LEVELS = [
    ("raid1", "RAID 1 (mirror)", 2, "Every device holds the same data: any one can fail. Space: the smallest device."),
    ("raid5", "RAID 5", 3, "One device can fail. Space: all devices but one."),
    ("raid6", "RAID 6", 4, "Any two devices can fail. Space: all devices but two."),
    ("raid10", "RAID 10", 2, "Mirrored and striped: fast, survives one failure per mirror pair. Space: half."),
    ("raid0", "RAID 0 (stripe)", 2, "Fast, but if any one device fails, everything is lost. Space: all devices."),
]


def raid_capacity(level, sizes):
    if not sizes:
        return 0
    n, small = len(sizes), min(sizes)
    return {"raid0": n * small, "raid1": small, "raid5": (n - 1) * small,
            "raid6": (n - 2) * small, "raid10": n * small // 2}.get(level, 0) if n else 0


def member_candidates(layout, include_raid=False):
    """Devices that can become RAID or LVM members: (name, size, text, erases)."""
    out = []
    for d in layout["devices"]:
        if d["kind"] == "raid":
            if include_raid and not d["in_use"] and not d["segments"] and not d["content"]:
                out.append((d["name"], d["size"], f"{disk_title(d)} (empty)", False))
            continue
        busy_inside = any((s.get("content") or {}).get("kind") in ("raid-member", "lvm-pv")
                          for s in d["segments"]) or (d["content"] or {}).get("kind") in ("raid-member", "lvm-pv")
        if not d["in_use"] and not d.get("read_only") and not busy_inside:
            parts = [s for s in d["segments"] if s["kind"] == "partition"]
            what = "empty" if not parts and not d["content"] else \
                (f"erases {len(parts)} partition{'s' if len(parts) != 1 else ''}" if parts else "erases it")
            out.append((d["name"], d["size"], f"{disk_title(d)}, whole disk ({what})", bool(parts or d["content"])))
        for s in d["segments"]:
            if s["kind"] != "partition" or s.get("type") == "extended" or s.get("in_use"):
                continue
            c = s.get("content")
            if (c or {}).get("kind") in ("raid-member", "lvm-pv"):
                continue
            out.append((s["name"], s["size"], f"partition on {short(d['name'])}" +
                        (f" ({content_text(c)}, erases it)" if c else " (empty)"), bool(c)))
    return out


class DeviceChecklist(QTreeWidget):
    changed = pyqtSignal()

    def __init__(self, candidates):
        super().__init__()
        self.setHeaderLabels(["Device", "Size", ""])
        self.setRootIsDecorated(False)
        self.setAlternatingRowColors(True)
        for name, size, text, erases in candidates:
            row = QTreeWidgetItem(self, [short(name), human_size(size), text])
            row.setCheckState(0, Qt.CheckState.Unchecked)
            row.setData(0, Qt.ItemDataRole.UserRole, (name, size, erases))
            if erases:
                row.setForeground(2, QColor("#da4453"))
        for i in range(2):
            self.resizeColumnToContents(i)
        self.itemChanged.connect(lambda *_: self.changed.emit())
        self.setMinimumHeight(150)

    def chosen(self):
        out = []
        for i in range(self.topLevelItemCount()):
            row = self.topLevelItem(i)
            if row.checkState(0) == Qt.CheckState.Checked:
                out.append(row.data(0, Qt.ItemDataRole.UserRole))
        return out


class RaidDialog(PlanDialog):
    def __init__(self, parent, layout):
        super().__init__(parent)
        self.setWindowTitle("New RAID Array")
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.level = QComboBox()
        for key, name, _, _ in RAID_LEVELS:
            self.level.addItem(name, key)
        form.addRow("Level:", self.level)
        self.level_hint = QLabel()
        self.level_hint.setWordWrap(True)
        self.level_hint.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        form.addRow("", self.level_hint)
        lay.addLayout(form)
        lay.addWidget(section("Devices"))
        self.devices = DeviceChecklist(member_candidates(layout))
        lay.addWidget(self.devices, 1)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        lay.addWidget(self.summary)
        lay.addWidget(section("On the new array"))
        self.content = ContentFields(False, "Nothing yet (e.g. to use it for LVM)")
        lay.addWidget(self.content)
        self.level.currentIndexChanged.connect(self._update)
        self.devices.changed.connect(self._update)
        self.finish_layout(lay)
        self.setMinimumWidth(640)
        self._update()

    def _level(self):
        return next(x for x in RAID_LEVELS if x[0] == self.level.currentData())

    def _update(self):
        key, _, need, hint = self._level()
        self.level_hint.setText(hint + f" Needs at least {need} devices.")
        chosen = self.devices.chosen()
        sizes = [c[1] for c in chosen]
        text = f"{len(chosen)} device{'s' if len(chosen) != 1 else ''} chosen"
        if chosen:
            text += f" · usable space about {human_size(raid_capacity(key, sizes))}"
            if max(sizes) > min(sizes) * 1.05:
                text += f" · each device only uses {human_size(min(sizes))}, the size of the smallest"
        if any(c[2] for c in chosen):
            text += " · <span style='color:#da4453'>erases what's on the red devices</span>"
        self.summary.setText(text)

    def problem(self):
        key, name, need, _ = self._level()
        if len(self.devices.chosen()) < need:
            return f"{name} needs at least {need} devices."
        return self.content.problem()

    def result_args(self):
        args = self.content.args()
        args.update(level=self.level.currentData(), devices=[c[0] for c in self.devices.chosen()])
        return args


class AddDriveDialog(PlanDialog):
    def __init__(self, parent, md, layout, degraded):
        super().__init__(parent)
        self.md = md
        self.setWindowTitle(f"Add a Drive to {disk_title(md)}")
        lay = QVBoxLayout(self)
        smallest = min((m["size"] for m in md.get("member_roles", [])), default=0)
        if degraded:
            text = ("<b>This array is degraded.</b> The drive you add is used to rebuild it right away; "
                    "the array is protected again when the rebuild finishes.")
        else:
            text = ("This array is healthy. A drive added now becomes a <b>hot spare</b>: it waits, and the array "
                    "rebuilds onto it automatically the moment a drive fails.")
        intro = QLabel(text)
        intro.setWordWrap(True)
        lay.addWidget(intro)
        hint = QLabel(f"The drive must be at least {human_size(smallest)}, the size of the array's drives.")
        hint.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        lay.addWidget(hint)
        members = {m["name"] for m in md.get("member_roles", [])}
        cands = [c for c in member_candidates(layout) if c[0] not in members and c[1] >= smallest]
        self.list = QTreeWidget()
        self.list.setHeaderLabels(["Drive", "Size", ""])
        self.list.setRootIsDecorated(False)
        self.list.setAlternatingRowColors(True)
        for name, size, text, erases in cands:
            r = QTreeWidgetItem(self.list, [short(name), human_size(size), text])
            r.setData(0, Qt.ItemDataRole.UserRole, name)
            if erases:
                r.setForeground(2, QColor("#da4453"))
        for i in range(2):
            self.list.resizeColumnToContents(i)
        self.list.setMinimumHeight(150)
        lay.addWidget(self.list, 1)
        if not cands:
            lay.addWidget(warning_label("No free drive is large enough. Plug one in and click Rescan."))
        self.degraded = degraded
        self.finish_layout(lay)
        self.setMinimumWidth(600)

    def problem(self):
        return "" if self.list.selectedItems() else "Choose a drive."

    def result_args(self):
        name = self.list.selectedItems()[0].data(0, Qt.ItemDataRole.UserRole)
        return {"raid": self.md["name"], "device": name, "spare": not self.degraded}


class ReplaceDriveDialog(PlanDialog):
    def __init__(self, parent, md, old, layout):
        super().__init__(parent)
        self.md, self.old = md, old
        self.setWindowTitle(f"Replace {short(old['name'])} in {disk_title(md)}")
        lay = QVBoxLayout(self)
        intro = QLabel(f"Choose the drive that takes over from <b>{short(old['name'])}</b>. Its data is copied "
                       f"onto the new drive while {short(old['name'])} keeps working, so the array stays "
                       "protected the whole time.")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        after = QLabel(f"When the copy finishes, {short(old['name'])} shows as replaced: select it and click "
                       "Remove Drive, apply, and then unplug it.")
        after.setWordWrap(True)
        after.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        lay.addWidget(after)
        hint = QLabel(f"The new drive must be at least {human_size(old['size'])}.")
        hint.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        lay.addWidget(hint)
        members = {m["name"] for m in md.get("member_roles", [])}
        cands = [(m["name"], m["size"], "hot spare of this array (already in it)", False)
                 for m in md.get("member_roles", []) if m["role"] == "spare" and not m["new"]
                 and m["size"] >= old["size"]]
        cands += [c for c in member_candidates(layout) if c[0] not in members and c[1] >= old["size"]]
        self.list = QTreeWidget()
        self.list.setHeaderLabels(["Drive", "Size", ""])
        self.list.setRootIsDecorated(False)
        self.list.setAlternatingRowColors(True)
        for name, size, text, erases in cands:
            r = QTreeWidgetItem(self.list, [short(name), human_size(size), text])
            r.setData(0, Qt.ItemDataRole.UserRole, name)
            if erases:
                r.setForeground(2, QColor("#da4453"))
        for i in range(2):
            self.list.resizeColumnToContents(i)
        self.list.setMinimumHeight(150)
        lay.addWidget(self.list, 1)
        if not cands:
            lay.addWidget(warning_label("No free drive is large enough. Plug one in and click Rescan."))
        self.finish_layout(lay)
        self.setMinimumWidth(600)

    def problem(self):
        return "" if self.list.selectedItems() else "Choose the new drive."

    def result_args(self):
        name = self.list.selectedItems()[0].data(0, Qt.ItemDataRole.UserRole)
        return {"raid": self.md["name"], "old": self.old["name"], "new": name}


class VgDialog(PlanDialog):
    def __init__(self, parent, layout):
        super().__init__(parent)
        self.setWindowTitle("New LVM Volume Group")
        self.resize(620, 480)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.name = QLineEdit()
        self.name.setPlaceholderText("e.g. data")
        form.addRow("Name:", self.name)
        lay.addLayout(form)
        hint = QLabel("A volume group pools devices into one space; then you create volumes in it, "
                      "and can grow them later.")
        hint.setWordWrap(True)
        hint.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        lay.addWidget(hint)
        lay.addWidget(section("Devices"))
        self.devices = DeviceChecklist(member_candidates(layout, include_raid=True))
        lay.addWidget(self.devices, 1)
        self.finish_layout(lay)

    def problem(self):
        if not re.fullmatch(r"[A-Za-z0-9_.+-]+", self.name.text().strip()):
            return "Give the volume group a name: letters, digits, '_', '-', '.' or '+'."
        if not self.devices.chosen():
            return "Choose at least one device."
        return ""

    def result_args(self):
        return {"name": self.name.text().strip(), "devices": [c[0] for c in self.devices.chosen()]}


class MountDialog(QDialog):
    def __init__(self, parent, name, current):
        super().__init__(parent)
        self.setWindowTitle(f"Mount Point for {name}")
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.edit = QComboBox()
        self.edit.setEditable(True)
        self.edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.edit.addItems([current] + [p for p in ("/data", "/mnt/backup", "/mnt/storage") if p != current])
        self.edit.lineEdit().setPlaceholderText("Not mounted at startup")
        form.addRow("Mount point:", self.edit)
        lay.addLayout(form)
        hint = QLabel("Leave empty to stop mounting it at startup. The files on it aren't changed.")
        hint.setWordWrap(True)
        hint.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        lay.addWidget(hint)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Plan It")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.setMinimumWidth(420)

    def path(self):
        return self.edit.currentText().strip()


class TableDialog(QDialog):
    def __init__(self, parent, dev):
        super().__init__(parent)
        self.setWindowTitle(f"New Partition Table on {short(dev['name'])}")
        lay = QVBoxLayout(self)
        self.gpt = QRadioButton("GPT (recommended)")
        self.gpt.setChecked(True)
        self.msdos = QRadioButton("MS-DOS (MBR): only for very old computers; disks up to 2 TiB, 4 primary partitions")
        lay.addWidget(self.gpt)
        lay.addWidget(self.msdos)
        if dev["size"] > 2 * 2**40:
            self.msdos.setEnabled(False)
        if dev["segments"] or dev["content"]:
            lay.addWidget(warning_label(f"<b>This erases everything on {short(dev['name'])}</b> "
                                        f"({disk_title(dev)}, {human_size(dev['size'])}): all partitions and files."))
        note = QLabel("This is only planned: nothing is written until you click <b>Apply Changes</b>.")
        note.setWordWrap(True)
        lay.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Plan It")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    def kind(self):
        return "gpt" if self.gpt.isChecked() else "msdos"


def is_destructive(action):
    a = action.lower()
    return a.startswith("delete") or a.startswith("create gpt") or a.startswith("create ms-dos") \
        or a.startswith("create msdos") or "wipe" in a


class ApplyDialog(QDialog):
    """The full list of steps libstorage-ng will run; erasing steps need a tick to continue."""

    def __init__(self, parent, actions, preview):
        super().__init__(parent)
        self.setWindowTitle("Apply Changes")
        self.resize(640, 460)
        lay = QVBoxLayout(self)
        n = len(actions)
        lay.addWidget(heading(f"Apply {n} step{'s' if n != 1 else ''} to your disks?"))
        steps = QTreeWidget()
        steps.setHeaderHidden(True)
        steps.setRootIsDecorated(False)
        steps.setAlternatingRowColors(True)
        danger = False
        for i, a in enumerate(actions, 1):
            row = QTreeWidgetItem(steps, [f"{i}.  {a}"])
            if is_destructive(a):
                danger = True
                row.setForeground(0, QColor("#da4453"))
                row.setIcon(0, QIcon.fromTheme("dialog-warning"))
        lay.addWidget(steps, 1)
        self.ok = QPushButton(QIcon.fromTheme("dialog-ok-apply"), "Apply")
        self.ok.clicked.connect(self.accept)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        if danger:
            lay.addWidget(warning_label("<b>Red steps erase data.</b> Files on those partitions can't be recovered "
                                        "afterwards. Make sure you have a backup."))
            self.tick = QCheckBox("I understand that the data in the red steps will be erased")
            self.tick.toggled.connect(self.ok.setEnabled)
            lay.addWidget(self.tick)
            self.ok.setEnabled(False)
        if preview:
            lay.addWidget(warning_label("Preview: this is a saved disk layout, so these steps can't be applied."))
            self.ok.setEnabled(False)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(cancel)
        row.addWidget(self.ok)
        lay.addLayout(row)
        cancel.setDefault(True)


class ProgressDialog(QDialog):
    """Shows each step while changes are written; can't be closed until they're done."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Applying Changes")
        self.resize(600, 380)
        self.done_ = False
        lay = QVBoxLayout(self)
        self.title = QLabel("<b>Applying changes… don't turn off the computer or unplug any disk.</b>")
        self.title.setWordWrap(True)
        lay.addWidget(self.title)
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        lay.addWidget(self.bar)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        lay.addWidget(self.log, 1)
        self.close_button = QPushButton("Close")
        self.close_button.setEnabled(False)
        self.close_button.clicked.connect(self.accept)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.close_button)
        lay.addLayout(row)

    def add(self, text):
        self.log.appendPlainText(text)

    def finish(self, ok, message):
        self.done_ = True
        self.bar.setRange(0, 1)
        self.bar.setValue(1)
        if ok:
            self.title.setText("<b style='color:#27ae60'>✔ All changes were applied.</b>")
        else:
            self.title.setText("<b style='color:#da4453'>⚠ Applying stopped with an error.</b> "
                               "The steps before it were done; the list now shows your disks as they are.")
            if message:
                self.add("\nError: " + message)
        self.close_button.setEnabled(True)

    def reject(self):
        if self.done_:
            super().reject()

    def closeEvent(self, event):
        if self.done_:
            super().closeEvent(event)
        else:
            event.ignore()


# ---------------------------------------------------------------- helper process


class Helper(QProcess):
    """The root helper, started once; JSON lines in and out."""

    replied = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, devicegraph=None):
        super().__init__()
        self.devicegraph = devicegraph
        self.buffer = b""
        self.ready = False
        self.queue = []
        self.readyReadStandardOutput.connect(self._read)
        self.finished.connect(self._finished)
        self.errorOccurred.connect(lambda e: self.failed.emit("start") if e == QProcess.ProcessError.FailedToStart else None)

    def launch(self):
        self.buffer = b""
        self.ready = False
        helper = helper_path()
        if self.devicegraph:
            self.start(sys.executable, [helper, "--devicegraph", self.devicegraph])
        else:
            self.start("pkexec", [helper])

    def send(self, req):
        if self.ready:
            self.write((json.dumps(req) + "\n").encode())
        else:
            self.queue.append(req)

    def _read(self):
        self.buffer += bytes(self.readAllStandardOutput())
        while b"\n" in self.buffer:
            line, self.buffer = self.buffer.split(b"\n", 1)
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if "hello" in msg:
                self.ready = True
                for req in self.queue:
                    self.write((json.dumps(req) + "\n").encode())
                self.queue = []
                continue
            self.replied.emit(msg)

    def _finished(self, code, _status):
        if not self.ready:
            # pkexec: 126 = authorisation refused/cancelled, 127 = not authorised
            self.failed.emit("auth" if code in (126, 127) else f"exit {code}")
        self.ready = False

    def stop(self):
        if self.state() != QProcess.ProcessState.NotRunning:
            if self.ready:
                self.write(b'{"cmd": "quit"}\n')
                self.closeWriteChannel()
            if not self.waitForFinished(3000):
                self.kill()


# ---------------------------------------------------------------- window


class Window(QMainWindow):
    def __init__(self, devicegraph=None):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QIcon.fromTheme("chameleon-partitioner", QIcon.fromTheme("partitionmanager")))
        self.resize(1180, 760)
        self.layout_data = None
        self.health = {}
        self.pages = {}
        self.current_key = None
        self.pending_select = os.environ.get("CHAMELEON_PARTITIONER_SELECT")
        self.ops = []
        self.actions = []
        self.progress = None

        tb = QToolBar("Main")
        tb.setMovable(False)
        tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.addToolBar(tb)
        self.rescan_action = QAction(QIcon.fromTheme("view-refresh"), "Rescan", self)
        self.rescan_action.setShortcut("F5")
        self.rescan_action.triggered.connect(self.rescan)
        tb.addAction(self.rescan_action)
        tb.addSeparator()
        self.undo_action = QAction(QIcon.fromTheme("edit-undo"), "Undo", self)
        self.undo_action.setShortcut("Ctrl+Z")
        self.undo_action.setToolTip("Undo the last planned change")
        self.undo_action.triggered.connect(lambda: self.helper.send({"cmd": "undo"}))
        tb.addAction(self.undo_action)
        self.discard_action = QAction(QIcon.fromTheme("edit-clear-history"), "Discard All", self)
        self.discard_action.setToolTip("Forget all planned changes")
        self.discard_action.triggered.connect(self.discard)
        tb.addAction(self.discard_action)
        new_menu = QMenu(self)
        new_menu.addAction(QIcon.fromTheme("drive-multidisk"), "RAID Array…", self.new_raid)
        new_menu.addAction(QIcon.fromTheme("drive-multipartition"), "LVM Volume Group…", self.new_vg)
        self.new_button = QToolButton()
        self.new_button.setIcon(QIcon.fromTheme("list-add"))
        self.new_button.setText("New")
        self.new_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.new_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.new_button.setMenu(new_menu)
        tb.insertWidget(self.undo_action, self.new_button)
        tb.insertSeparator(self.undo_action)
        self.apply_button = QPushButton(QIcon.fromTheme("dialog-ok-apply"), "Apply Changes")
        self.apply_button.clicked.connect(self.apply)
        tb.addWidget(self.apply_button)
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        tb.addWidget(spacer)
        about = QAction(QIcon.fromTheme("help-about"), "About", self)
        about.triggered.connect(self.about)
        tb.addAction(about)

        self.sidebar = QTreeWidget()
        self.sidebar.setHeaderHidden(True)
        self.sidebar.setRootIsDecorated(False)
        self.sidebar.setIndentation(0)
        self.sidebar.setIconSize(QSize(22, 22))
        self.sidebar.setMinimumWidth(240)
        self.sidebar.setFrameShape(QFrame.Shape.NoFrame)
        self.sidebar.currentItemChanged.connect(self._sidebar_changed)
        self.sidebar.setItemDelegate(SidebarDelegate(self.sidebar))

        self.warning_bar = QLabel()
        self.warning_bar.setWordWrap(True)
        self.warning_bar.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.warning_bar.setContentsMargins(12, 8, 12, 8)
        self.warning_bar.setStyleSheet("QLabel { background: rgba(246, 116, 0, 0.16); "
                                       "border: 1px solid rgba(246, 116, 0, 0.55); border-radius: 4px; }")
        self.warning_bar.hide()
        self.content = QStackedWidget()
        self.message = MessagePage()
        self.message.retry.connect(self.start_helper)
        self.content.addWidget(self.message)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(8, 8, 8, 0)
        rl.setSpacing(4)
        rl.addWidget(self.warning_bar)
        rl.addWidget(self.content, 1)
        self.plan_box = QLabel()
        self.plan_box.setWordWrap(True)
        self.plan_box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.plan_box.setContentsMargins(12, 8, 12, 8)
        self.plan_box.setStyleSheet("QLabel { background: rgba(61, 174, 233, 0.14); "
                                    "border: 1px solid rgba(61, 174, 233, 0.55); border-radius: 4px; }")
        self.plan_box.hide()
        rl.addWidget(self.plan_box)
        split = QSplitter()
        split.addWidget(self.sidebar)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setSizes([270, 910])
        split.setChildrenCollapsible(False)
        self.stack = QStackedWidget()
        self.stack.addWidget(split)
        self.setCentralWidget(self.stack)

        self.status = QLabel()
        self.statusBar().addWidget(self.status, 1)
        self.helper = Helper(devicegraph)
        self.helper.replied.connect(self._reply)
        self.helper.failed.connect(self._helper_failed)
        self._update_plan()
        self.start_helper()

    # -- helper

    def start_helper(self):
        self.message.show_message("drive-harddisk", "Reading your disks…")
        self.content.setCurrentWidget(self.message)
        self.rescan_action.setEnabled(False)
        if self.helper.state() == QProcess.ProcessState.NotRunning:
            self.helper.launch()
        self.helper.send({"cmd": "probe", "again": True})

    def rescan(self):
        if self.ops and not self._ask_discard("Rescan"):
            return
        self.health = {}
        self.start_helper()

    def _ask_discard(self, what):
        r = QMessageBox.question(self, what, f"Forget the {len(self.ops)} planned change(s)?",
                                 QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                                 QMessageBox.StandardButton.Cancel)
        return r == QMessageBox.StandardButton.Discard

    # -- planned changes

    def request_change(self, op, args):
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        self.helper.send({"cmd": "change", "op": op, "args": args})

    def new_raid(self):
        if not self.layout_data:
            return
        d = RaidDialog(self, self.layout_data)
        if d.exec():
            self.request_change("create_raid", d.result_args())

    def new_vg(self):
        if not self.layout_data:
            return
        d = VgDialog(self, self.layout_data)
        if d.exec():
            self.request_change("create_vg", d.result_args())

    def discard(self):
        if self.ops and self._ask_discard("Discard All"):
            self.helper.send({"cmd": "discard"})

    def apply(self):
        if not self.ops:
            return
        d = ApplyDialog(self, self.actions, bool((self.layout_data or {}).get("preview")))
        if not d.exec():
            return
        self.progress = ProgressDialog(self)
        self.progress.setModal(True)
        self.progress.show()
        self.helper.send({"cmd": "commit", "confirm": True})

    def _update_plan(self):
        n = len(self.ops)
        self.undo_action.setEnabled(n > 0)
        self.discard_action.setEnabled(n > 0)
        self.apply_button.setEnabled(n > 0)
        self.apply_button.setText(f"Apply Changes ({n})" if n else "Apply Changes")
        if n:
            items = "".join(f"<li>{html.escape(o)}</li>" for o in self.ops)
            self.plan_box.setText(f"<b>Planned changes</b> — nothing is written until you click "
                                  f"<b>Apply Changes</b>.<ol style='margin:0'>{items}</ol>")
        self.plan_box.setVisible(n > 0)

    def _helper_failed(self, why):
        self.rescan_action.setEnabled(True)
        if why == "auth":
            text = ("<b>Chameleon Partitioner needs your administrator password to read the disks.</b>"
                    "<br>Nothing was read or changed.")
        elif why == "start":
            text = "<b>The disk helper couldn't be started.</b><br>Is pkexec (polkit) installed?"
        else:
            text = f"<b>The disk helper stopped unexpectedly</b> ({why})."
        self.message.show_message("dialog-password" if why == "auth" else "dialog-error", text, True)
        self.content.setCurrentWidget(self.message)

    def _reply(self, msg):
        cmd = msg.get("cmd")
        if cmd in ("change", "undo", "discard") and QApplication.overrideCursor():
            QApplication.restoreOverrideCursor()
        if cmd == "progress":
            if self.progress:
                self.progress.add(msg.get("text", ""))
            return
        if cmd == "commit":
            if "layout" in msg:
                self._plan_reply(msg)
            if self.progress:
                self.progress.finish(msg.get("ok"), msg.get("message", ""))
            elif not msg.get("ok"):
                QMessageBox.warning(self, "Apply Changes", msg.get("message") or msg.get("error", ""))
            self.health = {}
            self._check_all_health()
            return
        if not msg.get("ok"):
            if cmd in ("change", "undo", "discard"):
                QMessageBox.warning(self, "Can't plan this change", msg.get("message") or msg.get("error", ""))
                return
            if cmd == "probe":
                self.rescan_action.setEnabled(True)
                self.message.show_message("dialog-error", "<b>Your disks couldn't be read.</b><br>" +
                                          (msg.get("message") or msg.get("error", "")), True)
                self.content.setCurrentWidget(self.message)
            return
        if cmd == "probe":
            self.rescan_action.setEnabled(True)
            self._plan_reply(msg)
            if not self.health:
                self._check_all_health()
        elif cmd in ("change", "undo", "discard"):
            self._plan_reply(msg)
        elif cmd == "health":
            self.health[msg["disk"]] = msg["health"]
            item = self._sidebar_item(("disk", msg["disk"]))
            if item is not None:
                self._mark_health(item, msg["disk"])
            page = self.pages.get(("disk", msg["disk"]))
            if page:
                page.show_health(msg["health"])

    def _sidebar_item(self, key):
        for i in range(self.sidebar.topLevelItemCount()):
            it = self.sidebar.topLevelItem(i)
            if it.data(0, Qt.ItemDataRole.UserRole) == key:
                return it
        return None

    def _mark_health(self, item, name):
        """Red dot and tooltip for a drive with health problems; where it is, for the rest."""
        dev = self._find("disk", name) or {}
        h = self.health.get(name) or {}
        problem = h.get("status") == "problem"
        item.setData(0, HEALTH_ROLE, "problem" if problem else None)
        tip = place_tint(dev)[1]
        if problem:
            tip += "\n⚠ Drive health problems:\n" + "\n".join("• " + p for p in h.get("problems", []))
        item.setToolTip(0, tip)

    def _check_all_health(self):
        if not PREVIEW:
            self.helper.send({"cmd": "health_all"})

    def _plan_reply(self, msg):
        self.ops = msg.get("ops", [])
        self.actions = msg.get("actions", [])
        self._update_plan()
        page = self.pages.get(self.current_key)
        selected = None
        if page is not None and hasattr(page, "table") and page.table.currentItem():
            selected = page.table.currentItem().data(0, Qt.ItemDataRole.UserRole + 1)
        self.show_layout(msg["layout"])
        page = self.pages.get(self.current_key)
        if selected and page is not None and hasattr(page, "select_key"):
            page.select_key(selected)

    # -- layout

    def show_layout(self, layout):
        global PREVIEW
        PREVIEW = bool(layout.get("preview"))
        self.layout_data = layout
        keep = self.current_key
        for page in self.pages.values():
            self.content.removeWidget(page)
            page.deleteLater()
        self.pages = {}
        self.sidebar.blockSignals(True)
        self.sidebar.clear()
        disks = [d for d in layout["devices"] if d["kind"] != "raid"]
        groups = [
            ("In This Computer", [d for d in disks if not is_external(d)]),
            ("USB & External", [d for d in disks if is_external(d)]),
            ("RAID", [d for d in layout["devices"] if d["kind"] == "raid"]),
            ("LVM Volume Groups", layout["vgs"]),
            ("Btrfs", layout["btrfs"]),
        ]
        first = None
        for title, entries in groups:
            if not entries:
                continue
            g = QTreeWidgetItem(self.sidebar, [title.upper()])
            g.setFlags(Qt.ItemFlag.ItemIsEnabled)
            f = g.font(0)
            f.setBold(True)
            f.setPointSizeF(f.pointSizeF() * 0.85)
            g.setFont(0, f)
            g.setForeground(0, self.palette().color(QPalette.ColorRole.PlaceholderText))
            for e in entries:
                if title in ("In This Computer", "USB & External", "RAID"):
                    key = ("disk", e["name"])
                    extra = f" · {disk_kind_text(e)}" if e["model"] or e["kind"] == "raid" else ""
                    text = f"{disk_title(e)}\n{short(e['name'])} · {human_size(e['size'])}{extra}"
                    icon = disk_icon(e)
                elif title == "LVM Volume Groups":
                    key = ("vg", e["name"])
                    text = f"{e['name']}\n{len(e['lvs'])} volumes · {human_size(e['size'])}"
                    icon = "drive-multipartition"
                else:
                    key = ("btrfs", str(e["sid"]))
                    where = e["mount"]["path"] if e.get("mount") else ", ".join(short(d) for d in e["devices"])
                    text = f"{e['label'] or 'Btrfs'}\n{where} · {len(e['subvolumes'])} subvolumes"
                    icon = "drive-partition"
                it = QTreeWidgetItem(self.sidebar, [text])
                it.setIcon(0, QIcon.fromTheme(icon, QIcon.fromTheme("drive-harddisk")))
                it.setData(0, Qt.ItemDataRole.UserRole, key)
                it.setSizeHint(0, QSize(0, 46))
                tint = place_tint(e)[0] if key[0] == "disk" else None
                if tint is not None:
                    it.setBackground(0, tint)
                if key[0] == "disk" and e["kind"] == "disk":
                    self._mark_health(it, e["name"])
                if first is None:
                    first = it
                if key == keep or (self.pending_select and (e.get("name") == self.pending_select
                                                            or key[1] == self.pending_select)):
                    first = it
                    self.pending_select = None
        self.sidebar.blockSignals(False)
        warnings = layout.get("warnings") or []
        if warnings:
            items = "".join(f"<li>{html.escape(w)}</li>" for w in warnings[:6])
            more = f"<li>…and {len(warnings) - 6} more</li>" if len(warnings) > 6 else ""
            self.warning_bar.setText("<b>Some devices couldn't be read completely:</b>"
                                     f"<ul style='margin:0'>{items}{more}</ul>")
        self.warning_bar.setVisible(bool(warnings))
        n = len(layout["devices"])
        self.status.setText(("Preview: a saved disk layout, not this computer's disks. " if layout.get("preview") else "")
                            + f"{n} device{'s' if n != 1 else ''} · Changes are only planned until you click Apply Changes.")
        if first:
            self.sidebar.setCurrentItem(first)
            self._sidebar_changed(first, None)
        else:
            self.message.show_message("drive-harddisk", "No disks found.", True)
            self.content.setCurrentWidget(self.message)

    def _find(self, kind, name):
        L = self.layout_data or {}
        if kind == "disk" or kind == "raid":
            return next((d for d in L.get("devices", []) if d["name"] == name), None)
        if kind == "vg":
            return next((v for v in L.get("vgs", []) if v["name"] == name), None)
        if kind == "btrfs":
            return next((b for b in L.get("btrfs", []) if str(b["sid"]) == name), None)
        return None

    def _sidebar_changed(self, item, _prev):
        if item is None:
            return
        key = item.data(0, Qt.ItemDataRole.UserRole)
        if not key:
            return
        self.open_page(*key)

    def open_page(self, kind, name):
        if kind == "raid":
            kind = "disk"
        key = (kind, name)
        page = self.pages.get(key)
        if page is None:
            data = self._find(kind, name)
            if data is None:
                return
            if kind == "disk":
                page = DevicePage(data, self)
                if data["kind"] == "disk":
                    if name in self.health:
                        page.show_health(self.health[name])
                    else:
                        self.helper.send({"cmd": "health", "disk": name})
            elif kind == "vg":
                page = VgPage(data, self)
            else:
                page = BtrfsPage(data)
            page.navigate.connect(self.navigate)
            self.pages[key] = page
            self.content.addWidget(page)
        self.current_key = key
        self.content.setCurrentWidget(page)

    def navigate(self, kind, name):
        if kind == "raid":
            kind = "disk"
        it = self._sidebar_item((kind, name))
        if it:
            self.sidebar.setCurrentItem(it)

    def _sidebar_item(self, key):
        for i in range(self.sidebar.topLevelItemCount()):
            it = self.sidebar.topLevelItem(i)
            if it.data(0, Qt.ItemDataRole.UserRole) == key:
                return it
        return None

    def about(self):
        QMessageBox.about(self, f"About {APP_NAME}",
                          f"<h3>{APP_NAME} {VERSION}</h3>"
                          "<p>See your disks, partitions, LVM, RAID, encryption and Btrfs, and the health of your drives.</p>"
                          "<p>Uses libstorage-ng, the storage library YaST uses. Changes are only planned until you "
                          "click Apply Changes and confirm the list of steps.</p>"
                          "<p>Licence: GPL-2.0-only<br>"
                          "<a href='https://github.com/nhaas11/chameleon-partitioner'>github.com/nhaas11/chameleon-partitioner</a></p>"
                          "<p>Not an official openSUSE product.</p>")

    def closeEvent(self, event):
        if self.progress and not self.progress.done_:
            event.ignore()
            return
        if self.ops and not os.environ.get("CHAMELEON_PARTITIONER_QUIT_AFTER") and not self._ask_discard("Quit"):
            event.ignore()
            return
        self.helper.stop()
        super().closeEvent(event)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("chameleon-partitioner")
    app.setApplicationDisplayName(APP_NAME)
    app.setApplicationVersion(VERSION)
    app.setDesktopFileName("chameleon-partitioner")
    devicegraph = None
    args = sys.argv[1:]
    if "--devicegraph" in args:
        i = args.index("--devicegraph")
        devicegraph = os.path.abspath(args[i + 1])
    devicegraph = devicegraph or os.environ.get("CHAMELEON_PARTITIONER_DEVICEGRAPH")
    w = Window(devicegraph)
    w.show()
    shot = os.environ.get("CHAMELEON_PARTITIONER_SCREENSHOT")
    if shot:
        def grab():
            w.grab().save(shot)
        QTimer.singleShot(int(os.environ.get("CHAMELEON_PARTITIONER_SHOT_DELAY", "2500")), grab)
    quit_after = os.environ.get("CHAMELEON_PARTITIONER_QUIT_AFTER")
    if quit_after:
        QTimer.singleShot(int(quit_after), w.close)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
