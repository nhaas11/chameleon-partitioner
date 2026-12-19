#!/usr/bin/python3
# SPDX-License-Identifier: GPL-2.0-only
"""Chameleon Partitioner: see your disks, partitions, LVM, RAID, encryption and Btrfs.

The window runs as you. Disks are read and changed by chameleon-partitioner-helper,
which runs as root through pkexec and uses libstorage-ng, the storage library
YaST uses. Changes are planned first and written only after you confirm the
full list of steps.
"""

import json
import os
import re
import sys
import traceback

from PyQt6.QtCore import QObject, QProcess, Qt, QTimer, QUrl, pyqtProperty, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QIcon
from PyQt6.QtQml import QQmlApplicationEngine
from PyQt6 import QtQuick  # noqa: F401  (so the QML window is a QQuickWindow on this side, e.g. for grabWindow)
from PyQt6.QtWidgets import QApplication

VERSION = "0.2"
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


# Background tints that tell drives inside the computer from plugged-in ones (list on the left, disk page).
INTERNAL_TINT = (41, 128, 185)      # blue
EXTERNAL_TINT = (155, 89, 182)      # purple


def is_external(dev):
    """Plugged in from outside (USB, FireWire) rather than built into the computer."""
    return dev.get("kind") == "disk" and dev.get("transport") in ("USB", "SBP")


def place_tint(dev):
    """(RGB, words) for a disk, or (None, "") for anything else."""
    if dev.get("kind") != "disk":
        return None, ""
    if is_external(dev):
        return EXTERNAL_TINT, "USB · plugged in" if dev.get("transport") == "USB" else "External · plugged in"
    return INTERNAL_TINT, "Inside this computer"


def disk_icon(dev):
    if dev["kind"] == "raid":
        return "drive-multidisk"
    if dev.get("transport") == "USB":
        return "drive-removable-media-usb"
    if dev.get("rotational"):
        return "drive-harddisk"
    return "drive-harddisk-solidstate"


# ---------------------------------------------------------------- what the window shows
#
# The window (qml/Main.qml) draws what these functions describe: plain dicts and lists, so
# they can be tested without a window. Each page has a bar ("segments"), a table ("rows",
# flattened with a depth), and for each row what can be done with it ("actions").


DEVICE_COLUMNS = ["Device", "Size", "Type", "Contents", "Label", "Mount Point", "Used"]
LV_COLUMNS = ["Logical Volume", "Size", "Type", "Contents", "Label", "Mount Point", "Used"]
SUBVOLUME_COLUMNS = ["Subvolume", "ID", "Mount Point", "Notes"]
SNAPSHOT_COLUMNS = ["Snapshot", "ID", "Mount Point", "Notes"]
MEMBER_COLUMNS = ["Drive", "Size", "Role"]

PICK = "Select a partition or free space in the list first."


def link_of(content):
    """Where double-clicking a row with this content goes: [kind, name], or []."""
    c = inner(content)
    if not c:
        return []
    if c["kind"] == "lvm-pv" and c.get("vg"):
        return ["vg", c["vg"]]
    if c["kind"] == "raid-member":
        return ["disk", c["raid"]]
    if c["kind"] == "filesystem" and c["type"] == "btrfs":
        return ["btrfs", str(c.get("btrfs"))]
    return []


def row(key, cells, depth=0, colour="", dashed=False, dim=False, bold=False, link=None, own=True):
    return {"key": key, "cells": cells, "depth": depth, "colour": colour or "", "dashed": dashed, "dim": dim,
            "bold": bold, "link": link or [], "own": own, "colours": [""] * len(cells)}


def content_rows(rows, owner, content, depth):
    """Nested rows under a partition for encryption and what's inside it."""
    if not content or content["kind"] != "encryption":
        return
    inside = content.get("content")
    m = mount_of(inside)
    link = []
    if inside and inside["kind"] == "lvm-pv":
        link = ["vg", inside.get("vg", "")]
    elif inside and inside["kind"] == "filesystem" and inside["type"] == "btrfs":
        link = ["btrfs", str(inside.get("btrfs"))]
    rows.append(row(owner, [short(content["name"]), "",
                            "Encrypted volume" + (" (open)" if content.get("active") else " (locked)"),
                            content_text(inside) or "Nothing inside yet",
                            "", m["path"] if m else "", usage_text(m)],
                    depth=depth, colour=content_colour(inside) if inside else "", dashed=not inside, link=link,
                    own=False))
    if inside:
        content_rows(rows, owner, inside, depth + 1)


def target_actions(target):
    """What the row buttons can do with the selected row: {button: {"ok", "why"}}, and the Unmount text."""
    what = target["what"] if target else None
    seg = target["seg"] if target else {}
    busy = seg.get("in_use", "")
    busy_why = f"It's {busy}. Click Unmount first; the disk the system runs from can only be changed from a live USB."
    content = inner(seg.get("content")) if what in ("partition", "whole", "lv") else None
    is_fs = bool(content and content.get("kind") == "filesystem")
    if content and content.get("kind") in ("lvm-pv", "raid-member"):
        group = (f"the volume group {content.get('vg')}" if content["kind"] == "lvm-pv"
                 else f"the RAID {short(content.get('raid', ''))}")
        busy = busy or "member"
        busy_why = f"It's part of {group}. Delete that first to reuse it."
    out = {}

    def put(name, ok, why):
        out[name] = {"ok": bool(ok), "why": "" if ok else why}

    put("newPartition", what == "free" and seg.get("possible", True),
        PICK if what != "free" else "No more partitions fit in this partition table.")
    can_format = what in ("partition", "lv") or (what == "whole" and not seg.get("pt"))
    if what == "partition" and seg.get("type") == "extended":
        can_format = False
    put("format", can_format and not busy, busy_why if busy else PICK)
    put("mount", is_fs and content.get("type") != "swap" and not busy,
        busy_why if busy else ("Format it first: there's no filesystem to mount."
                               if what in ("partition", "whole", "lv") else PICK))
    put("delete", what == "partition" and not busy, busy_why if busy else PICK)
    m = mount_of(seg.get("content")) if what in ("partition", "whole", "lv") else None
    mounted = bool(m and m.get("active") and m.get("planned_active"))
    put("unmount", mounted and not m.get("system"),
        ("It's part of the running system; it can't be unmounted here." if m and m.get("system")
         else "It isn't mounted.") if what in ("partition", "whole", "lv") else PICK)
    lv_busy = seg.get("in_use") if what == "lv" else ""
    put("deleteVolume", what == "lv" and not lv_busy,
        f"It's {lv_busy}. Click Unmount first." if lv_busy else "Select a volume in the list first.")
    out["unmountText"] = "Turn Off Swap" if m and m.get("path") == "swap" else "Unmount"
    return out


