"""
disk_kind.py -- what kind of disk a path lives on, and what that means for
how hard a run should read it.

The parallel carve splits the image into stripes and reads them all at
once. On an SSD that is how the run goes fast. On a spinning disk every
worker pulls the heads to its own part of the platter, and sixteen workers
spend their time seeking rather than reading -- a run that should take
hours takes days (seen on a 500 GB E01 on a 22 TB hard drive,
v2026.12.348). Nothing told the examiner, and the Auto worker count was
the same for both.

Windows answers "does this disk pay a seek penalty?" directly
(IOCTL_STORAGE_QUERY_PROPERTY, StorageDeviceSeekPenaltyProperty), without
administrator rights. Linux answers through /sys/block/<disk>/queue/
rotational. Anything else -- macOS, a network share, a path that cannot be
traced to a disk -- is "unknown", and unknown changes nothing: the run
carves as it always has.

Every answer here is advice about speed, never about evidence: nothing in
this module decides what a run finds.
"""

from __future__ import annotations

import os
import sys
from typing import Optional

from fme.engines.engine_common import LOG

# Workers for a spinning source. One worker scans about 30 MiB/s; four ask
# about 120 MiB/s, which one hard drive can feed with the 16 MiB reads the
# carve makes (a seek costs ~12 ms against ~64 ms of reading). Past that the
# heads spend more time moving than reading.
SPINNING_WORKERS = 4

def _existing(path: str) -> str:
    """The path, or the nearest folder above it that exists (an output
    folder is often asked about before it is made)."""
    path = os.path.abspath(path)
    while path and not os.path.exists(path):
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return path


# --------------------------------------------------------------------------
# Linux: /sys/dev/block/<major>:<minor>
# --------------------------------------------------------------------------
def _linux_disk_dir(path: str, sys_root: str = "/sys") -> Optional[str]:
    """The /sys/block folder of the whole disk a path is on, or None."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    import stat as _stat
    dev = st.st_rdev if _stat.S_ISBLK(st.st_mode) else st.st_dev
    major, minor = os.major(dev), os.minor(dev)
    if major == 0:          # tmpfs, overlay, NFS: no block device behind it
        return None
    link = os.path.join(sys_root, "dev", "block", f"{major}:{minor}")
    try:
        here = os.path.realpath(link)
    except OSError:
        return None
    if not os.path.isdir(here):
        return None
    # A partition's folder sits inside its disk's, and has no queue/ of
    # its own.
    if os.path.exists(os.path.join(here, "partition")):
        here = os.path.dirname(here)
    return here


def _linux_rotational(path: str, sys_root: str = "/sys") -> tuple:
    disk = _linux_disk_dir(path, sys_root)
    if disk is None:
        return None, None
    try:
        with open(os.path.join(disk, "queue", "rotational"), encoding="ascii") as fh:
            flag = fh.read().strip()
    except OSError:
        return None, (os.path.basename(disk),)
    name = os.path.basename(disk)
    if flag not in ("0", "1"):
        return None, (name,)
    # Devices whose flag is not about a disk: a virtual machine's virtio and
    # Xen disks say "rotational" whatever is underneath them; loop, device-
    # mapper and md devices pass on a flag of their own; and a USB bridge
    # calls a flash stick or an SSD in an enclosure rotational. Unknown, so
    # they change nothing, rather than a wrong answer.
    if name.startswith(("vd", "xvd", "loop", "dm-", "md")) or "/usb" in disk:
        return None, (name,)
    return flag == "1", (name,)


# --------------------------------------------------------------------------
# Windows: DeviceIoControl
# --------------------------------------------------------------------------
_IOCTL_STORAGE_QUERY_PROPERTY = 0x002D1400
_IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS = 0x00560000
_STORAGE_DEVICE_SEEK_PENALTY_PROPERTY = 7
_PROPERTY_STANDARD_QUERY = 0
_MAX_EXTENTS = 32


def _win_open(device: str):
    """A handle to a device opened for queries only (no read access, so no
    administrator rights needed), or None."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                                wintypes.HANDLE]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = k32.CreateFileW(device, 0, 3, None, 3, 0, None)  # share r/w, OPEN_EXISTING
    if handle in (None, wintypes.HANDLE(-1).value):
        return None, k32
    return handle, k32


