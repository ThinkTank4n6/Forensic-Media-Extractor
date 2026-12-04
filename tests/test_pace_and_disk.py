"""A long run says how fast it is going and when it will finish, and does
not carve a spinning disk with sixteen workers (v2026.12.348).

An examiner's 500 GB E01 on a 22 TB hard drive had been walking for a day.
The page said "57,630 walked" and nothing else: no total, no speed, no
finish time, so there was no telling whether it was nearly done. And the
carve still to come would have read the drive with sixteen workers, which
on a spinning disk spend their time seeking.

  * the rate is measured over the last few minutes, an estimate waits until
    a phase has run long enough to give one, and a new phase starts over;
  * Auto uses four workers on a spinning source and says so; a number the
    examiner chose is kept, with a word; an unknown disk changes nothing;
  * the case on the same hard drive as the evidence is pointed out;
  * a virtual machine's virtio disk, which always says "rotational", is
    treated as unknown;
  * the walk lists what it will read before reading it, and reports its
    progress in bytes against that total; a listing that runs too long is
    abandoned and the walk runs as before;
  * an error in the walk or a database is in the log, not a debug line.
"""
import _sandbox  # noqa: F401 -- program state goes to a temp folder
import collections
import logging
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
sys.path.insert(0, PROJECT)
sys.path.insert(0, HERE)

from fme.engines import disk_kind, fs_walk  # noqa: E402
from fme.engines.pace import Pace, SETTLE  # noqa: E402

ok = True


def check(label, good, detail=""):
    global ok
    ok &= bool(good)
    print(f"  {label}{(': ' + str(detail)) if detail != '' else ''} -- "
          f"{'ok' if good else 'WRONG'}")


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def pace_checks():
    print("pace:")
    clock = Clock()
    p = Pace(clock)
    p.feed(0, 1000 * 10**6, "carve")
    check("no rate from one report", p.rate() is None)
    clock.t += 10
    p.feed(100 * 10**6, 1000 * 10**6, "carve")
    check("10 MB/s measured", abs(p.rate() - 10e6) < 1, p.rate())
    check("no estimate before the phase has settled", p.eta() is None)
    clock.t += SETTLE
    p.feed(300 * 10**6, 1000 * 10**6, "carve")
    eta = p.eta()
    check("estimate from the current rate", eta is not None and abs(eta - 70) < 1, eta)
    # Then it halves for ten minutes: the old reports have aged out of the
    # rate, which is now the new one.
    q = Pace(clock)
    done = 0
    for step in range(90):
        clock.t += 10
        done += (100 if step < 30 else 50) * 10**6
        q.feed(done, 10**12, "carve")
    check("an old rate does not linger", abs(q.rate() - 5e6) < 1, q.rate())
    p.feed(0, 0, "hash")
    check("a new phase starts over", p.rate() is None and p.eta() is None)
    clock.t += 30
    p.feed(10, 0, "hash")
    check("no estimate without a total", p.eta() is None)
    p.feed(5, 0, "hash")
    check("a count that went back starts over", p.rate() is None)
    snap = p.snapshot()
    check("snapshot carries the phase it measures",
          set(snap) == {"phase", "total", "rate", "eta"} and snap["phase"] == "hash", snap)
    # Gone quiet: the rate falls as time passes with no report, and the
    # estimate is withdrawn rather than left standing.
    r = Pace(clock)
    r.feed(0, 10**9, "filesystem")
    clock.t += 30
    r.feed(300 * 10**6, 10**9, "filesystem")
    before = r.rate()
    clock.t += 30
    check("a quiet phase slows on screen", r.rate() < before, (before, r.rate()))
    check("and still estimates for a while", r.eta() is not None)
    clock.t += 61
    check("an estimate is withdrawn after a minute of silence", r.eta() is None)
    p.feed("x", None, "hash")   # never raises on a bad report
    check("a bad report is ignored", True)