def table_action(dev):
    """Can the disk get a new partition table?"""
    busy = dev.get("in_use", "")
    kinds = [(inner(s.get("content")) or {}).get("kind") for s in dev.get("segments", [])] + \
        [(inner(dev.get("content")) or {}).get("kind")]
    member = any(k in ("lvm-pv", "raid-member") for k in kinds)
    ok = not busy and not member
    return {"ok": ok, "why": "" if ok else (
        f"This disk is {busy}. Its partition table can only be replaced from a live USB." if busy
        else "Part of this disk belongs to a RAID array or volume group: delete that first.")}


def health_section(h):
    """The Drive Health card: status ("checking", "none", "good", "problem"), text, problems, facts."""
    if h is None:
        return {"status": "checking", "text": "Checking drive health…", "problems": [], "facts": []}
    facts = [[k, v] for k, v in h.get("facts", [])]
    if not h.get("available"):
        return {"status": "none", "text": h.get("reason") or "No health data.", "problems": [], "facts": facts}
    if h["status"] == "good":
        return {"status": "good", "text": "Healthy: no problems reported by the drive.", "problems": [],
                "facts": facts}
    return {"status": "problem", "text": "Problems found", "problems": list(h.get("problems", [])), "facts": facts}


ROLE_TEXT = {"active": "Active", "spare": "Hot spare: takes over when a drive fails",
             "failed": "Failed or replaced: remove it from the array",
             "replacement": "Replacement: data is being copied onto it",
             "want_replacement": "Being replaced: keeps working until the copy finishes"}
LIVE_ROLES = {"faulty": "failed", "replacement": "replacement", "want_replacement": "want_replacement",
              "spare": "spare", "in_sync": "active"}


def raid_section(dev, st=None, live=None, preview=False):
    """The RAID card: live state, level, and each drive with what can be done with it.

    st: this array's /proc/mdstat entry (or None); live: the kernel's member states (read_member_states).
    """
    if preview:
        state, colour = "Not shown in preview mode.", ""
    elif st is None:
        state = "Planned: it's created when you apply the changes." if dev.get("new") else "Not running."
        colour = ""
    else:
        state, colour = raid_status_text(st)
    raid0 = dev.get("level") == "RAID0"
    members, rows = [], []
    for m in dev.get("member_roles", []):
        m = dict(m)
        role = LIVE_ROLES.get((live or {}).get(m["name"], ""))
        if role and not m["new"] and not preview and not dev.get("new"):
            m["role"] = role
        remove_ok = m["role"] in ("spare", "failed") or m["new"]
        replace_ok = m["role"] == "active" and not m["new"] and not raid0 and not dev.get("new")
        if raid0:
            why = "RAID 0 has no redundancy, so its drives can't be replaced."
        elif dev.get("new"):
            why = "The array is only planned; apply it first."
        else:
            why = "Only an active drive can be replaced. Remove a failed drive and use Add Drive instead."
        m["remove"] = {"ok": remove_ok, "why": "" if remove_ok else
                       "Select a spare or failed drive. Active drives can't be removed; "
                       "a drive that's unplugged is dropped by the array itself."}
        m["replace"] = {"ok": replace_ok, "why": "" if replace_ok else why}
        members.append(m)
        r = row(m["name"], [short(m["name"]), human_size(m["size"]),
                            ROLE_TEXT.get(m["role"], m["role"]) + ("  · planned" if m["new"] else "")],
                bold=m["new"])
        r["colours"][2] = {"failed": "#da4453", "replacement": "#f67400", "want_replacement": "#f67400"}.get(
            m["role"], "")
        rows.append(r)
    return {"state": state, "stateColour": colour or "", "level": dev.get("level", "").replace("RAID", "RAID "),
            "uuid": dev.get("uuid", ""), "members": members, "rows": rows, "columns": MEMBER_COLUMNS,
            "addDrive": {"ok": not raid0, "why": "RAID 0 has no redundancy, so it can't take a replacement."
                         if raid0 else ""},
            "none": {"ok": False, "why": "Select a drive first."},
            "noneReplace": {"ok": False, "why": "Select the working drive you want to replace."}}


