"""Files the vendored reader walks keep all their dates, and every stored
name says how the file was found (v2026.11.345).

An examiner asked why a photo in an iTunes backup folder -- an allocated
file -- showed as "recovered" with no dates. Two things in FME:

  * Every stored file was named recovered_NNNN_..., allocated ones included,
    so a name could not tell a file the volume listed from one carved out
    of free space. Names now begin with how the file was found: file_,
    deleted_, carved_, embedded_, database_, cache_ or vic_.
  * A volume read by the vendored reader (no Sleuth Kit, or a format it does
    not read) passed on the modified time only -- and on FAT, whose stored
    time has no zone, not even that. APFS, HFS+, ext and Btrfs now give all
    four instants; exFAT gives instants where its UTC offset is recorded;
    FAT gives its readings, kept as readings.

A resume takes the next number from the names already stored, which
matched recovered_ alone: it reads every prefix now, the old one included.
"""
import _sandbox  # noqa: F401
import contextlib
import gzip
import io
import json
import logging
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
sys.path.insert(0, PROJECT)
sys.path.insert(0, HERE)
logging.disable(logging.CRITICAL)

from fme.engines import deleted_recovery, media_core, vendor_fs  # noqa: E402

ok = True


def check(label, good, detail=""):
    global ok
    ok &= bool(good)
    print(f"  {label}{(': ' + str(detail)) if detail != '' else ''} -- {'ok' if good else 'WRONG'}")


ROOT = os.path.join(tempfile.gettempdir(), "vendor_dates-") + str(os.getpid())
shutil.rmtree(ROOT, ignore_errors=True)
os.makedirs(ROOT)
FIX = os.path.join(HERE, "fixtures")


def unpack(name):
    path = os.path.join(ROOT, name.replace(".gz", ""))
    with gzip.open(os.path.join(FIX, name)) as src, open(path, "wb") as dst:
        shutil.copyfileobj(src, dst)
    return path


print("What the vendored reader gives, as store() takes it")
apfs = {"times": {"modified": (1788927596, 5), "accessed": (1788927696, 0),
                  "changed": (1788927597, 0), "created": (1788927500, 0)}}
got = deleted_recovery._vendor_dates(apfs)
check("APFS: all four instants", got == {
    "mtime": "2026-09-09T04:19:56+00:00", "atime": "2026-09-09T04:21:36+00:00",
    "ctime": "2026-09-09T04:19:57+00:00", "crtime": "2026-09-09T04:18:20+00:00"}, got)
exfat = {"mtime": 0, "readings": {"modified": "2026-09-11 09:01:29.36", "created": "2026-09-11 09:01:28",
                                  "accessed": "2026-09-11 09:01:28",
                                  "modified utc offset": "+04:00", "created utc offset": ""}}
got = deleted_recovery._vendor_dates(exfat)
check("exFAT with an offset: an instant at that offset",
      got.get("mtime") == "2026-09-11T09:01:29.36+04:00", got)
check("exFAT without one: the reading as stored, no zone",
      got.get("crtime") == "2026-09-11 09:01:28", got)
fat = {"mtime": 0, "readings": {"modified": "2024-05-01 10:00:02", "accessed date": "2024-05-02"}}
got = deleted_recovery._vendor_dates(fat)
check("FAT: the readings, and its access date", got == {
    "mtime": "2024-05-01 10:00:02", "atime": "2024-05-02"}, got)
check("a reader that gives only a modified time still gives that",
      deleted_recovery._vendor_dates({"mtime": 1788927596.5})
      == {"mtime": "2026-09-09T04:19:56+00:00"})
check("an unset time is not 1970",
      "crtime" not in deleted_recovery._vendor_dates({"times": {"created": (0, 0)}}))