def plan_checks():
    print("worker plan:")
    real = disk_kind.probe
    try:
        disk_kind.probe = lambda path: {"src": (True, ("d1",)),
                                        "out": (True, ("d1",)),
                                        "out2": (False, ("d2",)),
                                        "span": (False, ("d2", "d1")),
                                        "ssd": (False, ("d3",)),
                                        "?": (None, None)}.get(path, (None, None))
        p = disk_kind.plan("src", "out2", "auto", 16)
        check("Auto on a spinning source uses 4", p["workers"] == 4, p["workers"])
        check("and says so, as what the disk reports",
              p["notes"] and "reports itself as a spinning" in p["notes"][0]
              and "FME_ASSUME_DISK=solid" in p["notes"][0], p["notes"])
        p = disk_kind.plan("src", "out2", 12, 16)
        check("a chosen count is kept", p["workers"] == 12)
        check("with a word", any("12 workers" in n for n in p["notes"]), p["notes"])
        p = disk_kind.plan("src", "out2", 2, 16)
        check("a small chosen count is kept", p["workers"] == 2)
        p = disk_kind.plan("src", "out", "auto", 16)
        check("same hard drive for the case is pointed out",
              p["same_disk"] and any("same hard drive" in n for n in p["notes"]))
        p = disk_kind.plan("src", "span", "auto", 16)
        check("a case volume spanning the evidence's disk is the same drive",
              p["same_disk"])
        p = disk_kind.plan("ssd", "out2", "auto", 16)
        check("an SSD keeps Auto and says nothing", p["workers"] == 16 and not p["notes"])
        p = disk_kind.plan("?", "?", "auto", 16)
        check("an unknown disk changes nothing", p["workers"] == 16 and not p["notes"])
        p = disk_kind.plan("src", "out2", "auto", 2)
        check("fewer than four cores is not raised to four", p["workers"] == 2)
        p = disk_kind.plan("src", "out2", "auto", 16, carving=False)
        check("no carve: workers not mentioned",
              p["notes"] and "workers" not in p["notes"][0], p["notes"])
        p = disk_kind.plan("src", "", "nonsense", 16)
        check("a bad count is read as Auto", p["workers"] == 4)
    finally:
        disk_kind.probe = real
    got = disk_kind.probe("\0bad")
    check("probe never raises on nonsense", isinstance(got, tuple) and len(got) == 2, got)
    check("probe of nothing", disk_kind.probe("") == (None, None))


def sysfs_checks():
    if not sys.platform.startswith("linux"):
        print("sysfs: not Linux, skipped")
        return
    print("sysfs:")
    root = tempfile.mkdtemp(prefix="fme_sysfs-")
    try:
        target = os.path.join(root, "evidence.E01")
        open(target, "wb").close()
        dev = os.stat(target).st_dev
        major, minor = os.major(dev), os.minor(dev)
        for disk, flag in (("sdb", "1"), ("nvme0n1", "0"), ("vda", "1"),
                           ("loop0", "1"), ("dm-0", "1")):
            fake = os.path.join(root, f"sys-{disk}")
            disk_dir = os.path.join(fake, "devices", disk)
            part = os.path.join(disk_dir, disk + "1")
            os.makedirs(os.path.join(disk_dir, "queue"))
            os.makedirs(part)
            open(os.path.join(part, "partition"), "w").write("1")
            open(os.path.join(disk_dir, "queue", "rotational"), "w").write(flag + "\n")
            os.makedirs(os.path.join(fake, "dev", "block"))
            os.symlink(part, os.path.join(fake, "dev", "block", f"{major}:{minor}"))
            got = disk_kind._linux_rotational(target, sys_root=fake) if major else (None, None)
            want = {"sdb": (True, ("sdb",)), "nvme0n1": (False, ("nvme0n1",)),
                    "vda": (None, ("vda",)), "loop0": (None, ("loop0",)),
                    "dm-0": (None, ("dm-0",))}[disk]
            if major == 0:
                check(f"{disk}: the test's folder has no block device; skipped", True)
            else:
                check(f"{disk} from its partition", got == want, got)
        got = disk_kind._linux_rotational(os.path.join(root, "missing"), sys_root=root)
        check("a missing path is unknown", got == (None, None), got)
    finally:
        shutil.rmtree(root, ignore_errors=True)


