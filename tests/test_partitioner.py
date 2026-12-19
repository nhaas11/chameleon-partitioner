# SPDX-License-Identifier: GPL-2.0-only
"""Tests for the helper (layout description, health summary) and the window's text helpers.

Run from the project folder:  python3 -m unittest discover -s tests
They use a made-up disk layout and need no root; no disk is touched.
"""

import importlib.machinery
import importlib.util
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


def load_helper():
    path = os.path.join(ROOT, "chameleon-partitioner-helper")
    loader = importlib.machinery.SourceFileLoader("cp_helper", path)
    spec = importlib.util.spec_from_loader("cp_helper", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


helper = load_helper()


class Layout(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import make_sample
        cls.tmp = tempfile.TemporaryDirectory()
        cls.xml = os.path.join(cls.tmp.name, "sample.xml")
        make_sample.main(cls.xml)
        st = helper.open_storage(cls.xml)
        cls.layout = helper.describe(st.get_probed())
        cls.dev = {d["name"]: d for d in cls.layout["devices"]}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_devices(self):
        self.assertEqual(sorted(self.dev), ["/dev/md0", "/dev/nvme0n1", "/dev/sda", "/dev/sdb",
                                            "/dev/sdc", "/dev/sdd", "/dev/sde", "/dev/sdf"])
        self.assertEqual(self.layout["devices"][-1]["kind"], "raid")       # disks first

    def test_partitions_and_free_space(self):
        nvme = self.dev["/dev/nvme0n1"]
        self.assertEqual(nvme["pt"], "GPT")
        kinds = [s["kind"] for s in nvme["segments"]]
        self.assertEqual(kinds, ["partition", "partition", "partition", "free"])
        esp, root, swap, free = nvme["segments"]
        self.assertEqual(esp["id"], "EFI System Partition")
        self.assertEqual(esp["content"]["type"], "vfat")
        self.assertEqual(esp["content"]["mount"]["path"], "/boot/efi")
        self.assertEqual(root["content"]["type"], "btrfs")
        self.assertEqual(root["content"]["mount"]["path"], "/")            # from the snapshot subvolume
        self.assertEqual(swap["content"]["type"], "swap")
        starts = [s["start"] for s in nvme["segments"]]
        self.assertEqual(starts, sorted(starts))
        self.assertGreater(free["size"], 30 * 2**30)

    def test_encrypted_lvm(self):
        sda1 = self.dev["/dev/sda"]["segments"][0]
        c = sda1["content"]
        self.assertEqual(c["kind"], "encryption")
        self.assertEqual(c["type"], "luks2")
        self.assertEqual(c["name"], "/dev/mapper/cr_data")
        self.assertEqual(c["content"], {"kind": "lvm-pv", "vg": "data"})
        vg = self.layout["vgs"][0]
        self.assertEqual(vg["name"], "data")
        self.assertEqual(vg["pvs"], ["/dev/mapper/cr_data"])
        self.assertEqual([lv["lv_name"] for lv in vg["lvs"]], ["backup", "media"])
        self.assertEqual(vg["lvs"][0]["content"]["label"], "backup")
        self.assertGreater(vg["free"], 0)

    def test_raid(self):
        md = self.dev["/dev/md0"]
        self.assertEqual(md["level"], "RAID1")
        self.assertEqual(md["members"], ["/dev/sdb1", "/dev/sdc1"])
        self.assertEqual(md["content"]["type"], "ext4")
        self.assertEqual(self.dev["/dev/sdb"]["segments"][0]["content"], {"kind": "raid-member", "raid": "/dev/md0"})

    def test_usb_and_empty(self):
        self.assertEqual(self.dev["/dev/sdd"]["pt"], "MS-DOS")
        self.assertEqual(self.dev["/dev/sdd"]["segments"][0]["content"]["label"], "STICK")
        empty = self.dev["/dev/sde"]
        self.assertIsNone(empty["pt"])
        self.assertIsNone(empty["content"])
        self.assertEqual(empty["segments"], [])

    def test_btrfs(self):
        fs = self.layout["btrfs"][0]
        self.assertEqual(fs["devices"], ["/dev/nvme0n1p2"])
        paths = [s["path"] for s in fs["subvolumes"]]
        snaps = [s["path"] for s in fs["subvolumes"] if s["snapshot"]]
        self.assertEqual(snaps, ["@/.snapshots/1/snapshot", "@/.snapshots/2/snapshot", "@/.snapshots/41/snapshot",
                                 "@/.snapshots/42/snapshot", "@/.snapshots/57/snapshot"])   # natural order
        self.assertIn("@/home", paths)
        default = [s for s in fs["subvolumes"] if s["default"]]
        self.assertEqual(default[0]["path"], "@/.snapshots/57/snapshot")
        self.assertTrue(next(s for s in fs["subvolumes"] if s["path"] == "@/var")["nocow"])

    def test_json_serialisable(self):
        json.dumps(self.layout)

    def test_helper_process(self):
        """The helper speaks JSON lines and keeps stray output off stdout."""
        exe = os.path.join(ROOT, "chameleon-partitioner-helper")
        res = subprocess.run([sys.executable, exe, "--devicegraph", self.xml],
                             input='not json\n{"cmd":"probe"}\n{"cmd":"health","disk":"/dev/sda"}\n{"cmd":"x"}\n',
                             capture_output=True, text=True, timeout=60)
        lines = [json.loads(line) for line in res.stdout.splitlines()]
        self.assertTrue(lines[0]["hello"])
        self.assertFalse(lines[1]["ok"])                       # the bad line
        self.assertTrue(lines[2]["ok"])
        self.assertTrue(lines[2]["layout"]["preview"])
        self.assertFalse(lines[3]["health"]["available"])
        self.assertEqual(lines[4]["error"], "unknown request")

    def test_helper_refuses_without_root(self):
        if os.geteuid() == 0:
            self.skipTest("running as root")
        exe = os.path.join(ROOT, "chameleon-partitioner-helper")
        res = subprocess.run([sys.executable, exe], input="", capture_output=True, text=True, timeout=30)
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stdout, "")


class Planning(unittest.TestCase):
    """Planned changes on the made-up layout. Nothing is ever committed here."""

    @classmethod
    def setUpClass(cls):
        import make_sample
        cls.tmp = tempfile.TemporaryDirectory()
        cls.xml = os.path.join(cls.tmp.name, "sample.xml")
        make_sample.main(cls.xml)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        os.environ.pop("PKEXEC_UID", None)
        helper.LIVE = False              # don't read this machine's real arrays from /sys
        self.st = helper.open_storage(self.xml)
        self.pl = helper.Planner(self.st)

    def layout(self):
        return {d["name"]: d for d in helper.describe(self.st.get_staging())["devices"]}

    def refused(self, op, args, words):
        with self.assertRaises(helper.Refused) as cm:
            self.pl.run(op, args)
        self.assertIn(words, str(cm.exception))

    def test_in_use_is_refused(self):
        self.refused("delete_partition", {"name": "/dev/nvme0n1p2"}, "mounted at /.")
        self.refused("format", {"name": "/dev/nvme0n1p3", "fs": "ext4"}, "in use as swap")
        self.refused("new_partition_table", {"disk": "/dev/nvme0n1"}, "mounted at /")
        self.refused("delete_partition", {"name": "/dev/sda1"}, "mounted at /srv/")      # LVM inside LUKS
        self.refused("format", {"name": "/dev/md0", "fs": "xfs"}, "mounted at /mnt/mirror")
        self.refused("new_partition_table", {"disk": "/dev/sdb"}, "mounted at /mnt/mirror")  # RAID member
        self.assertEqual(self.pl.ops, [])
        self.assertEqual(self.pl.actions(), [])

    def test_mount_points_checked(self):
        free = next(s for s in self.layout()["/dev/sda"]["segments"] if s["kind"] == "free")
        base = {"disk": "/dev/sda", "start": free["start"], "size": 2**30, "fs": "ext4"}
        for bad in ("/usr", "/", "/etc/x", "relative", "/a b", "/x/../etc", "/data/"):
            self.refused("create_partition", dict(base, mount=bad), "")
        self.refused("create_partition", dict(base, mount="/srv/media"), "already used")
        self.assertEqual(self.pl.ops, [])
        self.pl.run("create_partition", dict(base, mount="/data"))
        self.refused("create_partition", dict(base, start=free["start"] + 2 * 2**30, mount="/data"), "already used")

    def test_create_format_delete_and_actions(self):
        free = next(s for s in self.layout()["/dev/sda"]["segments"] if s["kind"] == "free")
        self.pl.run("create_partition", {"disk": "/dev/sda", "start": free["start"], "size": 100 * 2**30,
                                         "fs": "ext4", "label": "games", "mount": "/data/games"})
        new = self.layout()["/dev/sda"]["segments"][1]
        self.assertEqual(new["name"], "/dev/sda2")
        self.assertTrue(new["new"])
        self.assertEqual(new["size"], 100 * 2**30)
        self.assertEqual(new["start"] % 2**20, 0)                       # aligned
        self.pl.run("format", {"name": "/dev/sdd1", "fs": "vfat", "label": "USB"})
        self.pl.run("delete_partition", {"name": "/dev/sdd1"})
        actions = self.pl.actions()
        self.assertIn("Create partition /dev/sda2 (100.00 GiB)", actions)
        self.assertTrue(any(a.startswith("Delete") and "/dev/sdd1" in a for a in actions))
        self.assertTrue(any("/etc/fstab" in a for a in actions))
        self.assertEqual(len(self.pl.ops), 3)

    def test_undo_and_discard(self):
        self.pl.run("new_partition_table", {"disk": "/dev/sde", "type": "gpt"})
        self.pl.run("create_partition", {"disk": "/dev/sde", "start": 2**20, "size": 0, "fs": "xfs"})
        self.assertEqual(self.layout()["/dev/sde"]["segments"][0]["content"]["type"], "xfs")
        self.pl.undo_last()
        self.assertEqual(self.layout()["/dev/sde"]["pt"], "GPT")
        self.assertEqual(self.layout()["/dev/sde"]["segments"][0]["kind"], "free")
        self.pl.discard()
        self.assertIsNone(self.layout()["/dev/sde"]["pt"])
        self.assertEqual(self.pl.actions(), [])
        self.pl.undo_last()                                              # nothing left: no error

    def test_failed_change_leaves_plan_alone(self):
        self.pl.run("new_partition_table", {"disk": "/dev/sde", "type": "gpt"})
        self.refused("create_partition", {"disk": "/dev/sde", "start": 2**20, "size": 0, "fs": "vfat",
                                          "label": "MUCH TOO LONG LABEL"}, "too long")
        self.assertEqual(len(self.pl.ops), 1)
        self.assertEqual(self.layout()["/dev/sde"]["segments"][0]["kind"], "free")

    def test_msdos_extended(self):
        self.pl.run("new_partition_table", {"disk": "/dev/sde", "type": "msdos"})
        for _ in range(5):
            free = next(s for s in self.layout()["/dev/sde"]["segments"] if s["kind"] == "free" and s["possible"])
            self.pl.run("create_partition", {"disk": "/dev/sde", "start": free["start"], "size": 2**30, "fs": "ext4"})
        segs = [s for s in self.layout()["/dev/sde"]["segments"] if s["kind"] == "partition"]
        self.assertEqual([s["type"] for s in segs], ["primary"] * 3 + ["extended", "logical", "logical"])

    def test_owner(self):
        os.environ["PKEXEC_UID"] = str(os.getuid() or 1000)
        try:
            self.pl.run("new_partition_table", {"disk": "/dev/sde", "type": "gpt"})
            self.pl.run("create_partition", {"disk": "/dev/sde", "start": 2**20, "size": 2**30, "fs": "exfat",
                                             "mount": "/mnt/share"})
            self.pl.run("create_partition", {"disk": "/dev/sde", "start": 2 * 2**30, "size": 0, "fs": "ext4",
                                             "mount": "/data"})
            fs = helper.storage.BlkDevice.find_by_name(self.st.get_staging(), "/dev/sde1").get_blk_filesystem()
            opts = list(fs.get_mount_point().get_mount_options())
            self.assertIn(f"uid={os.environ['PKEXEC_UID']}", opts)
            self.assertEqual(self.pl.new_owner_paths(), ["/data"])
            self.pl.undo_last()
            self.assertEqual(self.pl.new_owner_paths(), [])
        finally:
            os.environ.pop("PKEXEC_UID", None)

    def test_set_mount(self):
        self.pl.run("format", {"name": "/dev/sdd1", "fs": "ntfs", "mount": "/mnt/win"})
        self.pl.run("set_mount", {"name": "/dev/sdd1", "mount": "/mnt/w2"})
        self.assertTrue(any("/mnt/w2" in a for a in self.pl.actions()))
        self.pl.run("set_mount", {"name": "/dev/sdd1", "mount": ""})
        self.assertFalse(any("fstab" in a for a in self.pl.actions()))
        self.refused("set_mount", {"name": "/dev/nvme0n1p1", "mount": "/mnt/x"}, "mounted at /boot/efi")

    def test_two_free_areas(self):
        """Deleting a partition between others leaves several free areas (real-disk bug in A3)."""
        self.pl.run("new_partition_table", {"disk": "/dev/sde", "type": "gpt"})
        for _ in range(3):
            free = next(s for s in self.layout()["/dev/sde"]["segments"] if s["kind"] == "free")
            self.pl.run("create_partition", {"disk": "/dev/sde", "start": free["start"], "size": 2**30, "fs": "ext4"})
        self.pl.run("delete_partition", {"name": "/dev/sde3"})
        self.pl.run("delete_partition", {"name": "/dev/sde1"})
        segs = self.layout()["/dev/sde"]["segments"]
        self.assertEqual([s["kind"] for s in segs], ["free", "partition", "free"])
        # planned (not yet existing) partitions are renumbered by libstorage-ng
        self.assertEqual(segs[1]["name"], "/dev/sde1")

    def test_unmount_then_delete(self):
        self.refused("delete_partition", {"name": "/dev/sda1"}, "Plan an Unmount first")
        self.pl.run("unmount", {"name": "/dev/data/media"})
        self.refused("delete_partition", {"name": "/dev/sda1"}, "mounted at /srv/backup")
        self.pl.run("unmount", {"name": "/dev/data/backup"})
        self.pl.run("delete_partition", {"name": "/dev/sda1"})
        actions = self.pl.actions()
        unmounts = [i for i, a in enumerate(actions) if a.startswith("Unmount")]
        deletes = [i for i, a in enumerate(actions) if a.startswith("Delete partition")]
        self.assertEqual(len(unmounts), 2)
        self.assertLess(max(unmounts), min(deletes))                # unmount before delete
        self.refused("unmount", {"name": "/dev/nvme0n1p1"}, "running system")
        self.refused("unmount", {"name": "/dev/sdd1"}, "isn't mounted")

    def test_swap_off(self):
        self.pl.run("unmount", {"name": "/dev/nvme0n1p3"})
        self.assertEqual(self.pl.ops[-1], "Turn off swap on /dev/nvme0n1p3")
        self.pl.run("format", {"name": "/dev/nvme0n1p3", "fs": "ext4"})

    def test_raid_lvm_encryption(self):
        self.refused("create_raid", {"level": "raid5", "devices": ["/dev/sde", "/dev/sdd"]}, "at least 3")
        self.refused("create_raid", {"level": "raid1", "devices": ["/dev/sde", "/dev/sdb1"]}, "mounted at /mnt/mirror")
        self.refused("create_raid", {"level": "raid1", "devices": ["/dev/sde", "/dev/sde"]}, "only be used once")
        self.pl.run("create_raid", {"level": "raid1", "devices": ["/dev/sde", "/dev/sdd"], "fs": ""})
        md = next(d for d in self.layout().values() if d["kind"] == "raid" and d["new"])
        self.assertEqual(md["members"], ["/dev/sdd", "/dev/sde"])
        self.refused("create_vg", {"name": "data", "devices": [md["name"]]}, "already a volume group")
        self.refused("create_vg", {"name": "bad name", "devices": [md["name"]]}, "volume group name")
        self.pl.run("create_vg", {"name": "tank", "devices": [md["name"]]})
        self.refused("create_lv", {"vg": "tank", "name": "x", "fs": "ext4", "password": "short"}, "at least 8")
        secret = "correct horse battery"
        self.pl.run("create_lv", {"vg": "tank", "name": "photos", "size": 10 * 2**30, "fs": "ext4",
                                  "mount": "/data/photos", "password": secret})
        self.pl.run("create_lv", {"vg": "tank", "name": "music", "size": 0, "fs": "xfs"})
        self.refused("create_lv", {"vg": "tank", "name": "more", "fs": "xfs"}, "no free space")
        layout = helper.describe(self.st.get_staging())
        tank = next(v for v in layout["vgs"] if v["name"] == "tank")
        photos = next(lv for lv in tank["lvs"] if lv["lv_name"] == "photos")
        self.assertEqual(photos["content"]["kind"], "encryption")
        self.assertEqual(photos["content"]["name"], "/dev/mapper/cr_tank_photos")
        actions = self.pl.actions()
        self.assertTrue(any("/etc/crypttab" in a for a in actions))       # mounted at startup: crypttab
        self.assertTrue(any("mdadm.conf" in a for a in actions))
        blob = json.dumps([layout, self.pl.ops, actions])
        self.assertNotIn(secret, blob)
        # take it down again, in plan only
        self.pl.run("delete_lv", {"name": "/dev/tank/music"})
        self.pl.run("delete_vg", {"name": "tank"})
        self.pl.run("delete_raid", {"name": md["name"]})
        self.assertFalse(any(d["kind"] == "raid" and d["new"] for d in self.layout().values()))
        self.assertEqual(self.pl.actions(), [a for a in self.pl.actions() if "/dev/sde" in a or "sdd" in a])

    def test_raid_add_and_remove_drive(self):
        self.refused("add_raid_device", {"raid": "/dev/md0", "device": "/dev/sde"}, "smaller")
        self.refused("remove_raid_device", {"raid": "/dev/md0", "device": "/dev/sdb1"}, "active drive")
        self.pl.run("add_raid_device", {"raid": "/dev/md0", "device": "/dev/sdf", "spare": True})
        md = self.layout()["/dev/md0"]
        roles = {r["name"]: r for r in md["member_roles"]}
        self.assertEqual(roles["/dev/sdf"]["role"], "spare")
        self.assertTrue(roles["/dev/sdf"]["new"])
        self.assertEqual(self.pl.actions(), ["Add /dev/sdf to /dev/md0"])
        self.pl.run("remove_raid_device", {"raid": "/dev/md0", "device": "/dev/sdf"})   # planned: can be taken back
        self.assertEqual(self.pl.actions(), [])
        self.pl.run("add_raid_device", {"raid": "/dev/md0", "device": "/dev/sdf"})
        self.assertEqual(self.pl.ops[-1], "Add sdf to /dev/md0")

    def test_delete_what_a_deleted_volume_group_sat_on(self):
        # mounted volumes on sda1 (LUKS > LVM "data"): unmount, delete the group, then what it sat on
        self.refused("delete_partition", {"name": "/dev/sda1"}, "mounted at")
        for lv in ("/dev/data/media", "/dev/data/backup"):
            self.pl.run("unmount", {"name": lv})
        self.pl.run("delete_vg", {"name": "data"})
        self.pl.run("delete_partition", {"name": "/dev/sda1"})
        self.assertTrue(any(a.startswith("Unmount") for a in self.pl.actions()))

    def test_raid_replace_drive(self):
        self.refused("replace_raid_device", {"raid": "/dev/md0", "old": "/dev/sdb1", "new": "/dev/sde"}, "smaller")
        self.refused("replace_raid_device", {"raid": "/dev/md0", "old": "/dev/sdf", "new": "/dev/sdb1"},
                     "isn't a working drive")
        self.pl.run("replace_raid_device", {"raid": "/dev/md0", "old": "/dev/sdb1", "new": "/dev/sdf"})
        self.assertEqual(self.pl.ops, ["Replace sdb1 in /dev/md0 with sdf (added as a spare first)"])
        roles = {r["name"]: r for r in self.layout()["/dev/md0"]["member_roles"]}
        self.assertEqual(roles["/dev/sdf"]["role"], "spare")
        actions = self.pl.actions()
        self.assertEqual(actions[0], "Add /dev/sdf to /dev/md0")
        self.assertTrue(actions[-1].startswith("Copy /dev/sdb1 onto /dev/sdf in /dev/md0"))
        self.assertFalse(self.cp_destructive(actions[-1]))
        self.assertEqual(self.pl.replacements(), [{"raid": "/dev/md0", "old": "/dev/sdb1", "new": "/dev/sdf"}])
        # the drives of a planned replacement are locked until it's undone
        self.refused("replace_raid_device", {"raid": "/dev/md0", "old": "/dev/sdb1", "new": "/dev/sdc1"},
                     "already part of a planned replacement")
        self.refused("remove_raid_device", {"raid": "/dev/md0", "device": "/dev/sdf"}, "planned replacement")
        self.pl.undo_last()
        self.assertEqual((self.pl.ops, self.pl.actions(), self.pl.replacements()), ([], [], []))
        # an existing spare is used as it is: only the mdadm step
        self.pl.run("add_raid_device", {"raid": "/dev/md0", "device": "/dev/sdf", "spare": True})
        applied = os.path.join(self.tmp.name, "spare.xml")
        self.st.get_staging().save(applied)      # pretend that was applied: sdf is a real spare now
        self.st = helper.open_storage(applied)
        self.pl = helper.Planner(self.st)
        self.pl.run("replace_raid_device", {"raid": "/dev/md0", "old": "/dev/sdc1", "new": "/dev/sdf"})
        self.assertEqual(self.pl.ops, ["Replace sdc1 in /dev/md0 with sdf"])
        self.assertEqual(len(self.pl.actions()), 1, self.pl.actions())
        self.pl.discard()
        self.assertEqual(self.pl.replacements(), [])

    @staticmethod
    def cp_destructive(action):
        sys.path.insert(0, ROOT)
        import chameleon_partitioner
        return chameleon_partitioner.is_destructive(action)

    def test_encrypted_without_mount_not_in_crypttab(self):
        self.pl.run("format", {"name": "/dev/sdd1", "fs": "ext4", "password": "long enough pw"})
        self.assertFalse(any("crypttab" in a for a in self.pl.actions()))

    def test_commit_refused_in_preview(self):
        exe = os.path.join(ROOT, "chameleon-partitioner-helper")
        res = subprocess.run([sys.executable, exe, "--devicegraph", self.xml],
                             input='{"cmd":"probe"}\n{"cmd":"commit","confirm":true}\n'
                                   '{"cmd":"change","op":"new_partition_table","args":{"disk":"/dev/sde"}}\n'
                                   '{"cmd":"commit","confirm":true}\n{"cmd":"commit"}\n',
                             capture_output=True, text=True, timeout=60)
        lines = [json.loads(line) for line in res.stdout.splitlines()]
        self.assertIn("no changes", lines[2]["message"])
        self.assertEqual(lines[3]["ops"], ["New GPT partition table on /dev/sde (erases it)"])
        self.assertIn("preview", lines[4]["message"])
        self.assertFalse(lines[5]["ok"])


NVME_SMART = {
    "smart_support": {"available": True, "enabled": True},
    "smart_status": {"passed": True, "nvme": {"value": 0}},
    "temperature": {"current": 41},
    "power_on_time": {"hours": 8760},
    "nvme_smart_health_information_log": {
        "critical_warning": 0, "available_spare": 100, "available_spare_threshold": 10,
        "percentage_used": 3, "data_units_written": 20000000, "media_errors": 0,
    },
}

ATA_FAILING = {
    "smart_support": {"available": True, "enabled": True},
    "smart_status": {"passed": True},
    "temperature": {"current": 35},
    "power_on_time": {"hours": 40000},
    "ata_smart_attributes": {"table": [
        {"id": 5, "name": "Reallocated_Sector_Ct", "value": 100, "raw": {"value": 8}},
        {"id": 197, "name": "Current_Pending_Sector", "value": 100, "raw": {"value": 0}},
        {"id": 198, "name": "Offline_Uncorrectable", "value": 100, "raw": {"value": 0}},
        {"id": 177, "name": "Wear_Leveling_Count", "value": 93, "raw": {"value": 70}},
    ]},
}


class Health(unittest.TestCase):
    def test_nvme_good(self):
        h = helper.summarise_smart(NVME_SMART)
        self.assertTrue(h["available"])
        self.assertEqual(h["status"], "good")
        facts = dict(h["facts"])
        self.assertEqual(facts["Temperature"], "41 °C")
        self.assertEqual(facts["Wear"], "3% of rated life used")
        self.assertIn("1.0 years", facts["Powered on"])
        self.assertEqual(facts["Written"], "9.3 TiB")
        self.assertNotIn("Serial number", facts)          # none in the data: no empty row

    def test_serial_number(self):
        h = helper.summarise_smart(dict(NVME_SMART, serial_number="S4EWNX0R123456", firmware_version="2B2QEXM7"))
        self.assertEqual(h["facts"][:2], [("Serial number", "S4EWNX0R123456"), ("Firmware", "2B2QEXM7")])
        h = helper.summarise_smart({"serial_number": "ABC123", "smart_support": {"available": False}})
        self.assertFalse(h["available"])
        self.assertEqual(h["facts"], [("Serial number", "ABC123")])     # shown even without health data

    def test_ata_reallocated(self):
        h = helper.summarise_smart(ATA_FAILING)
        self.assertEqual(h["status"], "problem")
        self.assertIn("Reallocated sectors: 8", h["problems"][0])
        self.assertEqual(dict(h["facts"])["Life left"], "93%")

    def test_failed_self_assessment(self):
        h = helper.summarise_smart(dict(NVME_SMART, smart_status={"passed": False}))
        self.assertEqual(h["status"], "problem")
        self.assertIn("FAILED", h["problems"][0])

    def test_nvme_worn_and_errors(self):
        log = dict(NVME_SMART["nvme_smart_health_information_log"], percentage_used=95, media_errors=12,
                   available_spare=5)
        h = helper.summarise_smart(dict(NVME_SMART, nvme_smart_health_information_log=log))
        self.assertEqual(len(h["problems"]), 3)

    def test_usb_without_smart(self):
        h = helper.summarise_smart({"smart_support": {"available": False}})
        self.assertFalse(h["available"])
        self.assertIn("USB", h["reason"])
        h = helper.summarise_smart({"smartctl": {"messages": [{"string": "Unknown USB bridge"}]}})
        self.assertFalse(h["available"])
        self.assertEqual(h["reason"], "Unknown USB bridge")

    def test_unknown_disk_not_queried(self):
        h = helper.disk_health("/dev/sda; rm -rf /", {"/dev/sda"})
        self.assertEqual(h["reason"], "Unknown disk.")


class WindowText(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import chameleon_partitioner as cp
        cls.cp = cp

    def test_sizes(self):
        self.assertEqual(self.cp.human_size(512 * 2**20), "512 MiB")
        self.assertEqual(self.cp.human_size(1000 * 1000**3), "931 GiB")
        self.assertEqual(self.cp.human_size(16 * 2**30), "16.0 GiB")
        self.assertEqual(self.cp.human_size(2000 * 1000**3), "1.8 TiB")

    def test_content_text(self):
        t = self.cp.content_text
        self.assertEqual(t({"kind": "filesystem", "type": "btrfs"}), "Btrfs")
        self.assertEqual(t({"kind": "encryption", "type": "luks2", "content": {"kind": "lvm-pv", "vg": "data"}}),
                         "Encrypted (LUKS2) › LVM: data")
        self.assertEqual(t({"kind": "encryption", "type": "luks1", "content": None}), "Encrypted (LUKS1)")
        self.assertEqual(t({"kind": "raid-member", "raid": "/dev/md0"}), "RAID: md0")
        self.assertEqual(t(None), "")

    def test_colours_follow_encryption(self):
        c = {"kind": "encryption", "type": "luks2", "content": {"kind": "filesystem", "type": "ext4"}}
        self.assertEqual(self.cp.content_colour(c), self.cp.COLOURS["ext4"])

    def test_disk_titles(self):
        d = {"kind": "disk", "name": "/dev/nvme0n1", "model": "", "nvme": True}
        self.assertEqual(self.cp.disk_title(d), "NVMe SSD")
        d = {"kind": "disk", "name": "/dev/sdb", "model": "", "transport": "USB"}
        self.assertEqual(self.cp.disk_kind_text(d), "USB drive")
        self.assertEqual(self.cp.disk_title({"kind": "raid", "name": "/dev/md0", "model": ""}), "RAID md0")

    def test_internal_and_external_drives(self):
        usb = {"kind": "disk", "transport": "USB"}
        inside = {"kind": "disk", "transport": "PCIe"}
        self.assertTrue(self.cp.is_external(usb))
        self.assertFalse(self.cp.is_external(inside))
        self.assertFalse(self.cp.is_external({"kind": "raid"}))
        self.assertNotEqual(self.cp.place_tint(usb)[0], self.cp.place_tint(inside)[0])
        self.assertEqual(self.cp.place_tint(inside)[1], "Inside this computer")
        self.assertIsNone(self.cp.place_tint({"kind": "raid"})[0])

    def test_mdstat(self):
        text = """Personalities : [raid1] [raid6] [raid10]
md2 : active raid10 sdm[3] sdc[2] sdl[1] sdj[0]
      976772096 blocks super 1.0 512K chunks 2 near-copies [4/4] [UUUU]
      [>....................]  resync =  0.2% (2836224/976772096) finish=191.4min speed=84769K/sec

md1 : active raid1 sdb[0]
      250058944 blocks super 1.0 [2/1] [U_]

md0 : active raid6 sdi[4] sdh[3] sdg[2] sdf[1] sdd[0]
      1500321792 blocks super 1.0 level 6, 512k chunk, algorithm 2 [5/5] [UUUUU]

unused devices: <none>
"""
        st = self.cp.parse_mdstat(text)
        self.assertEqual(st["/dev/md2"]["action"], "resync")
        self.assertEqual(st["/dev/md2"]["percent"], 0.2)
        self.assertIn("3 h 11 min", self.cp.raid_status_text(st["/dev/md2"])[0])
        self.assertIn("Degraded: 1 of 2", self.cp.raid_status_text(st["/dev/md1"])[0])
        self.assertIn("Healthy", self.cp.raid_status_text(st["/dev/md0"])[0])
        replacing = self.cp.parse_mdstat("""md0 : active raid6 sdk[5](R) sdi[4] sdh[3] sdg[2] sdf[1] sdd[0]
      1500321792 blocks super 1.0 level 6, 512k chunk, algorithm 2 [5/5] [UUUUU]
      [==>..................]  recovery = 12.5% (62513408/500107264) finish=95.0min speed=76764K/sec
""")["/dev/md0"]
        self.assertIn("Copying onto the replacement drive: 12.5%", self.cp.raid_status_text(replacing)[0])

    def test_preview_hides_usage(self):
        self.cp.PREVIEW = True
        try:
            self.assertIsNone(self.cp.usage({"path": "/", "active": True}))
        finally:
            self.cp.PREVIEW = False
        self.assertIsNotNone(self.cp.usage({"path": "/", "active": True}))


class ModelNames(unittest.TestCase):
    class Fake:
        def __init__(self, ids):
            self.ids = ids

        def get_udev_ids(self):
            return self.ids

    def test_models(self):
        m = helper.model_from_udev
        self.assertEqual(m(self.Fake(["nvme-eui.0025385", "nvme-Samsung_SSD_970_EVO_1TB_S467NX0M123456"])),
                         "Samsung SSD 970 EVO 1TB")
        self.assertEqual(m(self.Fake(["ata-WDC_WD40EFRX-68N32N0_WD-WCC7K1234567", "wwn-0x50014ee"])),
                         "WDC WD40EFRX-68N32N0")
        self.assertEqual(m(self.Fake([])), "")


if __name__ == "__main__":
    unittest.main()
