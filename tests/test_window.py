# SPDX-License-Identifier: GPL-2.0-only
"""Tests for the window: what it shows for a made-up disk layout, the checks in its dialogs, and that
qml/Main.qml loads without warnings.

They use the helper in preview mode (a saved layout): no root, no disk is touched, nothing is applied.
Run from the project folder:  python3 -m unittest discover -s tests
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "org.kde.desktop")

import chameleon_partitioner as cp  # noqa: E402
import make_sample  # noqa: E402


def sample(tmp):
    xml = os.path.join(tmp, "sample.xml")
    make_sample.main(xml)
    return xml


def probe(xml):
    res = subprocess.run([sys.executable, os.path.join(ROOT, "chameleon-partitioner-helper"), "--devicegraph", xml],
                         input='{"cmd":"probe"}\n', capture_output=True, text=True, timeout=60)
    return json.loads(res.stdout.splitlines()[-1])["layout"]


class Pages(unittest.TestCase):
    """The plain data the window draws."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.layout = probe(sample(cls.tmp.name))
        cls.dev = {d["name"]: d for d in cls.layout["devices"]}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_sidebar_groups(self):
        entries = cp.sidebar_entries(self.layout)
        heads = [e["title"] for e in entries if e["header"]]
        self.assertEqual(heads, ["In This Computer", "USB & External", "RAID", "LVM Volume Groups", "Btrfs"])
        usb = next(e for e in entries if e.get("name") == "/dev/sdd")
        self.assertEqual(usb["place"], "external")
        self.assertEqual(next(e for e in entries if e.get("name") == "/dev/md0")["place"], "")

    def test_health_dot(self):
        entries = cp.sidebar_entries(self.layout, {"/dev/sda": {"status": "problem", "problems": ["Worn out"]}})
        sda = next(e for e in entries if e.get("name") == "/dev/sda")
        self.assertTrue(sda["problem"])
        self.assertIn("Worn out", sda["tip"])

    def test_system_disk_is_protected(self):
        page = cp.device_page(self.dev["/dev/nvme0n1"])
        root = page["actions"]["/dev/nvme0n1p2"]
        self.assertFalse(root["format"]["ok"])
        self.assertIn("mounted at /", root["format"]["why"])
        self.assertFalse(root["unmount"]["ok"])
        self.assertIn("running system", root["unmount"]["why"])
        self.assertFalse(page["table"]["ok"])
        free = next(k for k in page["actions"] if k.startswith("free:"))
        self.assertTrue(page["actions"][free]["newPartition"]["ok"])
        self.assertEqual(page["actions"]["/dev/nvme0n1p3"]["unmountText"], "Turn Off Swap")
        self.assertEqual(len(page["segments"]), 4)

    def test_encrypted_rows_nest_and_link(self):
        page = cp.device_page(self.dev["/dev/sda"])
        nested = [r for r in page["rows"] if not r["own"]]
        self.assertEqual(nested[0]["key"], "/dev/sda1")          # selecting it selects the partition
        self.assertEqual(nested[0]["depth"], 1)
        self.assertEqual(nested[0]["link"], ["vg", "data"])
        self.assertTrue(page["hasLinks"])
        self.assertIn("part of the volume group", page["actions"]["/dev/sda1"]["format"]["why"])

    def test_raid_page(self):
        page = cp.device_page(self.dev["/dev/md0"], raid=cp.raid_section(self.dev["/dev/md0"], preview=True))
        self.assertIsNone(page["table"])
        self.assertIsNone(page["health"])
        self.assertFalse(page["deleteRaid"]["ok"])              # mounted
        m = page["raid"]["members"][0]
        self.assertTrue(m["replace"]["ok"])
        self.assertFalse(m["remove"]["ok"])

    def test_live_raid_roles(self):
        md = dict(self.dev["/dev/md0"], level="RAID1")
        st = {"up": 1, "total": 2, "action": "", "percent": None, "finish": "", "replacing": False, "state": "active"}
        sec = cp.raid_section(md, st, {"/dev/sdb1": "faulty", "/dev/sdc1": "in_sync"})
        self.assertIn("Degraded", sec["state"])
        self.assertEqual(sec["members"][0]["role"], "failed")
        self.assertTrue(sec["members"][0]["remove"]["ok"])
        self.assertEqual(sec["rows"][0]["colours"][2], "#da4453")

    def test_vg_and_btrfs_pages(self):
        vg = cp.vg_page(self.layout["vgs"][0])
        self.assertTrue(vg["newVolume"]["ok"])
        self.assertFalse(vg["deleteGroup"]["ok"])
        self.assertEqual(vg["segments"][-1]["title"], "Free space")
        fs = cp.btrfs_page(self.layout["btrfs"][0])
        self.assertTrue(any("boots from this" in r["cells"][3] for r in fs["snapshots"]))

    def test_dialog_checks(self):
        self.assertIn("8 characters", cp.content_problem({"fs": "ext4", "encrypt": True, "password": "short",
                                                          "password2": "short"}))
        self.assertIn("different", cp.content_problem({"fs": "ext4", "encrypt": True, "password": "long enough",
                                                       "password2": "long enougH"}))
        self.assertEqual(cp.content_problem({"fs": "", "encrypt": True}), "")     # nothing to encrypt
        self.assertEqual(cp.content_args({"fs": "swap", "label": " s ", "mount": "/x"}),
                         {"fs": "swap", "label": "s", "mount": ""})
        self.assertEqual(cp.size_value({"all": True}, 100), 0)
        self.assertEqual(cp.size_value({"all": False, "amount": "1,5", "unit": "GiB"}, 2**40), int(1.5 * 2**30))
        self.assertEqual(cp.size_value({"all": False, "amount": "9", "unit": "TiB"}, 2**40), 2**40)   # at most all
        self.assertIsNone(cp.size_value({"all": False, "amount": "0", "unit": "GiB"}, 2**40))
        self.assertTrue(cp.name_problem("bad name"))
        self.assertEqual(cp.name_problem("media"), "")
        self.assertEqual(cp.filesystem_choices(usb=True)["rows"][cp.filesystem_choices(usb=True)["current"]]["key"],
                         "exfat")
        s = cp.raid_summary("raid1", [("/dev/a", 2**40, False), ("/dev/b", 2 * 2**40, True)])
        self.assertIn("1.0 TiB", s["text"])
        self.assertTrue(s["erases"])