def device_page(dev, health=None, raid=None):
    """A disk or RAID array: heading, bar, table, and the RAID or Drive Health card."""
    bits = [short(dev["name"]), human_size(dev["size"]), disk_kind_text(dev)]
    if dev["pt"]:
        bits.append(f"{dev['pt']} partition table")
    elif dev["content"] is None:
        bits.append("no partition table")
    if not dev["model"] and dev["kind"] != "raid":
        bits.remove(disk_kind_text(dev))
    if dev.get("read_only"):
        bits.append("read-only")
    _, place = place_tint(dev)
    segs, rows, targets = [], [], {}
    if dev["segments"]:
        extended = next((s for s in dev["segments"] if s.get("type") == "extended"), None)

        def depth_of(s):
            if extended and s is not extended and \
                    extended["start"] <= s["start"] < extended["start"] + extended["size"]:
                return 1
            return 0

        for s in dev["segments"]:
            d = depth_of(s)
            if s["kind"] == "free":
                key = f"free:{s['start']}"
                segs.append({"size": s["size"], "colour": "", "title": "Free space", "subtitle": human_size(s["size"]),
                             "key": key, "locked": False, "new": False})
                rows.append(row(key, ["Free space", human_size(s["size"]), "",
                                      "" if s.get("possible", True) else "No more partitions fit in this table",
                                      "", "", ""], depth=d, dashed=True, dim=True))
                targets[key] = {"what": "free", "seg": s}
                continue
            c = s["content"]
            colour = content_colour(c) or COLOURS["other"]
            text = content_text(c)
            m = mount_of(c)
            label = (inner(c) or {}).get("label", "") if c else ""
            new = bool(s.get("new") or (inner(c) and inner(c).get("new")))
            subtitle = " · ".join(x for x in (human_size(s["size"]), m["path"] if m else (text or s["id"])) if x)
            ext = s["type"] == "extended"
            if not ext:
                segs.append({"size": s["size"], "colour": colour if c else COLOURS["other"],
                             "title": short(s["name"]), "subtitle": subtitle, "key": s["name"],
                             "locked": bool(c and c["kind"] == "encryption"), "new": new})
            rows.append(row(s["name"], [short(s["name"]), human_size(s["size"]),
                                        s["id"] if s["type"] != "logical" else f"{s['id']} (logical)",
                                        (text or ("" if ext else "Not formatted")) + ("  · planned" if new else ""),
                                        label or s.get("label", ""), m["path"] if m else "", usage_text(m)],
                            depth=d, colour="" if ext else colour, dashed=ext, bold=new, link=link_of(c)))
            targets[s["name"]] = {"what": "partition", "seg": s}
            content_rows(rows, s["name"], c, d + 1)
    else:
        c = dev["content"]
        colour = content_colour(c)
        text = content_text(c)
        m = mount_of(c)
        new = bool(inner(c) and inner(c).get("new"))
        segs.append({"size": dev["size"], "colour": colour or "", "title": text or "Empty",
                     "subtitle": " · ".join(x for x in (human_size(dev["size"]), m["path"] if m else "") if x)
                     if c else "No partition table", "key": dev["name"],
                     "locked": bool(c and c["kind"] == "encryption"), "new": new})
        rows.append(row(dev["name"], [short(dev["name"]), human_size(dev["size"]), "Whole device",
                                      (text or "Empty: no partition table") + ("  · planned" if new else ""),
                                      (inner(c) or {}).get("label", "") if c else "", m["path"] if m else "",
                                      usage_text(m)],
                        colour=colour or "", dashed=not colour, bold=new, link=link_of(c)))
        targets[dev["name"]] = {"what": "whole", "seg": dev}
        content_rows(rows, dev["name"], c, 1)
    page = {"kind": "disk", "name": dev["name"], "title": disk_title(dev), "subtitle": " · ".join(bits),
            "place": place, "external": is_external(dev), "segments": segs, "columns": DEVICE_COLUMNS,
            "rows": rows, "hasLinks": any(r["link"] for r in rows),
            "actions": {k: target_actions(t) for k, t in targets.items()}, "none": target_actions(None),
            "partitionButtons": True, "volumeButtons": False,
            "table": table_action(dev) if dev["kind"] == "disk" else None,
            "deleteRaid": None, "raid": None, "health": None, "facts": []}
    if dev["kind"] == "raid":
        member = (dev["content"] or {}).get("kind") in ("lvm-pv",)
        ok = not dev["in_use"] and not member
        page["deleteRaid"] = {"ok": ok, "why": "" if ok else (
            f"It's {dev['in_use']}. Unmount it first." if dev["in_use"]
            else f"It's part of the volume group {(dev['content'] or {}).get('vg', '')}: delete that first.")}
        page["raid"] = raid or raid_section(dev)
        page["table"] = None
    if dev["kind"] == "disk":
        page["health"] = health_section(health)
    return page


def vg_page(vg):
    busy = next((lv["in_use"] for lv in vg["lvs"] if lv.get("in_use")), "")
    segs, rows, targets = [], [], {}
    for lv in vg["lvs"]:
        c = lv["content"]
        m = mount_of(c)
        colour = content_colour(c) or COLOURS["other"]
        segs.append({"size": lv["size"], "colour": colour, "title": lv["lv_name"],
                     "subtitle": " · ".join(x for x in (human_size(lv["size"]), m["path"] if m else "") if x),
                     "key": lv["name"], "locked": bool(c and c["kind"] == "encryption"),
                     "new": bool(inner(c) and inner(c).get("new"))})
        rows.append(row(lv["name"], [lv["lv_name"], human_size(lv["size"]),
                                     lv["type"].capitalize() + (f", {lv['stripes']} stripes"
                                                                if lv.get("stripes", 0) > 1 else ""),
                                     content_text(c) or "Not formatted",
                                     (inner(c) or {}).get("label", "") if c else "", m["path"] if m else "",
                                     usage_text(m)],
                        colour=colour, link=link_of(c) if (inner(c) or {}).get("type") == "btrfs" else []))
        targets[lv["name"]] = {"what": "lv", "seg": lv}
        content_rows(rows, lv["name"], c, 1)
    if vg["free"] > 0:
        segs.append({"size": vg["free"], "colour": "", "title": "Free space", "subtitle": human_size(vg["free"]),
                     "key": "", "locked": False, "new": False})
    return {"kind": "vg", "name": vg["name"], "title": f"Volume group {vg['name']}",
            "subtitle": f"{human_size(vg['size'])} · {human_size(vg['free'])} free · on "
                        + ", ".join(short(p) for p in vg["pvs"]),
            "place": "", "external": False, "segments": segs, "columns": LV_COLUMNS, "rows": rows,
            "hasLinks": any(r["link"] for r in rows),
            "actions": {k: target_actions(t) for k, t in targets.items()}, "none": target_actions(None),
            "partitionButtons": False, "volumeButtons": True,
            "newVolume": {"ok": vg["free"] > 0, "why": "" if vg["free"] > 0
                          else "There's no free space left in this volume group."},
            "deleteGroup": {"ok": not busy, "why": f"A volume in it is {busy}. Unmount it first." if busy else ""},
            "table": None, "deleteRaid": None, "raid": None, "health": None,
            "facts": [["Extent size", human_size(vg["extent_size"])], ["Physical volumes", ", ".join(vg["pvs"])]]}


def subvolume_notes(s):
    notes = []
    if s["default"]:
        notes.append("default (boots from this)")
    if s["nocow"]:
        notes.append("no copy-on-write")
    return ", ".join(notes)