print("Real volumes, read by the vendored reader")
for fixture, kind in (("apfs-fixture.img.gz", "APFS"), ("hfsplus-fixture.img.gz", "HFS+"),
                      ("exfat-deleted.img.gz", "exFAT")):
    rows = []
    vendor_fs.walk(unpack(fixture), rows.append, only_extra=False)
    dated = [deleted_recovery._vendor_dates(r) for r in rows]
    full = sum(1 for d in dated if {"mtime", "atime", "crtime"} <= set(d))
    check(f"{kind}: files come with their dates, not the modified time alone",
          rows and full == len(rows), f"{full} of {len(rows)}")

print("Names say how a file was found")
ntfs = unpack("ntfs-windows.img.gz")
with contextlib.redirect_stdout(io.StringIO()):
    media_core.run_extraction(ntfs, os.path.join(ROOT, "ntfs"), mode="both", workers=1)
with open(os.path.join(ROOT, "ntfs", "manifest.json"), encoding="utf-8") as fh:
    files = json.load(fh)["files"]
allocated = [os.path.basename(f["out_path"]) for f in files
             if f["engine"] in ("vendor-fs", "filesystem") and not f.get("deleted")]
check("an allocated file is file_, not recovered_",
      allocated and all(n.startswith("file_") for n in allocated), allocated)
tsk_walked = [f for f in files if f["engine"] == "filesystem"]
if tsk_walked:
    # With pytsk3 installed (GitHub's runners have it) NTFS is The Sleuth
    # Kit's, and the vendored reader is never asked: checked separately below.
    check("NTFS read by The Sleuth Kit: created, modified and accessed",
          all(f["mtime"] and f["crtime"] and f["atime"] for f in tsk_walked),
          [(f["mtime"], f["crtime"], f["atime"]) for f in tsk_walked][:2])
# The vendored reader's answer, whatever is installed: FME_NO_TSK=1 is how an
# examiner asks for it (fs_walk.tsk_enabled).
saved_no_tsk = os.environ.get("FME_NO_TSK")
os.environ["FME_NO_TSK"] = "1"
try:
    with contextlib.redirect_stdout(io.StringIO()):
        media_core.run_extraction(ntfs, os.path.join(ROOT, "ntfs-vendored"), mode="fs", workers=1)
finally:
    if saved_no_tsk is None:
        os.environ.pop("FME_NO_TSK", None)
    else:
        os.environ["FME_NO_TSK"] = saved_no_tsk
with open(os.path.join(ROOT, "ntfs-vendored", "manifest.json"), encoding="utf-8") as fh:
    walked = [f for f in json.load(fh)["files"] if f["engine"] == "vendor-fs"]
check("NTFS read by the vendored reader: created, modified and accessed",
      walked and all(f["mtime"] and f["crtime"] and f["atime"] for f in walked),
      [(f["mtime"], f["crtime"], f["atime"]) for f in walked][:2])
check("and named file_, as the vendored reader names them",
      walked and all(os.path.basename(f["out_path"]).startswith("file_") for f in walked))
carved = [os.path.basename(f["out_path"]) for f in files if f["engine"] == "carve"]
check("a carved one is carved_", all(n.startswith("carved_") for n in carved), carved[:3])

# A deleted file's name: tests/test_exfat_deleted_names.py, on its own exFAT volume.

print("A resume counts on from any name")
from fme.engines.output import OutputManager  # noqa: E402
import make_media_test_image as fixtures  # noqa: E402
case = os.path.join(ROOT, "resume")
out = OutputManager(case, metadata=False)
for i, stem in enumerate(("recovered_0007_4096", "file_0011_p1_5_a", "carved_0009_77")):
    out.store(iter([fixtures.make_jpeg(20 + i)]), category="image", ext="jpg", stem=stem,
              engine="carve", source_path="", signature="jpeg")
out.counter = 12
out.close({})
again = OutputManager(case, metadata=False, resume=True)
check("the next number follows the highest of every prefix", again.next_index() == 12,
      again.counter)
again.close({})

shutil.rmtree(ROOT, ignore_errors=True)
print("\nALL CHECKS PASS" if ok else "\nFAILURES ABOVE")
sys.exit(0 if ok else 1)