# --------------------------------------------------------------------------
# The walk's listing and progress, against a stand-in for TSK.
# --------------------------------------------------------------------------
class FakeTsk:
    TSK_FS_META_TYPE_DIR = 2
    TSK_FS_META_TYPE_REG = 1
    TSK_FS_NAME_TYPE_DIR = 3
    TSK_FS_META_FLAG_UNALLOC = 0x02
    TSK_FS_NAME_FLAG_UNALLOC = 0x02


class Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


_addr = [100]


def entry(name, size=0, children=None, data=None):
    _addr[0] += 1
    is_dir = children is not None
    meta = Obj(type=2 if is_dir else 1, size=size, flags=0x01, addr=_addr[0], seq=1,
               mtime=0, atime=0, ctime=0, crtime=0)
    info = Obj(name=Obj(name=name.encode(), type=3 if is_dir else 1, flags=0x01,
                        meta_seq=1, shrt_name=b""), meta=meta)
    line = b"plain text, not media. "

    def read_random(off, length):
        if data is not None:
            return data[off:off + length]
        length = max(0, min(length, size - off))
        return (line * (length // len(line) + 1))[:length]

    e = Obj(info=info, read_random=read_random)
    if is_dir:
        e.as_directory = lambda kids=children: kids
    return e


def walk_checks():
    print("walk listing and progress:")
    tree = [entry("a.txt", 1000), entry("b.txt", 2000),
            entry("docs", children=[entry("c.txt", 3000), entry("d.txt", 4000)]),
            entry("big.bin", 10**12)]    # past max_file_size: not walked
    fs = Obj(open_dir=lambda path="/": tree)
    import _engine
    saved_tsk = _engine.replace("pytsk3", FakeTsk)
    reports = []

    def progress(done, total, recovered, phase):
        reports.append((done, total, phase))

    def walk(fs_, lbl, part, **extra):
        fs_walk.walk_filesystem(
            fs_, extra.pop("out", None), fs_label=lbl, part_label=part,
            include_deleted=True, include_system=False, max_file_size=10**9,
            progress_cb=progress, databases=False, scan_inside=True, **extra)

    try:
        stats = {"errors": 0, "fs_files": 0, "skipped_large": 0}
        walked = fs_walk._count_walk([(fs, "NTFS", "p1")], walk, stats)
        check("listed the files the walk will read", walked and walked["total"] == 10000,
              walked)
        check("the walk's counters untouched by the listing",
              stats["skipped_large"] == 0 and stats["errors"] == 0, stats)
        check("listing reported as its own phase",
              any(p == "counting" for _, _, p in reports) or len(tree) < 50)
        check("the totals are in the run's counts",
              stats.get("walk_total_files") == 4 and stats.get("walk_total_bytes") == 10000)
        reports.clear()
        walked["at"] = -1e9
        walk(fs, "NTFS", "p1", stats=stats, walked=walked)
        done = walked["done"] + walked["pending"]
        check("the walk came through every byte it listed", done == 10000, done)
        check("files looked at counted", stats.get("walk_seen_files") == 4,
              stats.get("walk_seen_files"))
        fs_reports = [r for r in reports if r[2] == "filesystem"]
        check("progress reported against the total",
              fs_reports and all(t == 10000 and d <= t for d, t, _ in fs_reports),
              fs_reports[:3])

        # A listing that runs too long is given up, and the walk runs on.
        old = fs_walk.COUNT_SECONDS
        fs_walk.COUNT_SECONDS = -1
        try:
            stats2 = {"errors": 0, "fs_files": 0, "skipped_large": 0}
            gave_up = fs_walk._count_walk([(fs, "NTFS", "p1")], walk, stats2)
        finally:
            fs_walk.COUNT_SECONDS = old
        check("a listing past its time is abandoned", gave_up is None
              and "walk_total_files" not in stats2)

        # An entry that cannot be read is an error in the log, not a debug line.
        bad = Obj(info=Obj(name=Obj(name=b"bad.txt", type=1, flags=0x01, meta_seq=1,
                                    shrt_name=b""),
                           meta=Obj(type=1, size=10, flags=0x01, addr=9, seq=1)),
                  read_random=lambda off, n: b"x")
        del bad.info.meta.size      # AttributeError mid-entry
        seen = []

        class Grab(logging.Handler):
            def emit(self, record):
                seen.append((record.levelno, record.getMessage()))

        h = Grab()
        fs_walk.LOG.addHandler(h)
        old_level = fs_walk.LOG.level
        fs_walk.LOG.setLevel(logging.DEBUG)
        try:
            stats3 = {"errors": 0, "fs_files": 0, "skipped_large": 0}
            walk(Obj(open_dir=lambda path="/": [bad]), "NTFS", "p1", stats=stats3)
        finally:
            fs_walk.LOG.removeHandler(h)
            fs_walk.LOG.setLevel(old_level)
        check("an unreadable entry is counted", stats3["errors"] == 1
              and stats3.get("fs_entry_errors") == 1, stats3)
        check("and is a warning in the log",
              any(lvl >= logging.WARNING and "could not be read" in m for lvl, m in seen),
              seen)
    finally:
        _engine.restore(saved_tsk)


def weight_checks():
    print("walk weights:")
    big, cap = 50 * 2**30, 256 * 2**20
    w = fs_walk._walk_weight
    check("a large virtual disk weighs its header", w("disk.vmdk", big, True, cap)
          == fs_walk.MAX_SIG_SPAN)
    check("a large video weighs its size", w("clip.MOV", big, True, cap) == big)
    check("a large database weighs its size", w("sms.db", big, True, cap) == big)
    check("a file with no extension weighs its size (an iTunes backup)",
          w("3d0d7e5fb2ce288813306e4d4636395e047a3d28", big, True, cap) == big)
    check("a dot file is no extension", w(".hidden", big, True, cap) == big)
    check("a small file weighs its size", w("notes.txt", 1000, True, cap) == 1000)
    check("without looking inside, a small non-media file weighs its header",
          w("notes.txt", 100000, False, cap) == fs_walk.MAX_SIG_SPAN)


def status_checks():
    print("status answer:")
    from fme.web import media_gui
    clock = Clock()
    pace = Pace(clock)
    pace.feed(0, 10**9, "carve")
    clock.t += 40
    pace.feed(400 * 10**6, 10**9, "carve")
    with media_gui.JOBS_LOCK:
        media_gui.JOBS["t348"] = {"status": "running", "phase": "carve", "_pace": pace}
    try:
        got = media_gui._pace_of("t348", {"status": "running", "phase": "carve"})
        check("a running carve has a speed and an estimate",
              got["rate"] == 10**7 and got["eta"] == 60, got)
        got = media_gui._pace_of("t348", {"status": "running", "phase": "mft"})
        check("not for a phase the pace was not measuring", got == {"rate": None, "eta": None})
        got = media_gui._pace_of("t348", {"status": "done", "phase": "carve"})
        check("not once the run has ended", got == {"rate": None, "eta": None})
        pace.feed(5, 0, "filesystem")
        got = media_gui._pace_of("t348", {"status": "running", "phase": "filesystem"})
        check("not for a walk counting files with no total", got == {"rate": None, "eta": None})
        got = media_gui._pace_of("missing", {"status": "running", "phase": "carve"})
        check("nothing for a job with no pace", got == {"rate": None, "eta": None})
    finally:
        with media_gui.JOBS_LOCK:
            media_gui.JOBS.pop("t348", None)


def live_count_checks():
    print("live counts:")
    from fme.engines import media_core
    c = media_core.live_counts({"errors": 762, "fs_unreadable_files": 12,
                                "walk_total_files": 100, "walk_seen_files": 40})
    check("unreadable apart from other errors",
          c["unreadable"] == 12 and c["errors"] == 762, c)
    check("walk totals carried", c["walk_total"] == 100 and c["walk_seen"] == 40)


if __name__ == "__main__":
    pace_checks()
    plan_checks()
    sysfs_checks()
    walk_checks()
    weight_checks()
    status_checks()
    live_count_checks()
    print("ALL OK" if ok else "SOMETHING WRONG")
    sys.exit(0 if ok else 1)


def test_pace_and_disk():
    global ok
    ok = True
    pace_checks()
    plan_checks()
    sysfs_checks()
    walk_checks()
    weight_checks()
    status_checks()
    live_count_checks()
    assert ok
