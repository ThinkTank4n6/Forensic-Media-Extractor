"""A file that ends on the image's last byte is carved like any other.

NIST's L0_Video.dd ends with a WMV, and FME v2026.12.353 did not find it: a
length that reached the end of the image was taken for "no end found", cut at
the first header-like bytes inside the file, and dropped as too short. With
1 MB of zeros after the same file, it was carved. That was true of every
format FME measures with its own parsers, so each is tried here in both
places. Every file holds header-like bytes, as real ones do.

And a PCX ends where its picture ends (NIST's L0_Graphic.dd): it was carved
at its unpacked size, with whatever followed it on the disk inside it.
"""
import base64
import hashlib
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
sys.path.insert(0, PROJECT)

from PIL import Image  # noqa: E402
from fme.engines import media_core as mc  # noqa: E402
from fme.engines.image_readers import BytesReader  # noqa: E402

ok = True
ROOT = os.path.join(tempfile.gettempdir(), "fme_image_end-") + str(os.getpid())
shutil.rmtree(ROOT, ignore_errors=True)
os.makedirs(ROOT)


def check(label, good, detail=""):
    global ok
    ok &= bool(good)
    print(f"  {label}{(': ' + detail) if detail else ''} -- {'ok' if good else 'WRONG'}")


# What cut the WMV: bytes in the payload that begin another format.
BODY = (b"\x11" * 40 + b"FWS\x08\x11\x11\x11\x11GIF89a" + b"\x22" * 200) * 160
BIG = len(BODY)


def box(kind, body):
    return struct.pack(">I", 8 + len(body)) + kind + body


def asf():
    guid = bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c")
    data = bytes.fromhex("3626b2758e66cf11a6d900aa0062ce6c")
    return (guid + struct.pack("<Q", 24 + 200) + b"\x01" * 200
            + data + struct.pack("<Q", 24 + BIG) + BODY)


def flv():
    out, last = b"FLV\x01\x05" + struct.pack(">I", 9), 0
    for at in range(0, BIG, 8000):
        part = BODY[at:at + 8000]
        out += struct.pack(">I", last) + b"\x09" + len(part).to_bytes(3, "big")
        out += b"\0" * 7 + part
        last = 11 + len(part)
    return out + struct.pack(">I", last)


def wmf():
    return (b"\xd7\xcd\xc6\x9a\0\0" + struct.pack("<I", (22 + BIG) // 2)
            + b"\0" * 12 + BODY)


def pcx(mode):
    # High values, which PCX can only store as pairs, among plain ones.
    picture = Image.frombytes("RGB", (200, 120), bytes(
        (i * i // 7) % 256 for i in range(200 * 120 * 3))).convert(mode)
    buf = io.BytesIO()
    picture.save(buf, "PCX")
    return buf.getvalue()


jpeg = io.BytesIO()
Image.effect_noise((160, 120), 80).save(jpeg, "JPEG")

FILES = {
    "asf": asf(),
    "flv": flv(),
    "mov_mdat": box(b"mdat", BODY) + box(b"moov", box(b"mvhd", b"\0" * 100)),
    "mov_moov": box(b"moov", box(b"mvhd", b"\0" * 100)) + box(b"mdat", BODY),
    "jp2": (b"\0\0\0\x0cjP  \r\n\x87\n" + box(b"ftyp", b"jp2 \0\0\0\0jp2 ")
            + box(b"jp2h", b"\0" * 37) + box(b"jp2c", BODY)),
    "swf": b"FWS\x08" + struct.pack("<I", 8 + BIG) + BODY,
    "wmf": wmf(),
    "icns": b"icns" + struct.pack(">I", 8 + BIG) + BODY,
    "jpeg_b64": base64.b64encode(jpeg.getvalue()),
    "pcx": pcx("RGB"),
}
NOISE = bytes((i * 7919) % 191 for i in range(64 << 10))


def judged(key, data, start):
    return mc._carve_candidate(BytesReader(data), mc.SIG_BY_KEY[key], start,
                               len(data), 1 << 40, mc.SIGNATURES)


print("each format, in the middle of an image and at its very end")
for key, body in FILES.items():
    for where, data in (("middle", NOISE + body + b"\0" * (1 << 20)),
                        ("end", NOISE + body)):
        got = judged(key, data, len(NOISE))
        check(f"{key} at the {where}", got and got[0] == len(body)
              and got[3] == "parsed",
              f"{got and (got[0], got[3])} of {len(body)}")

print("a length nobody confirmed is still a guess there")
got = judged("asf", NOISE + FILES["asf"][:-4000], len(NOISE))
check("a WMV cut off by the image's end is not called whole",
      got is None or got[3] != "parsed", str(got))
got = judged("pcx", NOISE + FILES["pcx"][:-4000], len(NOISE))
check("nor is a PCX", got is None or got[3] != "parsed", str(got))

print("a PCX ends where its picture ends, whatever follows")
for mode in ("RGB", "L", "P"):
    body = pcx(mode)
    for name, after in (("zeros", b"\0" * 5000), ("0xFF", b"\xff" * 5000),
                        ("noise", NOISE)):
        got = judged("pcx", NOISE + body + after, len(NOISE))
        check(f"{mode} then {name}", got and got[0] == len(body),
              f"{got and got[0]} of {len(body)}")
# The run that ends the picture can lie across two reads.
plain = bytearray(FILES["pcx"][:128])
struct.pack_into("<HHHH", plain, 4, 0, 0, 1023, 699)
struct.pack_into("<H", plain, 66, 1024)
big = bytes(plain) + b"\xc1\xff" * (1024 * 700 * 3)
for shift in (0, 1):
    body = big[:128] + b"\x05" * shift + big[128:len(big) - 2 * shift]
    got = judged("pcx", body + NOISE, 0)
    check(f"a 4 MB picture, pairs shifted by {shift}", got and got[0] == len(body),
          f"{got and got[0]} of {len(body)}")

print("a whole run, one worker and two")
image = os.path.join(ROOT, "end.dd")
with open(image, "wb") as fh:
    fh.write(NOISE + FILES["pcx"] + NOISE * 20 + FILES["asf"])
want = {hashlib.sha256(FILES[k]).hexdigest(): k for k in ("pcx", "asf")}
for workers in ("1", "2"):
    out = os.path.join(ROOT, "out" + workers)
    run = subprocess.run([sys.executable, "-m", "fme", "extract", "-i", image, "-o", out,
                          "--mode", "carve", "--workers", workers],
                         cwd=PROJECT, capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=600)
    path = os.path.join(out, "manifest.json")
    if not os.path.exists(path):
        check(f"{workers} worker(s) finished", False, run.stderr[-500:])
        continue
    with open(path, encoding="utf-8") as fh:
        found = {want.get(f["sha256"]) for f in json.load(fh)["files"]}
    check(f"{workers} worker(s): both files, byte for byte", found == {"pcx", "asf"},
          str(found))

shutil.rmtree(ROOT, ignore_errors=True)
print("\nALL CHECKS PASS" if ok else "\nFAILURES ABOVE")
sys.exit(0 if ok else 1)