def btrfs_page(fs):
    mount = fs.get("mount")
    where = f"mounted at {mount['path']}" if mount else "not mounted"
    facts = []
    u = usage(mount)
    if u:
        facts.append(["Used", f"{human_size(u[0])} of {human_size(u[1])} ({u[0] * 100 // u[1]}%)"])
    if len(fs["devices"]) > 1 or fs["data_raid"] not in ("", "DEFAULT"):
        facts += [["Data profile", fs["data_raid"]], ["Metadata profile", fs["metadata_raid"]]]
    facts += [["Quotas", "on" if fs["quota"] else "off"], ["UUID", fs["uuid"] or "—"]]

    def rows_of(subs):
        return [row(s["path"], [s["path"], str(s["id"]) if s["id"] >= 0 else "",
                                s["mount"]["path"] if s["mount"] else "", subvolume_notes(s)]) for s in subs]

    return {"kind": "btrfs", "name": str(fs["sid"]),
            "title": f"Btrfs {fs['label']}" if fs["label"] else "Btrfs on " + ", ".join(short(d) for d in fs["devices"]),
            "subtitle": f"{where} · " + ", ".join(fs["devices"]), "place": "", "external": False, "facts": facts,
            "subvolumes": rows_of([s for s in fs["subvolumes"] if not s["snapshot"]]),
            "snapshots": rows_of([s for s in fs["subvolumes"] if s["snapshot"]]),
            "subvolumeColumns": SUBVOLUME_COLUMNS, "snapshotColumns": SNAPSHOT_COLUMNS}


def message_page(icon, title, text="", retry=False):
    return {"kind": "message", "name": "", "icon": icon, "title": title, "text": text, "retry": retry}


def sidebar_entries(layout, health=None):
    """The list on the left: group headings, then one entry per disk, array, volume group and Btrfs."""
    health = health or {}
    disks = [d for d in layout["devices"] if d["kind"] != "raid"]
    groups = [
        ("In This Computer", [d for d in disks if not is_external(d)]),
        ("USB & External", [d for d in disks if is_external(d)]),
        ("RAID", [d for d in layout["devices"] if d["kind"] == "raid"]),
        ("LVM Volume Groups", layout["vgs"]),
        ("Btrfs", layout["btrfs"]),
    ]
    out = []
    for title, entries in groups:
        if not entries:
            continue
        out.append({"header": True, "title": title, "kind": "", "name": ""})
        for e in entries:
            item = {"header": False, "place": "", "problem": False, "tip": ""}
            if title == "LVM Volume Groups":
                item.update(kind="vg", name=e["name"], title=e["name"], icon="drive-multipartition",
                            subtitle=f"{len(e['lvs'])} volumes · {human_size(e['size'])}")
            elif title == "Btrfs":
                where = e["mount"]["path"] if e.get("mount") else ", ".join(short(d) for d in e["devices"])
                item.update(kind="btrfs", name=str(e["sid"]), title=e["label"] or "Btrfs", icon="drive-partition",
                            subtitle=f"{where} · {len(e['subvolumes'])} subvolumes")
            else:
                extra = f" · {disk_kind_text(e)}" if e["model"] or e["kind"] == "raid" else ""
                item.update(kind="disk", name=e["name"], title=disk_title(e), icon=disk_icon(e),
                            subtitle=f"{short(e['name'])} · {human_size(e['size'])}{extra}")
                if e["kind"] == "disk":
                    item["place"] = "external" if is_external(e) else "internal"
                    h = health.get(e["name"]) or {}
                    item["problem"] = h.get("status") == "problem"
                    item["tip"] = place_tint(e)[1]
                    if item["problem"]:
                        item["tip"] += "\n⚠ Drive health problems:\n" + "\n".join("• " + p for p in h.get("problems", []))
            out.append(item)
    return out


# ---------------------------------------------------------------- dialogs: choices and checks


FILESYSTEMS = [
    ("btrfs", "Btrfs", "Linux. Snapshots and compression; openSUSE's default."),
    ("ext4", "ext4", "Linux. Simple and proven."),
    ("xfs", "XFS", "Linux. Good for large files and big disks."),
    ("exfat", "exFAT", "Works with Windows, macOS and Linux. Best for USB drives and memory cards."),
    ("vfat", "FAT32", "Works almost everywhere, but files can't be larger than 4 GiB."),
    ("ntfs", "NTFS", "For disks shared with Windows."),
    ("swap", "Swap", "Extra memory for Linux when RAM runs out; not for files."),
]

UNITS = [("MiB", 2**20), ("GiB", 2**30), ("TiB", 2**40)]
MOUNT_SUGGESTIONS = ["/data", "/mnt/backup", "/mnt/storage"]
NAME_RE = r"[A-Za-z0-9_.+-]+"

RAID_LEVELS = [
    ("raid1", "RAID 1 (mirror)", 2, "Every device holds the same data: any one can fail. Space: the smallest device."),
    ("raid5", "RAID 5", 3, "One device can fail. Space: all devices but one."),
    ("raid6", "RAID 6", 4, "Any two devices can fail. Space: all devices but two."),
    ("raid10", "RAID 10", 2, "Mirrored and striped: fast, survives one failure per mirror pair. Space: half."),
    ("raid0", "RAID 0 (stripe)", 2, "Fast, but if any one device fails, everything is lost. Space: all devices."),
]


def filesystem_choices(usb=False, none_text=""):
    """The Filesystem list: exFAT first-choice on USB drives (works on every computer), ext4 inside."""
    rows = [{"key": k, "name": n, "hint": h} for k, n, h in FILESYSTEMS]
    if none_text:
        rows.append({"key": "", "name": none_text, "hint": "Nothing on it yet; you can use it later."})
    default = "exfat" if usb else "ext4"
    return {"rows": rows, "current": next(i for i, r in enumerate(rows) if r["key"] == default)}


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


def candidate_rows(cands):
    return [{"name": n, "short": short(n), "size": s, "sizeText": human_size(s), "text": t, "erases": e}
            for n, s, t, e in cands]


def raid_summary(level, chosen):
    """The line under the RAID device list. chosen: [(name, size, erases)]."""
    sizes = [c[1] for c in chosen]
    text = f"{len(chosen)} device{'s' if len(chosen) != 1 else ''} chosen"
    if chosen:
        text += f" · usable space about {human_size(raid_capacity(level, sizes))}"
        if max(sizes) > min(sizes) * 1.05:
            text += f" · each device only uses {human_size(min(sizes))}, the size of the smallest"
    return {"text": text, "erases": any(c[2] for c in chosen)}


def content_problem(args):
    """Problems with the Filesystem/Label/Mount point/Encryption fields, or ""."""
    if args.get("encrypt") and args.get("fs", "") != "":
        pw = args.get("password", "")
        if len(pw) < 8:
            return "The password must be at least 8 characters."
        if pw != args.get("password2", ""):
            return "The two passwords are different."
    return ""