class Window(unittest.TestCase):
    """The real window, offscreen, on the made-up layout."""

    @classmethod
    def setUpClass(cls):
        from PyQt6.QtCore import QtMsgType, QUrl, qInstallMessageHandler
        from PyQt6.QtQml import QQmlApplicationEngine
        from PyQt6.QtWidgets import QApplication
        cls.messages = []

        def handler(kind, _context, text):
            # our own QML only: Kirigami's toolbar may cancel its own delegates when pages change before a frame
            if kind in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg) and "Main.qml" in text:
                cls.messages.append(text)

        qInstallMessageHandler(handler)
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = QApplication.instance() or QApplication([])
        cls.backend = cp.Backend(sample(cls.tmp.name))
        cls.engine = QQmlApplicationEngine()
        cls.engine.setInitialProperties({"backend": cls.backend})
        cls.engine.load(QUrl.fromLocalFile(cp.qml_file()))
        cls.backend.start()
        cls.wait(lambda: cls.backend.ready)

    @classmethod
    def tearDownClass(cls):
        cls.backend.stop()
        cls.engine.deleteLater()
        cls.tmp.cleanup()

    @classmethod
    def wait(cls, done, seconds=30):
        import time
        end = time.monotonic() + seconds
        while not done() and time.monotonic() < end:
            cls.app.processEvents()
            time.sleep(0.02)
        return done()

    def test_1_loads_without_warnings(self):
        self.assertTrue(self.engine.rootObjects())
        self.assertEqual(self.messages, [])
        self.assertTrue(self.backend.preview)
        self.assertEqual(self.backend.currentName, "/dev/nvme0n1")

    def test_2_dialogs_on_every_page(self):
        # every dialog opens or says why on every kind of page, without an error (a Btrfs page once crashed it)
        for kind, name in (("disk", "/dev/nvme0n1"), ("disk", "/dev/md0"), ("vg", "data"), ("btrfs", "48")):
            self.backend.select(kind, name)
            for dialog in ("newPartition", "newVolume", "format", "mount", "table", "newRaid", "newVg",
                           "addDrive", "replaceDrive"):
                info = self.backend.dialogInfo(dialog)
                self.assertTrue(info.get("title") or info.get("error"), (kind, dialog))
            for change in ("newVolume", "addDrive", "replaceDrive", "removeDrive",
                           "delete", "unmount", "deleteVolume", "format", "mount", "newPartition"):
                self.assertNotEqual(self.backend.plan(change, {}), "", (kind, change))   # nothing chosen yet
        self.assertEqual(self.backend.opsCount, 0)

    def test_2b_in_use_is_refused(self):
        notices = []
        self.backend.notice.connect(lambda title, text, kind: notices.append(text))
        self.backend.select("disk", "/dev/md0")
        self.assertFalse(self.backend.page["deleteRaid"]["ok"])           # the button is off: it's mounted
        self.assertEqual(self.backend.plan("deleteRaid", {}), "")         # and the helper refuses it too
        self.assertTrue(self.wait(lambda: notices))
        self.assertEqual(self.backend.opsCount, 0)

    def test_3_plan_undo(self):
        self.backend.select("vg", "data")
        self.assertIn("name", self.backend.plan("newVolume", {"name": "bad name"}))
        self.assertEqual(self.backend.plan("newVolume", {"name": "games", "all": False, "amount": "10", "unit": "GiB",
                                                         "fs": "ext4", "label": "", "mount": ""}), "")
        self.assertTrue(self.wait(lambda: self.backend.opsCount == 1))
        self.assertIn("games", self.backend.plannedChanges[0])
        self.assertTrue(any(r["cells"][0] == "games" for r in self.backend.page["rows"]))
        self.backend.undo()
        self.assertTrue(self.wait(lambda: self.backend.opsCount == 0))

    def test_4_selection(self):
        self.backend.select("disk", "/dev/nvme0n1")
        self.assertFalse(self.backend.selection["newPartition"]["ok"])
        free = next(s["key"] for s in self.backend.page["segments"] if s["title"] == "Free space")
        self.backend.selectRow(free)
        self.assertTrue(self.backend.selection["newPartition"]["ok"])
        self.assertTrue(self.backend.dialogInfo("newPartition")["maxSize"] > 0)

    def test_5_no_warnings_after_use(self):
        self.assertEqual(self.messages, [])


if __name__ == "__main__":
    unittest.main()
