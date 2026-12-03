"""A carved file later found by its directory entry gets that entry's dates
(v2026.11.344).

A carve finds content and nothing else. When the same bytes then arrive
from a directory entry, the entry's name, path and deleted flag were
already added to the carved record -- but not its dates, inode or
partition, so the examiner saw where a file had been and not when. The
entry's times are added now, each only where the carved record has none,
and its zone-less readings beside any the carve had (a camera's clock).
"""
import _sandbox  # noqa: F401
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

with contextlib.redirect_stdout(io.StringIO()):
    import make_media_test_image as fixtures
from fme.engines import media_core  # noqa: E402

ok = True


def check(label, good, detail=""):
    global ok
    ok &= bool(good)
    print(f"  {label}{(': ' + str(detail)) if detail != '' else ''} -- {'ok' if good else 'WRONG'}")


ROOT = os.path.join(tempfile.gettempdir(), "carve_then_entry-") + str(os.getpid())
shutil.rmtree(ROOT, ignore_errors=True)
case = os.path.join(ROOT, "case")
out = media_core.OutputManager(case, metadata=False)
photo, other = fixtures.make_jpeg(4), fixtures.make_jpeg(5)

# Carved first: no name, no dates; this one with a camera reading of its own.
out.store(iter([photo]), category="image", ext="jpg", stem="recovered_0001_1048576",
          engine="carve", source_path="", signature="jpeg")
out.store(iter([other]), category="image", ext="jpg", stem="recovered_0002_2097152",
          engine="carve", source_path="", signature="jpeg",
          captured="2024:05:01 10:00:00")
# Then the same bytes from directory entries.
out.store(iter([photo]), category="image", ext="jpg", stem="recovered_0003_p2_4471_a1b2",
          engine="filesystem", source_path="/Users/x/Apple/MobileSync/Backup/71e6/a1/a1b2",
          inode="4471", partition="p2", fs_type="NTFS", signature="fs-entry",
          mtime="2025-03-02T14:05:06+00:00", crtime="2025-03-01T09:00:00+00:00",
          atime="2025-03-03T00:00:00+00:00", ctime="2025-03-02T14:05:06+00:00")
out.store(iter([other]), category="image", ext="jpg", stem="recovered_0004_7_IMG",
          engine="filesystem", source_path="/DCIM/IMG_0007.JPG", inode="7",
          partition="p1", fs_type="FAT32", signature="fs-entry",
          mtime="2024-05-01 10:00:02", crtime="2024-05-01 10:00:00")
out.close({})

with open(os.path.join(case, "manifest.json"), encoding="utf-8") as fh:
    rows = {r["engine"].split("+")[0] + str(i): r for i, r in enumerate(json.load(fh)["files"])}
kept = sorted(rows.values(), key=lambda r: r["out_path"])
first, second = kept[0], kept[1]

print("A carved file then read from an NTFS entry")
check("one file, kept as carved, learned its path",
      len(kept) == 2 and first["source_path"].endswith("a1/a1b2"), first.get("engine"))
check("and its four dates", first["mtime"] == "2025-03-02T14:05:06+00:00"
      and first["crtime"] == "2025-03-01T09:00:00+00:00"
      and first["atime"] and first["ctime"], {k: first[k] for k in ("mtime", "crtime", "atime", "ctime")})
check("and its inode and partition", first["inode"] == "4471" and first["partition"] == "p2")

print("A carved file then read from a FAT entry (readings, no zone)")
readings = json.loads(second.get("recorded_times") or "{}")
check("the camera's reading is kept", "captured" in readings, readings)
check("and the entry's readings are added beside it",
      readings.get("mtime", "").startswith("2024-05-01T10:00:02")
      and readings.get("crtime", "").startswith("2024-05-01T10:00:00"), readings)
check("no instant is made from them", not second["mtime"] and not second["crtime"])

print("After a resume, the same")
again = media_core.OutputManager(case, metadata=False, resume=True)
again.close({})
with open(os.path.join(case, "manifest.json"), encoding="utf-8") as fh:
    files = sorted(json.load(fh)["files"], key=lambda r: r["out_path"])
check("the dates are still there", files[0]["mtime"] == "2025-03-02T14:05:06+00:00", files[0]["mtime"])

shutil.rmtree(ROOT, ignore_errors=True)
print("\nALL CHECKS PASS" if ok else "\nFAILURES ABOVE")
sys.exit(0 if ok else 1)
