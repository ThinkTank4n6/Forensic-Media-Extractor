"""iOS app snapshots whose ASTC blocks are tiled decode the right way round
(v2026.11.343).

App-switcher snapshots -- what was on screen in each app -- are AAPL
textures. From iOS 16 on, their ASTC 4x4 blocks are either in raster order
or in tiles of 32x32 blocks, Z-ordered inside each tile, on a surface padded
to whole tiles plus one block; HEAD word 12 says which. FME handed the tiled
ones to the block decoder as stored and drew a scrambled picture. The layout
was measured by iLEAPP and ported by the other tool in its 2026.5.9; FME has
it now, and refuses a length that is neither layout rather than drawing a
cut-short texture as a whole one.

Built as the other tool's test builds them: each block an ASTC void-extent
block, one solid color, so every pixel can be checked against the block it
must have come from. texture2ddecoder is not installed here, so a stand-in
that decodes only void-extent blocks does the block decoding: what changed is
where the blocks go, not how one is decoded.

  * a tiled snapshot decodes with every block in its place, in the order its
    @2x name gives, and under FME's own "_1" when a name was taken;
  * a raster snapshot is unchanged;
  * a cut-short tiled file, a flagged file at the raster length and an
    unflagged file at the tiled length are each refused;
  * word 12 is read only from inside HEAD;
  * opening a case made before this drops its textures' tiles and the
    pictures' results made from them, and keeps their grades.
"""
import _sandbox  # noqa: F401
import json
import os
import random
import shutil
import struct
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

ok = True


def check(label, good, detail=""):
    global ok
    ok &= bool(good)
    print(f"  {label}{(': ' + str(detail)) if detail != '' else ''} -- {'ok' if good else 'WRONG'}")