def _win_ioctl(k32, handle, code: int, inbuf, outbuf) -> bool:
    import ctypes
    from ctypes import wintypes
    k32.DeviceIoControl.restype = wintypes.BOOL
    k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID,
                                    wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                    ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    got = wintypes.DWORD(0)
    return bool(k32.DeviceIoControl(
        handle, code,
        ctypes.byref(inbuf) if inbuf is not None else None,
        ctypes.sizeof(inbuf) if inbuf is not None else 0,
        ctypes.byref(outbuf), ctypes.sizeof(outbuf), ctypes.byref(got), None))


def _win_seek_penalty(physical: str) -> Optional[bool]:
    import ctypes
    from ctypes import wintypes

    class Query(ctypes.Structure):
        _fields_ = [("PropertyId", ctypes.c_int), ("QueryType", ctypes.c_int),
                    ("AdditionalParameters", ctypes.c_ubyte * 1)]

    class Penalty(ctypes.Structure):
        _fields_ = [("Version", wintypes.DWORD), ("Size", wintypes.DWORD),
                    ("IncursSeekPenalty", ctypes.c_ubyte)]

    handle, k32 = _win_open(physical)
    if handle is None:
        return None
    try:
        query = Query(_STORAGE_DEVICE_SEEK_PENALTY_PROPERTY, _PROPERTY_STANDARD_QUERY)
        answer = Penalty()
        if not _win_ioctl(k32, handle, _IOCTL_STORAGE_QUERY_PROPERTY, query, answer):
            return None
        if answer.Size < 9:     # the driver did not fill in the flag
            return None
        return bool(answer.IncursSeekPenalty)
    finally:
        k32.CloseHandle(handle)


def _win_disks_of(path: str) -> list:
    """The physical disk numbers the volume holding `path` sits on."""
    import ctypes
    from ctypes import wintypes
    import re
    m = re.match(r"^(?:\\\\[.?]\\|//[.?]/)PhysicalDrive(\d+)$", path, re.I)
    if m:
        return [int(m.group(1))]
    m = re.match(r"^(?:\\\\[.?]\\|//[.?]/)([A-Za-z]):?\\?$", path)
    if m:
        path = m.group(1) + ":\\"
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetVolumePathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    k32.GetVolumeNameForVolumeMountPointW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR,
                                                      wintypes.DWORD]
    mount = ctypes.create_unicode_buffer(1024)
    if not k32.GetVolumePathNameW(_existing(path), mount, 1024):
        return []
    volume = ctypes.create_unicode_buffer(1024)
    if not k32.GetVolumeNameForVolumeMountPointW(mount.value, volume, 1024):
        return []               # a network share, or a SUBST'd folder
    device = volume.value.rstrip("\\")

    class Extent(ctypes.Structure):
        _fields_ = [("DiskNumber", wintypes.DWORD), ("StartingOffset", ctypes.c_longlong),
                    ("ExtentLength", ctypes.c_longlong)]

    class Extents(ctypes.Structure):
        _fields_ = [("NumberOfDiskExtents", wintypes.DWORD),
                    ("Extents", Extent * _MAX_EXTENTS)]

    handle, k32b = _win_open(device)
    if handle is None:
        return []
    try:
        answer = Extents()
        if not _win_ioctl(k32b, handle, _IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS, None, answer):
            return []
        count = min(answer.NumberOfDiskExtents, _MAX_EXTENTS)
        return sorted({answer.Extents[i].DiskNumber for i in range(count)})
    finally:
        k32b.CloseHandle(handle)


