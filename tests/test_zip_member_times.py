"""A zip member's time is an instant only when the zip says it is UTC
(v2026.11.343).

A zip member's own date is a DOS date: a wall-clock reading with no zone.
FME kept it as one (recorded_times) and made no instant from it, which is
right -- the other tool's 2026.5.9 corrected its own reader to the same rule.
What that release also did, and FME did not, is read Info-ZIP's extended
timestamp field (0x5455), which most zip writers add and which holds the
modified time in UTC. With it, the member's time is an instant like any file
system's, and FME now uses it.

  * a member with the extended timestamp gets that instant, in UTC;
  * one without keeps its DOS date as a reading, and makes no instant;
  * an extended field without the modified-time flag, or cut short, is not
    read -- the DOS date is used;
  * stored, the instant is in mtime and the reading in recorded_times.
"""
import _sandbox  # noqa: F401
import json
import logging
import os
import shutil
import struct
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
logging.disable(logging.CRITICAL)

from fme.engines import media_core, sources  # noqa: E402

ok = True


def check(label, good, detail=""):
    global ok
    ok &= bool(good)
    print(f"  {label}{(': ' + str(detail)) if detail != '' else ''} -- {'ok' if good else 'WRONG'}")


ROOT = os.path.join(tempfile.gettempdir(), "zip_member_times-") + str(os.getpid())
shutil.rmtree(ROOT, ignore_errors=True)
os.makedirs(ROOT)

UTC = 1720116000                                    # 2024-07-04T18:00:00Z
DOS = (2024, 7, 4, 14, 0, 0)                        # the same moment in New York


def member(name, extra):
    info = zipfile.ZipInfo(name, date_time=DOS)
    info.extra = extra
    return info


ut = struct.pack("<HHBi", 0x5455, 5, 1, UTC)
other = struct.pack("<HH", 0x000A, 4) + b"\0" * 4   # an unrelated field first
path = os.path.join(ROOT, "export.zip")
with zipfile.ZipFile(path, "w") as zf:
    zf.writestr(member("with-ut.jpg", ut), b"\xff\xd8\xff" + b"a" * 100)
    zf.writestr(member("after-other.jpg", other + ut), b"\xff\xd8\xff" + b"b" * 100)
    zf.writestr(member("dos-only.jpg", b""), b"\xff\xd8\xff" + b"c" * 100)
    zf.writestr(member("no-flag.jpg", struct.pack("<HHBi", 0x5455, 5, 2, UTC)),
                b"\xff\xd8\xff" + b"d" * 100)

with zipfile.ZipFile(path) as zf:
    when = {i.filename: sources._entry_info(i)[2] for i in zf.infolist()}

print("Read from the zip")
check("the extended timestamp gives the instant, in UTC",
      when["with-ut.jpg"] == "2024-07-04T18:00:00+00:00", when["with-ut.jpg"])
check("found after another extra field", when["after-other.jpg"] == "2024-07-04T18:00:00+00:00",
      when["after-other.jpg"])
check("no extended timestamp: the DOS date, with no zone",
      when["dos-only.jpg"] == "2024-07-04T14:00:00", when["dos-only.jpg"])
check("an extended field without the modified-time flag is not read",
      when["no-flag.jpg"] == "2024-07-04T14:00:00", when["no-flag.jpg"])
# Python's zipfile refuses a zip whose extra field runs off its end, so the
# field reader is asked directly.
check("a field cut short is not read",
      sources._zip_utc_mtime(struct.pack("<HHB", 0x5455, 5, 1) + b"\0\0") == "")

print("Stored")
out = media_core.OutputManager(os.path.join(ROOT, "case"), metadata=False)
for name in ("with-ut.jpg", "dos-only.jpg"):
    out.store(iter([b"\xff\xd8\xff" + name.encode() * 20]), category="image", ext="jpg",
              stem=name[:-4], engine="package", source_path=name,
              signature="package-entry", mtime=when[name])
out.close({})
with open(os.path.join(ROOT, "case", "manifest.json"), encoding="utf-8") as fh:
    rows = {r["source_path"]: r for r in json.load(fh)["files"]}
check("the instant is the record's mtime",
      rows["with-ut.jpg"]["mtime"] == "2024-07-04T18:00:00+00:00", rows["with-ut.jpg"]["mtime"])
check("the DOS reading is not an instant", rows["dos-only.jpg"]["mtime"] == "")
check("and is kept as recorded",
      json.loads(rows["dos-only.jpg"]["recorded_times"] or "{}").get("mtime") == "2024-07-04T14:00:00",
      rows["dos-only.jpg"]["recorded_times"])

shutil.rmtree(ROOT, ignore_errors=True)
print("\nALL CHECKS PASS" if ok else "\nFAILURES ABOVE")
sys.exit(0 if ok else 1)
