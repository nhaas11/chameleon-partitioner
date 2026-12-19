# Chameleon Partitioner

See and change your disks: partitions, free space, LVM, RAID, encryption and Btrfs, with the health of each drive, in one window made for openSUSE Tumbleweed, Slowroll and Leap 16.

The window is built with Kirigami, like KDE's own apps, and follows your Plasma colours: your drives on the left, the selected one on the right in rounded cards.

Part of [Chameleon Tweaks](https://github.com/nhaas11/chameleon-tweaks): small, separate apps for everyday system settings.

**Nothing is written until you say so.** Every change is only planned at first: the window shows the result, and you can undo it. **Apply Changes** lists every step that will run, marks the ones that erase data in red, and asks you to confirm.

## What it shows

- **Disks and partitions**: each disk is drawn as a coloured bar, one colour per filesystem, with free space striped. Below it, a table lists every partition with its type, filesystem, label, mount point and how full it is.
- **Inside or plugged in**: drives built into the computer and USB drives are listed in separate groups with different background colours, so a USB stick is never mistaken for an internal disk.
- **Encryption**: LUKS volumes are shown with what's inside them, for example *Encrypted (LUKS2) › LVM: data*.
- **LVM**: each volume group with its logical volumes, free space and physical volumes.
- **RAID**: software RAID (md) arrays with their level, each drive's role (active, hot spare, failed, being replaced) and their live state: healthy, building, degraded or rebuilding, with progress and time left.
- **Btrfs**: subvolumes with their mount points, and Snapper snapshots listed separately, with the one the system boots from marked.
- **Drive health**: serial number, firmware, temperature, hours powered on, wear, reallocated sectors and media errors, read from the drive with smartmontools. Problems are explained in plain words, and a drive with problems gets a red dot in the list. USB drives often can't report health.

Double-click a partition that holds LVM, RAID or Btrfs to jump to it.

## What it changes

- **New partitions** in free space, with a size, filesystem (Btrfs, ext4, XFS, exFAT, FAT32, NTFS or swap), label and mount point. On an old MS-DOS partition table, the fourth partition becomes an extended one, so the rest of the disk stays usable.
- **Format** a partition, a logical volume or a whole device, optionally **encrypted** (LUKS2) with a password.
- **Delete** a partition, and **unmount** a filesystem or turn off swap.
- **New partition table** (GPT or MS-DOS) on a disk, which erases it.
- **Mount points**: where a filesystem appears at startup (saved in /etc/fstab).
- **RAID arrays**: RAID 0, 1, 5, 6 or 10 from whole disks or partitions, with the usable size shown before you create it. Delete an array.
- **Replacing RAID drives**:
  - **Add Drive** adds a hot spare to a healthy array, or rebuilds a degraded one onto the new drive.
  - **Replace Drive** swaps out a drive that still works (for example one that is wearing out). Its data is copied onto the new drive while it keeps working, so the array is protected the whole time (`mdadm --replace`).
  - **Remove Drive** takes out a spare, failed or replaced drive.
- **LVM**: create a volume group from disks, partitions or RAID arrays, create logical volumes in it, and delete them.

New filesystems are yours: you can save files on them without `sudo`. FAT, exFAT and NTFS are mounted with your user as owner; for ext4, XFS and Btrfs the top folder is given to you once it's created.

Buttons that can't be used for the selected row say why when you rest the pointer on them.

Anything that's in use is protected: a partition that is mounted, used as swap, or holds a mounted LVM volume, RAID array or encrypted volume can't be formatted or deleted until you plan an Unmount first. The folders the system needs (/, /home, /boot and the like) can't be unmounted; to change the disk the system runs from, start from a live USB. Network shares are never shown.

## How it works

The window runs as you. Reading and changing disks needs root, so a small helper (`chameleon-partitioner-helper`) is started through polkit, the usual password prompt. It uses [libstorage-ng](https://github.com/openSUSE/libstorage-ng), the same storage library YaST's Partitioner uses: changes are made to libstorage-ng's plan (its "staging" layout), and only **Apply Changes** writes them, with the steps libstorage-ng calculated. Replacing a working RAID drive is the one step libstorage-ng can't do: the helper starts `mdadm --replace` itself after libstorage-ng's steps. Drive health comes from smartmontools.

If YaST's Partitioner is open at the same time, close it first: only one program can use libstorage-ng at a time (and while Chameleon Partitioner is open, YaST's Partitioner can't start).

## Install

From the Chameleon Tweaks app, or once the Chameleon Tweaks repository is added:

    sudo zypper install chameleon-partitioner

Then open **Chameleon Partitioner** from the application menu.

## Run from the source folder

Needs `python3-PyQt6` (on Tumbleweed `python313-PyQt6`), Kirigami (`kf6-kirigami-imports`, `kf6-qqc2-desktop-style`, `qt6-declarative-imports`), `libstorage-ng-python3`, `smartmontools` and `polkit`:

    python3 chameleon_partitioner.py

To try it without root, on a saved disk layout instead of your disks:

    python3 tests/make_sample.py sample.xml
    python3 chameleon_partitioner.py --devicegraph sample.xml

A layout of a real computer can be saved with libstorage-ng's own tool, `sudo /usr/lib/libstorage-ng/utils/probe --save-devicegraph` (package `libstorage-ng-utils`); it writes `devicegraph.xml` in the current folder.

In this preview, changes can be planned and the steps shown, but not applied.

Tests (no root needed, no disk is touched; nothing is ever applied). The window tests open the window offscreen on the made-up layout:

    python3 -m unittest discover -s tests

## Licence

GPL-2.0-only, the same as libstorage-ng. Not an official openSUSE product.
