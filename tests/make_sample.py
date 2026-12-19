#!/usr/bin/python3
# SPDX-License-Identifier: GPL-2.0-only
"""Build a made-up disk layout and save it as a libstorage-ng devicegraph.

Used by the tests and for trying the window without root:
    python3 tests/make_sample.py tests/sample-devicegraph.xml
"""

import sys

import storage as s

GiB = 2**30
MiB = 2**20


def part(pt, name, size_bytes, pid=s.ID_LINUX, ptype=s.PartitionType_PRIMARY):
    """Create partition `name` at the start of its free slot; size 0 = the whole slot."""
    slot = next(x for x in pt.get_unused_partition_slots() if x.name == name)
    region = s.Region(slot.region)
    if size_bytes:
        region.set_length(size_bytes // region.get_block_size())
    p = pt.create_partition(name, region, ptype)
    p.set_id(pid)
    return p


def mount(mountable, path, active=True):
    mp = mountable.create_mount_point(path)
    mp.set_active(active)
    mp.set_in_etc_fstab(True)
    return mp


def build(dg):
    # NVMe system disk: EFI, Btrfs root with subvolumes and snapshots, swap
    nvme = s.Disk.create(dg, "/dev/nvme0n1", 1000 * 1000**3)
    gpt = nvme.create_partition_table(s.PtType_GPT)
    esp = part(gpt, "/dev/nvme0n1p1", 512 * MiB, s.ID_ESP)
    fs = esp.create_blk_filesystem(s.FsType_VFAT)
    mount(fs, "/boot/efi")
    root = part(gpt, "/dev/nvme0n1p2", 880 * GiB)
    btrfs = s.to_btrfs(root.create_blk_filesystem(s.FsType_BTRFS))
    top = btrfs.get_top_level_btrfs_subvolume()
    at = top.create_btrfs_subvolume("@")
    for path, where in (("@/home", "/home"), ("@/var", "/var"), ("@/opt", "/opt"),
                        ("@/root", "/root"), ("@/srv", "/srv"), ("@/usr/local", "/usr/local")):
        sub = at.create_btrfs_subvolume(path)
        mount(sub, where)
        if path == "@/var":
            sub.set_nocow(True)
    snaps = at.create_btrfs_subvolume("@/.snapshots")
    mount(snaps, "/.snapshots")
    for n in (1, 2, 41, 42, 57):
        sub = snaps.create_btrfs_subvolume(f"@/.snapshots/{n}/snapshot")
        if n == 57:
            sub.set_default_btrfs_subvolume()
            mount(sub, "/")
    swap = part(gpt, "/dev/nvme0n1p3", 16 * GiB, s.ID_SWAP)
    fs = swap.create_blk_filesystem(s.FsType_SWAP)
    mount(fs, "swap")

    # 2 TB hard disk: LUKS2 holding an LVM volume group with two volumes, then free space
    sda = s.Disk.create(dg, "/dev/sda", 2000 * 1000**3)
    gpt = sda.create_partition_table(s.PtType_GPT)
    p = part(gpt, "/dev/sda1", 1500 * GiB, s.ID_LVM)
    luks = p.create_encryption("cr_data", s.EncryptionType_LUKS2)
    vg = s.LvmVg.create(dg, "data")
    vg.add_lvm_pv(luks)
    lv = vg.create_lvm_lv("media", s.LvType_NORMAL, 900 * GiB)
    mount(lv.create_blk_filesystem(s.FsType_EXT4), "/srv/media")
    lv = vg.create_lvm_lv("backup", s.LvType_NORMAL, 400 * GiB)
    fs = lv.create_blk_filesystem(s.FsType_XFS)
    fs.set_label("backup")
    mount(fs, "/srv/backup")

    # two 4 TB disks in a RAID 1 mirror
    members = []
    for name in ("/dev/sdb", "/dev/sdc"):
        d = s.Disk.create(dg, name, 4000 * 1000**3)
        gpt = d.create_partition_table(s.PtType_GPT)
        members.append(part(gpt, name + "1", 0, s.ID_RAID))
    md = s.Md.create(dg, "/dev/md0")
    md.set_md_level(s.MdLevel_RAID1)
    for m in members:
        md.add_device(m)
    fs = md.create_blk_filesystem(s.FsType_EXT4)
    fs.set_label("mirror")
    mount(fs, "/mnt/mirror")

    # USB stick, MS-DOS table, exFAT
    usb = s.Disk.create(dg, "/dev/sdd", 64 * 1000**3)
    msdos = usb.create_partition_table(s.PtType_MSDOS)
    p = part(msdos, "/dev/sdd1", 0, s.ID_NTFS)       # type 0x07, also used for exFAT
    fs = p.create_blk_filesystem(s.FsType_EXFAT)
    fs.set_label("STICK")

    # an empty disk with no partition table
    s.Disk.create(dg, "/dev/sde", 500 * 1000**3)

    # a spare 4 TB disk, e.g. to replace a drive of the mirror
    s.Disk.create(dg, "/dev/sdf", 4000 * 1000**3)


def main(path):
    env = s.Environment(True, s.ProbeMode_NONE, s.TargetMode_DIRECT)
    st = s.Storage(env)
    dg = st.get_staging()
    build(dg)
    dg.check()
    dg.save(path)
    # the bindings can't set a disk's transport: mark the stick as USB in the saved XML
    with open(path) as f:
        xml = f.read()
    xml = xml.replace("<name>/dev/sdd</name>", "<name>/dev/sdd</name>\n      <transport>USB</transport>", 1)
    with open(path, "w") as f:
        f.write(xml)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "sample-devicegraph.xml")