# ---- a stand-in block decoder: void-extent ASTC 4x4 blocks only ----------
def _decode_astc(data, w, h, bw, bh):
    assert (bw, bh) == (4, 4)
    bx = -(-w // 4)
    out = bytearray(w * h * 4)
    for y in range(h):
        for x in range(w):
            i = (y // 4) * bx + (x // 4)
            block = data[i * 16:(i + 1) * 16]
            assert block[:8] == bytes.fromhex("fcfdffffffffffff"), "not a void block"
            r, g, b = (struct.unpack_from("<H", block, 8 + 2 * c)[0] // 257 for c in range(3))
            p = (y * w + x) * 4
            out[p:p + 4] = bytes((b, g, r, 255))          # BGRA
    return bytes(out)


if "texture2ddecoder" not in sys.modules:
    sys.modules["texture2ddecoder"] = types.SimpleNamespace(decode_astc=_decode_astc)

from fme.engines import textures  # noqa: E402

ROOT = os.path.join(tempfile.gettempdir(), "aapl_tiled_astc-") + str(os.getpid())
shutil.rmtree(ROOT, ignore_errors=True)
os.makedirs(ROOT)


def void(r, g, b):
    def ch(v):
        return struct.pack("<H", v * 257)
    return bytes.fromhex("fcfdffffffffffff") + ch(r) + ch(g) + ch(b) + ch(255)


def morton(a, b):
    v = 0
    for bit in range(5):
        v |= ((a >> bit) & 1) << (2 * bit) | ((b >> bit) & 1) << (2 * bit + 1)
    return v


def blocks(w, h, seed):
    rng = random.Random(seed)
    bx, by = -(-w // 4), -(-h // 4)
    return [(rng.randrange(256), rng.randrange(256), rng.randrange(256))
            for _ in range(bx * by)]


def tiled(w, h, colors, swapped, extra=1):
    bx, by = -(-w // 4), -(-h // 4)
    tx, ty = -(-bx // 32), -(-by // 32)
    out = bytearray((tx * ty * 1024 + extra) * 16)
    for y in range(by):
        for x in range(bx):
            local = morton(y % 32, x % 32) if swapped else morton(x % 32, y % 32)
            idx = ((y // 32) * tx + x // 32) * 1024 + local
            out[idx * 16:(idx + 1) * 16] = void(*colors[y * bx + x])
    return bytes(out)


def raster(colors):
    return b"".join(void(*c) for c in colors)


def aapl(w, h, payload, word12, head_words=13):
    head = [0] * 13
    head[4], head[5], head[6], head[7], head[10], head[12] = 0x93B0, 0x1908, w, h, 1, word12
    body = struct.pack(f"<{head_words}I", *head[:head_words])
    chunk = struct.pack("<I", 0) + payload
    return (b"AAPL\r\n\x1a\n" + struct.pack("<I", len(body)) + b"HEAD" + body
            + struct.pack("<I", len(chunk)) + b"astc" + chunk)


def write(name, body):
    path = os.path.join(ROOT, name)
    with open(path, "wb") as fh:
        fh.write(body)
    return path


def wrong(img, w, h, colors):
    bx = -(-w // 4)
    px = img.load()
    return sum(1 for y in range(h) for x in range(w)
               if px[x, y] != colors[(y // 4) * bx + (x // 4)])


def decode(path, name=None):
    try:
        return textures.decode_texture_here(path, name)
    except textures.TextureError:
        return None


W, H = 150, 260                    # several tiles each way, ragged edges
colors = blocks(W, H, 7)

print("Tiled snapshots")
for name, swapped in (("Snap.ktx", False), ("Snap@2x.ktx", True), ("Snap@3x.ktx", False),
                      ("Snap@2x_1.ktx", True)):
    img = decode(write(name, aapl(W, H, tiled(W, H, colors, swapped), 1)))
    check(f"{name}: every block in its place",
          img is not None and img.size == (W, H) and wrong(img, W, H, colors) == 0,
          None if img is None else wrong(img, W, H, colors))
copy = write("cached-copy.ktx", aapl(W, H, tiled(W, H, colors, True), 1))
img = decode(copy, name="/private/var/mobile/Snapshots/ABC@2x.ktx")
check("a copy under another name takes its scale from the evidence name",
      img is not None and wrong(img, W, H, colors) == 0)
img = decode(write("no-trailing.ktx", aapl(W, H, tiled(W, H, colors, False, extra=0), 1)))
check("the tiled length with no trailing block decodes", img is not None and wrong(img, W, H, colors) == 0)

print("Raster snapshots")
img = decode(write("Line.ktx", aapl(W, H, raster(colors), 0)))
check("unchanged", img is not None and wrong(img, W, H, colors) == 0)
img = decode(write("ShortHead.ktx", aapl(W, H, raster(colors), 0, head_words=11)))
check("and with a HEAD too short to hold word 12", img is not None and wrong(img, W, H, colors) == 0)

print("Refused")
full = tiled(W, H, colors, False)
check("a tiled file cut short", decode(write("cut.ktx", aapl(W, H, full[:-16 * 40], 1))) is None)
check("word 12 set at the raster length", decode(write("flag.ktx", aapl(W, H, raster(colors), 1))) is None)
check("word 12 clear at the tiled length", decode(write("clear.ktx", aapl(W, H, full, 0))) is None)
try:
    textures.decode_texture_here(os.path.join(ROOT, "cut.ktx"))
    said = ""
except textures.TextureError as exc:
    said = str(exc)
check("and says why", "not drawn rather than drawn wrong" in said, said[:120])

print("Word 12 only from inside HEAD")
# A HEAD of 11 words followed by a chunk whose first bytes would read as 1.
body = aapl(W, H, raster(colors), 0, head_words=11)
img = decode(write("outside.ktx", body))
check("a raster file with a short HEAD is not read as tiled",
      img is not None and wrong(img, W, H, colors) == 0)

# ---- a case made before this release ---------------------------------------
print("A case made before the fix")
import make_media_test_image as fixtures  # noqa: E402
from fme.engines import output  # noqa: E402
from fme.web import media_gui as gui  # noqa: E402

case_dir = os.path.join(ROOT, "case")
out = output.OutputManager(case_dir, metadata=False)
# Stored as the file system walk names it: "@" becomes "_".
out.store(iter([aapl(W, H, tiled(W, H, colors, True), 1)]), category="image", ext="ktx",
          stem="recovered_0001_p1_12_Snap_2x", engine="filesystem",
          source_path="/Snapshots/Snap@2x.ktx",
          inode="", fs_type="", partition="", signature="aapl")
out.store(iter([fixtures.make_jpeg(3)]), category="image", ext="jpg", stem="photo",
          engine="filesystem", source_path="/DCIM/photo.jpg", inode="", fs_type="",
          partition="", signature="jpeg")
out.close({"image": "/evidence"})
with open(os.path.join(case_dir, "manifest.json"), encoding="utf-8") as fh:
    rows = {r["source_path"]: r for r in json.load(fh)["files"]}
tex, photo = rows["/Snapshots/Snap@2x.ktx"], rows["/DCIM/photo.jpg"]

from fme.review import casedb  # noqa: E402
case = casedb.CaseDB(os.path.join(case_dir, "case.db"))
case.set_category([tex["sha256"]], 1)
for kind in ("similarity", "edit_fingerprints", "screening", "faces_x", "content_vectors_v1_m",
             "hash_matches"):
    case.save_derived(kind, {tex["sha256"]: {"made": "before"}, photo["sha256"]: {"made": "before"}})
# Made by this release, the case says so (texture_decode) and would not be
# refreshed; a case from before it has no such key.
check("a new case records the decoder that made it",
      case.meta_value("texture_decode") == str(textures.DECODE_VERSION),
      case.meta_value("texture_decode"))
case._con.execute("DELETE FROM meta WHERE key='texture_decode'")
case._con.commit()
case.close() if hasattr(case, "close") else None
stale = []
for rel in (tex["out_path"], photo["out_path"]):
    path = gui._thumb_path(case_dir, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"old tile")
    stale.append(path)

client = gui.app.test_client()
answer = client.post("/api/cases/open", json={"out_dir": case_dir},
                     headers={"X-FME-Request": "1"}).get_json()
check("the case opens", answer.get("job_id"), answer.get("error"))
case = gui._case_for(answer["job_id"])
check("the texture's tile is gone, to be made again", not os.path.exists(stale[0]))
check("the photograph's is kept", os.path.exists(stale[1]))
for kind in ("similarity", "edit_fingerprints", "screening", "faces_x", "content_vectors_v1_m"):
    kept = case.derived(kind)
    check(f"{kind}: the texture's result is dropped, the photograph's kept",
          tex["sha256"] not in kept and photo["sha256"] in kept, sorted(kept))
check("hash matches are kept: they do not depend on the decode",
      tex["sha256"] in case.derived("hash_matches"))
check("and so is the grade", case.decisions().get(tex["sha256"], {}).get("category") == 1)
with open(stale[0], "wb") as fh:
    fh.write(b"tile made by the new decoder")
again = client.post("/api/cases/open", json={"out_dir": case_dir},
                    headers={"X-FME-Request": "1"}).get_json()
check("opened again, nothing is dropped twice", os.path.exists(stale[0]), again.get("error"))

print("The stored name lost the @; the decoder is given the evidence name")
stored = os.path.join(case_dir, tex["out_path"])
check("the stored name holds no scale", textures.image_scale(stored) is None, os.path.basename(stored))
check("the open case gives the name the file had on the evidence",
      gui._evidence_name(stored) == "/Snapshots/Snap@2x.ktx", gui._evidence_name(stored))
check("the texture renderer asks for it", textures._name_for(stored) == "/Snapshots/Snap@2x.ktx")
img = decode(stored, textures._name_for(stored))
check("and the snapshot is drawn with every block in its place",
      img is not None and wrong(img, W, H, colors) == 0, None if img is None else wrong(img, W, H, colors))
check("a file outside every open case has no evidence name",
      gui._evidence_name(os.path.join(ROOT, "Line.ktx")) == "")

print("A tile that cannot be removed")
case = gui._case_for(again["job_id"])
case._con.execute("DELETE FROM meta WHERE key='texture_decode'")
case._con.commit()
os.remove(stale[0])
os.makedirs(stale[0])                       # os.remove fails on it, as on a held file
third = client.post("/api/cases/open", json={"out_dir": case_dir},
                    headers={"X-FME-Request": "1"}).get_json()
case = gui._case_for(third["job_id"])
check("the case is not marked refreshed while it is left",
      case.meta_value("texture_decode") == "", case.meta_value("texture_decode"))
os.rmdir(stale[0])
fourth = client.post("/api/cases/open", json={"out_dir": case_dir},
                     headers={"X-FME-Request": "1"}).get_json()
case = gui._case_for(fourth["job_id"])
check("and is, once it is gone", case.meta_value("texture_decode") == str(textures.DECODE_VERSION))

print("A folder from before case.db")
older = os.path.join(ROOT, "older")
os.makedirs(os.path.join(older, "thumbs"))
made = casedb.CaseDB(os.path.join(older, "case.db"))
check("its tiles predate its case.db, so it is not marked as made by this decoder",
      made.meta_value("texture_decode") == "")
fresh = casedb.CaseDB(os.path.join(ROOT, "fresh", "case.db"))
check("a new run's case is", fresh.meta_value("texture_decode") == str(textures.DECODE_VERSION))

shutil.rmtree(ROOT, ignore_errors=True)
print("\nALL CHECKS PASS" if ok else "\nFAILURES ABOVE")
sys.exit(0 if ok else 1)
