"""A case can be pointed at where its evidence is now (v2026.12.352).

The case list shows the path the run was made from. An image moved to
another server left that path dead, with nothing in the interface to
correct it. The examiner now picks the file where it is; it is checked
against what the case recorded, kept in the case, and written to the
case's audit trail. The manifest is never changed.
"""
import _sandbox  # noqa: F401 -- program state goes to a temp folder, not the tree
import hashlib
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
sys.path.insert(0, PROJECT)

from fme.engines import evidence_hash
from fme.review import casedb
from fme.web import media_gui

ok = True
client = media_gui.app.test_client()
HEAD = {"X-FME-Request": "1", "Content-Type": "application/json"}


def check(label, passed, detail=""):
    global ok
    ok &= bool(passed)
    print(f"   {label}: {bool(passed)}" + (f"  ({detail})" if detail and not passed else ""))


def locate(out_dir, path, headers=HEAD):
    return client.post("/api/case/evidence", headers=headers,
                       data=json.dumps({"out_dir": out_dir, "path": path}))


root = tempfile.mkdtemp(prefix="fme_locate_")
old = os.path.join(root, "server_a", "phone.dd")
new = os.path.join(root, "server_b", "moved", "phone.dd")
other = os.path.join(root, "server_b", "other.dd")
for path in (old, other):
    os.makedirs(os.path.dirname(path), exist_ok=True)
with open(old, "wb") as fh:
    fh.write(os.urandom(1 << 20))
with open(other, "wb") as fh:
    fh.write(os.urandom((1 << 20) + 512))
case_dir = os.path.join(root, "case")
os.makedirs(case_dir)
manifest = os.path.join(case_dir, "manifest.json")
with open(manifest, "w", encoding="utf-8") as fh:
    json.dump({"summary": {"image": old, "image_size": 1 << 20, "mode": "carve"},
               "files": []}, fh)
sealed = hashlib.sha256(open(manifest, "rb").read()).hexdigest()
book = media_gui._registry()
book.register(case_dir, source=old)


def row():
    return next(c for c in book.cases(include_missing=True) if c["out_dir"] == case_dir)


print("the evidence is moved")
check("while it is where it was, the row says nothing", row()["source_there"] is True)
os.makedirs(os.path.dirname(new))
shutil.move(old, new)
check("once it is gone, the row says so", row()["source_there"] is False)

print("\nonly this program's own page may change it")
check("a request without the page's header is refused",
      locate(case_dir, new, headers={"Content-Type": "application/json"}).status_code == 403)
check("a folder that is not a case in the list is refused",
      locate(os.path.join(root, "nowhere"), new).status_code == 404)

print("\nthe wrong file")
reply = locate(case_dir, other)
check("a file of another size is refused, with both sizes",
      reply.status_code == 400 and "1,049,088" in reply.get_json()["error"]
      and "1,048,576" in reply.get_json()["error"], reply.get_json())
check("a file that is not there is refused",
      locate(case_dir, os.path.join(root, "gone.dd")).status_code == 400)
check("a folder is refused for a case made from an image",
      locate(case_dir, os.path.dirname(new)).status_code == 400)
check("and the case still shows the old path", row()["source"] == old)

print("\nthe right file")
reply = locate(case_dir, new)
body = reply.get_json()
check("is accepted", reply.status_code == 200 and body["ok"], body)
check("and says how it was checked: by size, not hashed again",
      "1,048,576 bytes" in body["how"] and "not hashed again" in body["how"], body.get("how"))
check("the row shows the new path, and that it is there",
      row()["source"] == new and row()["source_there"] is True, row()["source"])
case = casedb.CaseDB(os.path.join(case_dir, "case.db"))
entry = next((e for e in case.audit() if e["action"] == "evidence located"), None)
case.close()
check("the audit trail has the old path, the new one and the check",
      entry and old in entry["detail"] and new in entry["detail"]
      and "same size" in entry["detail"], entry)
check("the manifest is byte for byte what the run wrote",
      hashlib.sha256(open(manifest, "rb").read()).hexdigest() == sealed)
book.register(case_dir, source=old)             # what a rescan of the folder does
check("a rescan, which reads the manifest's path again, does not undo it",
      row()["source"] == new, row()["source"])

print("\nan image that stores its own hash")
with open(manifest, "w", encoding="utf-8") as fh:
    json.dump({"summary": {"image": old, "image_size": 1 << 20, "mode": "carve",
                           "evidence": {"stored": {"md5": "AA" * 16}}},
               "files": []}, fh)
real = evidence_hash.stored_hashes
try:
    evidence_hash.stored_hashes = lambda reader, path="": {"md5": "bb" * 16}
    reply = locate(case_dir, new)
    check("a different stored hash is refused, though the size is the same",
          reply.status_code == 400 and "different image" in reply.get_json()["error"],
          reply.get_json())
    evidence_hash.stored_hashes = lambda reader, path="": {"md5": "aa" * 16}
    reply = locate(case_dir, new)
    check("the same stored hash is accepted, and named as the check",
          reply.status_code == 200 and "MD5 stored in the image" in reply.get_json()["how"],
          reply.get_json())
finally:
    evidence_hash.stored_hashes = real

print("\nthe page")
page = client.get("/").get_data(as_text=True)
check("offers it on a row whose evidence is gone",
      "data-locate" in page and "/api/case/evidence" in page and "locate it" in page)

print("\nALL CHECKS PASS" if ok else "\nFAILURES ABOVE")
sys.exit(0 if ok else 1)