def content_args(args):
    """What the helper gets for the content fields."""
    fs = args.get("fs", "")
    out = {"fs": fs, "label": (args.get("label") or "").strip() if fs else "",
           "mount": (args.get("mount") or "").strip() if fs not in ("", "swap") else ""}
    if args.get("encrypt") and fs:
        out["password"] = args.get("password", "")
    return out


def size_value(args, max_size):
    """Bytes from the size field: 0 means "all free space"."""
    if args.get("all", True):
        return 0
    factor = dict(UNITS).get(args.get("unit", "GiB"), 2**30)
    try:
        amount = float(str(args.get("amount", "0")).replace(",", "."))
    except ValueError:
        return None
    n = int(amount * factor)
    if n <= 0:
        return None
    return min(n, max_size)


def name_problem(name, what="volume"):
    if not re.fullmatch(NAME_RE, (name or "").strip()):
        return f"Give the {what} a name: letters, digits, '_', '-', '.' or '+'."
    return ""


def is_destructive(action):
    a = action.lower()
    return a.startswith("delete") or a.startswith("create gpt") or a.startswith("create ms-dos") \
        or a.startswith("create msdos") or "wipe" in a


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


# ---------------------------------------------------------------- the window's backend


class Backend(QObject):
    """Everything the window shows and does. The window itself is qml/Main.qml."""

    changed = pyqtSignal()
    notice = pyqtSignal(str, str, str)        # title, text, kind ("error", "information")
    progressChanged = pyqtSignal()
    applied = pyqtSignal()

    def __init__(self, devicegraph=None):
        super().__init__()
        self.layout_data = None
        self.health = {}
        self.ops = []
        self.steps = []
        self.current = ("", "")
        self.selected = ""
        self.selected_member = ""
        self.pending_select = os.environ.get("CHAMELEON_PARTITIONER_SELECT")
        self._page = message_page("drive-harddisk", "Reading your disks…")
        self._sidebar = []
        self._warnings = []
        self._can_rescan = False
        self._progress = {"open": False, "done": False, "ok": False, "log": ""}
        self.helper = Helper(devicegraph)
        self.helper.replied.connect(self._reply)
        self.helper.failed.connect(self._helper_failed)
        self.raid_timer = QTimer(self)
        self.raid_timer.setInterval(5000)
        self.raid_timer.timeout.connect(self._refresh_raid)

    # -- properties

    @pyqtProperty(str, constant=True)
    def appName(self):
        return APP_NAME

    @pyqtProperty(str, constant=True)
    def version(self):
        return VERSION

    @pyqtProperty("QVariantList", notify=changed)
    def sidebar(self):
        return self._sidebar

    @pyqtProperty("QVariantMap", notify=changed)
    def page(self):
        return self._page

    @pyqtProperty(str, notify=changed)
    def currentKind(self):
        return self.current[0]

    @pyqtProperty(str, notify=changed)
    def currentName(self):
        return self.current[1]

    @pyqtProperty(str, notify=changed)
    def selectedKey(self):
        return self.selected

    @pyqtProperty("QVariantMap", notify=changed)
    def selection(self):
        """What the row buttons can do with the selected row."""
        p = self._page
        return (p.get("actions") or {}).get(self.selected) or p.get("none") or {}

    @pyqtProperty(str, notify=changed)
    def selectedMember(self):
        return self.selected_member

    @pyqtProperty("QVariantMap", notify=changed)
    def member(self):
        """The selected RAID drive and what can be done with it."""
        raid = self._page.get("raid") or {}
        m = next((m for m in raid.get("members", []) if m["name"] == self.selected_member), None)
        if m is None:
            return {"remove": raid.get("none", {}), "replace": raid.get("noneReplace", {})}
        return m

    @pyqtProperty("QVariantList", notify=changed)
    def plannedChanges(self):
        return list(self.ops)

    @pyqtProperty(int, notify=changed)
    def opsCount(self):
        return len(self.ops)

    @pyqtProperty("QVariantList", notify=changed)
    def applySteps(self):
        return [{"text": a, "danger": is_destructive(a)} for a in self.steps]

    @pyqtProperty(bool, notify=changed)
    def preview(self):
        return bool((self.layout_data or {}).get("preview"))

    @pyqtProperty("QVariantList", notify=changed)
    def warnings(self):
        return self._warnings

    @pyqtProperty(bool, notify=changed)
    def canRescan(self):
        return self._can_rescan

    @pyqtProperty(bool, notify=changed)
    def ready(self):
        return self.layout_data is not None and self._page.get("kind") != "message"

    @pyqtProperty(str, notify=changed)
    def statusText(self):
        if not self.layout_data:
            return ""
        n = len(self.layout_data["devices"])
        return (("Preview: a saved disk layout, not this computer's disks. " if self.preview else "")
                + f"{n} device{'s' if n != 1 else ''}")

    @pyqtProperty("QVariantMap", notify=progressChanged)
    def progress(self):
        return self._progress

    # -- helper

    @pyqtSlot()
    def start(self):
        self._show_message(message_page("drive-harddisk", "Reading your disks…"))
        self._can_rescan = False
        self.changed.emit()
        if self.helper.state() == QProcess.ProcessState.NotRunning:
            self.helper.launch()
        self.helper.send({"cmd": "probe", "again": True})

    @pyqtSlot()
    def rescan(self):
        """Read the disks again (the window asks first when changes are planned: they're forgotten)."""
        self.health = {}
        self.start()

    @pyqtSlot()
    def stop(self):
        self.raid_timer.stop()
        self.helper.stop()

    def _show_message(self, page):
        self._page = page
        self.raid_timer.stop()
        self.changed.emit()

    def _helper_failed(self, why):
        self._can_rescan = True
        if why == "auth":
            page = message_page("dialog-password", "Chameleon Partitioner needs your administrator password "
                                "to read the disks.", "Nothing was read or changed.", True)
        elif why == "start":
            page = message_page("dialog-error", "The disk helper couldn't be started.",
                                "Is pkexec (polkit) installed?", True)
        else:
            page = message_page("dialog-error", f"The disk helper stopped unexpectedly ({why}).", "", True)
        self._show_message(page)

    def _busy(self, on):
        if on:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        else:
            while QApplication.overrideCursor():
                QApplication.restoreOverrideCursor()

    def _reply(self, msg):
        cmd = msg.get("cmd")
        if cmd in ("change", "undo", "discard"):
            self._busy(False)
        if cmd == "progress":
            if self._progress["open"]:
                self._progress = dict(self._progress, log=self._progress["log"] + msg.get("text", "") + "\n")
                self.progressChanged.emit()
            return
        if cmd == "commit":
            if "layout" in msg:
                self._plan_reply(msg)
            if self._progress["open"]:
                log = self._progress["log"]
                if not msg.get("ok") and msg.get("message"):
                    log += "\nError: " + msg["message"] + "\n"
                self._progress = dict(self._progress, done=True, ok=bool(msg.get("ok")), log=log)
                self.progressChanged.emit()
            elif not msg.get("ok"):
                self.notice.emit("Apply Changes", msg.get("message") or msg.get("error", ""), "error")
            self.health = {}
            self._check_all_health()
            return
        if not msg.get("ok"):
            if cmd in ("change", "undo", "discard"):
                self.notice.emit("Can't plan this change", msg.get("message") or msg.get("error", ""), "error")
                return
            if cmd == "probe":
                self._can_rescan = True
                self._show_message(message_page("dialog-error", "Your disks couldn't be read.",
                                                msg.get("message") or msg.get("error", ""), True))
            return
        if cmd == "probe":
            self._can_rescan = True
            self._plan_reply(msg)
            if not self.health:
                self._check_all_health()
        elif cmd in ("change", "undo", "discard"):
            self._plan_reply(msg)
        elif cmd == "health":
            self.health[msg["disk"]] = msg["health"]
            self._sidebar = sidebar_entries(self.layout_data, self.health) if self.layout_data else []
            if self.current == ("disk", msg["disk"]) and self._page.get("health") is not None:
                self._page = dict(self._page, health=health_section(msg["health"]))
            self.changed.emit()

    def _check_all_health(self):
        if not self.preview:
            self.helper.send({"cmd": "health_all"})

    def _plan_reply(self, msg):
        self.ops = msg.get("ops", [])
        self.steps = msg.get("actions", [])
        self.show_layout(msg["layout"])

    # -- layout and pages

    def show_layout(self, layout):
        global PREVIEW
        PREVIEW = bool(layout.get("preview"))
        self.layout_data = layout
        self._sidebar = sidebar_entries(layout, self.health)
        warnings = layout.get("warnings") or []
        self._warnings = warnings[:6] + ([f"…and {len(warnings) - 6} more"] if len(warnings) > 6 else [])
        entries = [e for e in self._sidebar if not e["header"]]
        keep = self.current
        if self.pending_select:
            hit = next((e for e in entries if self.pending_select in (e["name"], short(e["name"]))), None)
            if hit:
                keep = (hit["kind"], hit["name"])
            self.pending_select = None
        if not any((e["kind"], e["name"]) == keep for e in entries):
            keep = (entries[0]["kind"], entries[0]["name"]) if entries else ("", "")
        if not entries:
            self.current = ("", "")
            self._show_message(message_page("drive-harddisk", "No disks found.", "", True))
            return
        self._open(*keep, same=keep == self.current)

    def _find(self, kind, name):
        L = self.layout_data or {}
        if kind in ("disk", "raid"):
            return next((d for d in L.get("devices", []) if d["name"] == name), None)
        if kind == "vg":
            return next((v for v in L.get("vgs", []) if v["name"] == name), None)
        if kind == "btrfs":
            return next((b for b in L.get("btrfs", []) if str(b["sid"]) == name), None)
        return None

    def _raid_live(self, dev):
        if self.preview or dev.get("new"):
            return raid_section(dev, preview=self.preview)
        return raid_section(dev, read_mdstat().get(dev["name"]), read_member_states(dev["name"]))

    def _open(self, kind, name, same=False):
        data = self._find(kind, name)
        if data is None:
            return
        self.raid_timer.stop()
        if kind == "disk":
            raid = self._raid_live(data) if data["kind"] == "raid" else None
            page = device_page(data, self.health.get(name), raid)
            if data["kind"] == "disk" and name not in self.health:
                self.helper.send({"cmd": "health", "disk": name})
            if raid and not data.get("new") and not self.preview:
                self.raid_timer.start()
        elif kind == "vg":
            page = vg_page(data)
        else:
            page = btrfs_page(data)
        self.current = (kind, name)
        self._page = page
        if not same or self.selected not in (page.get("actions") or {}):
            self.selected = ""
        if not same or not any(m["name"] == self.selected_member for m in (page.get("raid") or {}).get("members", [])):
            self.selected_member = ""
        self.changed.emit()

    def _refresh_raid(self):
        dev = self._find(*self.current) if self.current[0] == "disk" else None
        if not dev or dev["kind"] != "raid":
            self.raid_timer.stop()
            return
        self._page = dict(self._page, raid=self._raid_live(dev))
        self.changed.emit()

    @pyqtSlot(str, str)
    def select(self, kind, name):
        """Open a page from the list on the left, or by double-clicking a row (navigate)."""
        if kind == "raid":
            kind = "disk"
        if (kind, name) != self.current:
            self._open(kind, name)

    @pyqtSlot(str)
    def selectRow(self, key):
        self.selected = key
        self.changed.emit()

    @pyqtSlot(str)
    def selectMember(self, name):
        self.selected_member = name
        self.changed.emit()

    # -- planned changes

    def request_change(self, op, args):
        self._busy(True)
        self.helper.send({"cmd": "change", "op": op, "args": args})

    @pyqtSlot()
    def undo(self):
        if self.ops:
            self._busy(True)
            self.helper.send({"cmd": "undo"})

    @pyqtSlot()
    def discard(self):
        if self.ops:
            self._busy(True)
            self.helper.send({"cmd": "discard"})

    @pyqtSlot()
    def commit(self):
        """Write the planned changes (after the window's Apply Changes dialog)."""
        if not self.ops or self.preview:
            return
        self._progress = {"open": True, "done": False, "ok": False, "log": ""}
        self.progressChanged.emit()
        self.helper.send({"cmd": "commit", "confirm": True})

    @pyqtSlot()
    def closeProgress(self):
        if self._progress["done"]:
            self._progress = dict(self._progress, open=False)
            self.progressChanged.emit()

    @pyqtSlot(result=bool)
    def canClose(self):
        return not (self._progress["open"] and not self._progress["done"])

    def _target(self):
        """(what, seg) for the selected row of the current page."""
        dev = self._find(*self.current) if self.current[0] in ("disk", "vg") else None
        if not dev:
            return None, None, None
        if self.current[0] == "vg":
            lv = next((lv for lv in dev["lvs"] if lv["name"] == self.selected), None)
            return dev, "lv" if lv else None, lv
        if self.selected.startswith("free:"):
            seg = next((s for s in dev["segments"] if s["kind"] == "free" and f"free:{s['start']}" == self.selected), None)
            return dev, "free" if seg else None, seg
        if self.selected == dev["name"] and not dev["segments"]:
            return dev, "whole", dev
        seg = next((s for s in dev.get("segments", []) if s.get("name") == self.selected), None)
        return dev, "partition" if seg else None, seg

    def _raid(self, dev):
        return bool(dev) and self.current[0] == "disk" and dev.get("kind") == "raid"

    @pyqtSlot(str, result="QVariantMap")
    def dialogInfo(self, kind):
        """What a dialog needs to show, for the current page and selected row; {"error": text} if it can't open."""
        dev, what, seg = self._target()
        usb = bool(dev) and dev.get("transport") == "USB"
        layout = self.layout_data or {"devices": []}
        if kind == "newPartition" and what == "free":
            return {"title": f"New Partition on {short(dev['name'])}", "maxSize": seg["size"],
                    "maxText": human_size(seg["size"]), "unit": "GiB" if seg["size"] >= 2**30 else "MiB",
                    "filesystems": filesystem_choices(usb, "Leave unformatted"), "mounts": MOUNT_SUGGESTIONS}
        if kind == "newVolume" and self.current[0] == "vg":
            return {"title": f"New Volume in {dev['name']}", "maxSize": dev["free"], "maxText": human_size(dev["free"]),
                    "unit": "GiB" if dev["free"] >= 2**30 else "MiB",
                    "filesystems": filesystem_choices(False, "Leave unformatted"), "mounts": MOUNT_SUGGESTIONS}
        if kind == "format" and what in ("partition", "whole", "lv"):
            has_data = bool(seg.get("content")) and not (inner(seg.get("content")) or {}).get("new")
            return {"title": f"Format {short(seg['name'])}", "erases": has_data,
                    "filesystems": filesystem_choices(usb and what != "lv"), "mounts": MOUNT_SUGGESTIONS}
        if kind == "mount" and what in ("partition", "whole", "lv"):
            current = (mount_of(seg.get("content")) or {}).get("path", "")
            return {"title": f"Mount Point for {short(seg['name'])}", "current": current,
                    "mounts": [current] + [p for p in MOUNT_SUGGESTIONS if p != current]}
        if kind == "table" and dev and self.current[0] == "disk":
            erases = ""
            if dev["segments"] or dev["content"]:
                erases = (f"This erases everything on {short(dev['name'])} ({disk_title(dev)}, "
                          f"{human_size(dev['size'])}): all partitions and files.")
            return {"title": f"New Partition Table on {short(dev['name'])}", "erases": erases,
                    "msdos": dev["size"] <= 2 * 2**40}
        if kind == "newRaid":
            return {"title": "New RAID Array", "candidates": candidate_rows(member_candidates(layout)),
                    "levels": [{"key": k, "name": n, "need": need, "hint": f"{h} Needs at least {need} devices."}
                               for k, n, need, h in RAID_LEVELS],
                    "filesystems": filesystem_choices(False, "Nothing yet (e.g. to use it for LVM)"),
                    "mounts": MOUNT_SUGGESTIONS}
        if kind == "newVg":
            return {"title": "New LVM Volume Group",
                    "candidates": candidate_rows(member_candidates(layout, include_raid=True))}
        if kind == "addDrive" and self._raid(dev):
            st = read_mdstat().get(dev["name"]) if not self.preview else None
            degraded = bool(st and st["up"] is not None and st["total"] and st["up"] < st["total"])
            smallest = min((m["size"] for m in dev.get("member_roles", [])), default=0)
            members = {m["name"] for m in dev.get("member_roles", [])}
            cands = [c for c in member_candidates(layout) if c[0] not in members and c[1] >= smallest]
            intro = ("This array is degraded. The drive you add is used to rebuild it right away; the array is "
                     "protected again when the rebuild finishes." if degraded else
                     "This array is healthy. A drive added now becomes a hot spare: it waits, and the array "
                     "rebuilds onto it automatically the moment a drive fails.")
            return {"title": f"Add a Drive to {disk_title(dev)}", "intro": intro, "degraded": degraded,
                    "hint": f"The drive must be at least {human_size(smallest)}, the size of the array's drives.",
                    "candidates": candidate_rows(cands)}
        if kind == "replaceDrive" and self._raid(dev):
            old = next((m for m in dev.get("member_roles", []) if m["name"] == self.selected_member), None)
            if old is None:
                return {"error": "Select the working drive you want to replace."}
            st = read_mdstat().get(dev["name"]) if not self.preview else None
            if st and st["up"] is not None and st["total"] and st["up"] < st["total"]:
                return {"error": "This array is degraded. Use Add Drive to rebuild it first; a working drive can "
                                 "be replaced once it's healthy again."}
            name = short(old["name"])
            members = {m["name"] for m in dev.get("member_roles", [])}
            cands = [(m["name"], m["size"], "hot spare of this array (already in it)", False)
                     for m in dev.get("member_roles", []) if m["role"] == "spare" and not m["new"]
                     and m["size"] >= old["size"]]
            cands += [c for c in member_candidates(layout) if c[0] not in members and c[1] >= old["size"]]
            return {"title": f"Replace {name} in {disk_title(dev)}",
                    "intro": f"Choose the drive that takes over from {name}. Its data is copied onto the new drive "
                             f"while {name} keeps working, so the array stays protected the whole time.",
                    "after": f"When the copy finishes, {name} shows as replaced: select it and click Remove Drive, "
                             "apply, and then unplug it.",
                    "hint": f"The new drive must be at least {human_size(old['size'])}.",
                    "candidates": candidate_rows(cands)}
        return {"error": "Select something in the list first."}

    @pyqtSlot(str, "QVariantList", result="QVariantMap")
    def raidSummary(self, level, names):
        cands = {c[0]: c for c in member_candidates(self.layout_data or {"devices": []})}
        return raid_summary(level, [(n, cands[n][1], cands[n][3]) for n in names if n in cands])

    @pyqtSlot(str, "QVariantMap", result=str)
    def plan(self, kind, args):
        """Check a dialog's fields and plan the change. Returns what's wrong, or "" when it was sent."""
        op, out = self.plan_request(kind, args)
        if op is None:
            return out
        self.request_change(op, out)
        return ""

    def plan_request(self, kind, args):
        """(op, helper args) for a dialog's fields, or (None, problem)."""
        dev, what, seg = self._target()
        page = self.current[0]
        if kind in ("newVolume", "deleteGroup") and page != "vg":
            return None, "Open a volume group first."
        if kind in ("table", "newPartition") and (page != "disk" or not dev or dev.get("kind") != "disk"):
            return None, PICK if kind == "newPartition" else "Open a disk first."
        if kind in ("deleteRaid", "addDrive", "replaceDrive", "removeDrive") and not self._raid(dev):
            return None, "Open a RAID array first."
        if kind in ("newPartition", "newVolume"):
            if kind == "newVolume":
                p = name_problem(args.get("name"))
                if p:
                    return None, p
                limit = dev["free"]
            else:
                if what != "free":
                    return None, PICK
                limit = seg["size"]
            p = content_problem(args)
            if p:
                return None, p
            size = size_value(args, limit)
            if size is None:
                return None, "Enter a size, or tick the box to use all the free space."
            out = content_args(args)
            out["size"] = size
            if kind == "newVolume":
                out.update(name=args["name"].strip(), vg=dev["name"])
                return "create_lv", out
            out.update(disk=dev["name"], start=seg["start"])
            return "create_partition", out
        if kind == "format":
            if what not in ("partition", "whole", "lv"):
                return None, PICK
            p = content_problem(args)
            if p:
                return None, p
            out = content_args(args)
            out["name"] = seg["name"]
            return "format", out
        if kind == "mount":
            if what not in ("partition", "whole", "lv"):
                return None, PICK
            return "set_mount", {"name": seg["name"], "mount": (args.get("mount") or "").strip()}
        if kind == "unmount":
            if what not in ("partition", "whole", "lv"):
                return None, PICK
            return "unmount", {"name": seg["name"]}
        if kind == "delete":
            if what != "partition":
                return None, PICK
            return "delete_partition", {"name": seg["name"]}
        if kind == "deleteVolume":
            if what != "lv":
                return None, "Select a volume in the list first."
            return "delete_lv", {"name": seg["name"]}
        if kind == "deleteGroup":
            return "delete_vg", {"name": self.current[1]}
        if kind == "deleteRaid":
            return "delete_raid", {"name": self.current[1]}
        if kind == "table":
            return "new_partition_table", {"disk": dev["name"], "type": "msdos" if args.get("msdos") else "gpt"}
        if kind == "newRaid":
            level = next((x for x in RAID_LEVELS if x[0] == args.get("level")), RAID_LEVELS[0])
            devices = list(args.get("devices") or [])
            if len(devices) < level[2]:
                return None, f"{level[1]} needs at least {level[2]} devices."
            p = content_problem(args)
            if p:
                return None, p
            out = content_args(args)
            out.update(level=level[0], devices=devices)
            return "create_raid", out
        if kind == "newVg":
            p = name_problem(args.get("name"), "volume group")
            if p:
                return None, p
            if not args.get("devices"):
                return None, "Choose at least one device."
            return "create_vg", {"name": args["name"].strip(), "devices": list(args["devices"])}
        if kind == "addDrive":
            if not args.get("device"):
                return None, "Choose a drive."
            info = self.dialogInfo("addDrive")
            return "add_raid_device", {"raid": dev["name"], "device": args["device"], "spare": not info.get("degraded")}
        if kind == "replaceDrive":
            if not args.get("device"):
                return None, "Choose the new drive."
            return "replace_raid_device", {"raid": dev["name"], "old": self.selected_member, "new": args["device"]}
        if kind == "removeDrive":
            if not self.selected_member:
                return None, "Select a drive first."
            return "remove_raid_device", {"raid": dev["name"], "device": self.selected_member}
        return None, "Unknown change."