def _windows(path: str) -> tuple:
    disks = _win_disks_of(path)
    if not disks:
        return None, None
    answers = [_win_seek_penalty(rf"\\.\PhysicalDrive{n}") for n in disks]
    ident = tuple(f"PhysicalDrive{n}" for n in disks)
    # A volume spanning a hard drive is as slow as the hard drive.
    if any(a is True for a in answers):
        return True, ident
    if answers and all(a is False for a in answers):
        return False, ident
    return None, ident


# --------------------------------------------------------------------------
def probe(path: str) -> tuple:
    """(spinning, disk) for the disk under `path`.

    spinning is True, False, or None for "could not tell"; disk is a tuple
    naming the physical disk(s) the path is on (or None), so two paths can
    be compared. Never raises.
    """
    # Not cached: a drive letter can move to another disk between runs, and
    # asking costs a millisecond.
    if not path:
        return None, None
    # For testing, and for a disk that answers wrongly (a USB enclosure that
    # hides a hard drive): FME_ASSUME_DISK=spinning or =solid.
    assumed = (os.environ.get("FME_ASSUME_DISK") or "").strip().lower()
    if assumed in ("spinning", "solid"):
        return assumed == "spinning", None
    try:
        if sys.platform == "win32":
            answer = _windows(path)
        elif sys.platform.startswith("linux"):
            answer = _linux_rotational(_existing(path))
        else:
            answer = (None, None)
    except Exception as exc:  # noqa: BLE001 - advice only; never stop a run over it
        LOG.debug("could not tell what disk %s is on: %s", path, exc)
        answer = (None, None)
    return answer


def plan(source: str, out_dir: str = "", requested=None, default: int = 1,
         carving: bool = True) -> dict:
    """How many carve workers to use, and anything the examiner should know.

    `requested` is "auto" (or None or 0) to let this decide, or the number
    the examiner chose, which is kept: they may know the disk better than
    the driver does. Returns {"workers", "spinning", "same_disk", "notes"}.
    """
    spinning, disk = probe(source)
    out_spinning, out_disk = probe(out_dir) if out_dir else (None, None)
    auto = requested in (None, 0, "0", "auto", "")
    try:
        chosen = default if auto else max(1, int(requested))
    except (TypeError, ValueError):
        chosen, auto = default, True
    notes = []
    if spinning and not carving:
        notes.append("The disk the evidence is on reports itself as a "
                     "spinning hard drive; copied to an SSD, the run would "
                     "go faster.")
    elif spinning:
        if auto and chosen > SPINNING_WORKERS:
            notes.append(
                f"The disk the evidence is on reports itself as a spinning hard "
                f"drive, so the carve uses {SPINNING_WORKERS} workers rather "
                f"than {chosen}: more would spend their time moving the drive's "
                f"heads instead of reading. Copied to an SSD it would carve "
                f"faster. (If the disk is an SSD, choose the worker count, or "
                f"set FME_ASSUME_DISK=solid.)")
            chosen = SPINNING_WORKERS
        elif not auto and chosen > SPINNING_WORKERS:
            notes.append(
                f"The disk the evidence is on reports itself as a spinning hard "
                f"drive, and the carve is set to {chosen} workers. Past about "
                f"{SPINNING_WORKERS}, a hard drive spends its time seeking; "
                f"Auto would use {SPINNING_WORKERS}.")
        else:
            notes.append("The disk the evidence is on reports itself as a "
                         "spinning hard drive; copied to an SSD, the run would "
                         "go faster.")
    # By overlap: a volume spanning two disks shares a disk with either.
    def disks(ident):
        return {ident} if isinstance(ident, str) else set(ident or ())
    same = bool(disks(disk) & disks(out_disk))
    if same and (spinning or out_spinning):
        notes.append(
            "The case is being written to the same hard drive the evidence is "
            "read from, so every file written pulls the heads away from the "
            "evidence. A case folder on another drive would be faster.")
    return {"workers": chosen, "spinning": spinning, "same_disk": same,
            "notes": notes}