def qml_file():
    return os.path.join(HERE, "qml", "Main.qml")


def main():
    # Plasma's look for the window's controls, unless the user chose another style
    os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "org.kde.desktop")
    app = QApplication(sys.argv)
    app.setApplicationName("chameleon-partitioner")
    app.setApplicationDisplayName(APP_NAME)
    app.setApplicationVersion(VERSION)
    app.setDesktopFileName("chameleon-partitioner")
    app.setWindowIcon(QIcon.fromTheme("chameleon-partitioner", QIcon.fromTheme("partitionmanager")))
    devicegraph = None
    args = sys.argv[1:]
    if "--devicegraph" in args:
        i = args.index("--devicegraph")
        devicegraph = os.path.abspath(args[i + 1])
    devicegraph = devicegraph or os.environ.get("CHAMELEON_PARTITIONER_DEVICEGRAPH")
    backend = Backend(devicegraph)

    # A mistake in this program shows as a message instead of closing the window (PyQt's default)
    def report(kind, value, tb):
        traceback.print_exception(kind, value, tb)
        backend.notice.emit("Something went wrong", f"{kind.__name__}: {value}. Nothing was changed.", "error")
    sys.excepthook = report
    engine = QQmlApplicationEngine()
    engine.setInitialProperties({"backend": backend})
    engine.load(QUrl.fromLocalFile(qml_file()))
    if not engine.rootObjects():
        print("The window couldn't be loaded. Are kf6-kirigami-imports and kirigami-addons6 installed?",
              file=sys.stderr)
        return 1
    window = engine.rootObjects()[0]
    app.aboutToQuit.connect(backend.stop)
    backend.start()
    shot = os.environ.get("CHAMELEON_PARTITIONER_SCREENSHOT")
    if shot:
        QTimer.singleShot(int(os.environ.get("CHAMELEON_PARTITIONER_SHOT_DELAY", "2500")),
                          lambda: window.grabWindow().save(shot))
    quit_after = os.environ.get("CHAMELEON_PARTITIONER_QUIT_AFTER")
    if quit_after:
        QTimer.singleShot(int(quit_after), app.quit)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
