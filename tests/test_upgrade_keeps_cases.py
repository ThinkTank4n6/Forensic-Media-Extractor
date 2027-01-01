"""A new release opens with the case list and hash store the last one kept
(v2026.11.346).

Each release is extracted to a folder of its own, and a frozen build kept its
case list (cases.db) and its default hash store beside its .exe: every
upgrade opened "No cases yet" and, unless a store path had been set, an
empty store, the old ones left in the previous release's folder. Settings
were already kept per Windows account and survived; these now live beside
them, and the first run of a release brings them over from the release next
to it. tools/repro/repro_upgrade_loses_cases.py is the same thing in twenty
lines (exit 1 without --fixed).

Run as a frozen build would be -- sys.frozen set, the .exe in a release
folder, the per-account folder in a temporary place -- in a child process,
so the module is loaded the way the .exe loads it:

  * the case list and the store come over from the release beside it, whole;
  * from the newest such release, when there are several;
  * never a cases.db some other program left in a neighboring folder;
  * never over a case list the account already has;
  * a store whose path was set is left where it was set;
  * results no longer default to inside the release folder.
"""
import _sandbox  # noqa: F401
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
sys.path.insert(0, PROJECT)

from fme.review import hashstore, registry  # noqa: E402

ok = True


def check(label, good, detail=""):
    global ok
    ok &= bool(good)
    print(f"  {label}{(': ' + str(detail)) if detail != '' else ''} -- {'ok' if good else 'WRONG'}")


ROOT = os.path.join(tempfile.gettempdir(), "upgrade_keeps-") + str(os.getpid())
shutil.rmtree(ROOT, ignore_errors=True)
DOWNLOADS = os.path.join(ROOT, "Downloads")


def release(version, cases=0, hashes=0, age=0):
    folder = os.path.join(DOWNLOADS, f"FME-v{version}-windows")
    os.makedirs(folder, exist_ok=True)
    if cases:
        reg = registry.CaseRegistry(os.path.join(folder, "cases.db"))
        for n in range(cases):
            case = os.path.join(ROOT, "H", f"{version}-{n}")
            os.makedirs(case, exist_ok=True)
            reg.register(case, case_number=f"DC25-{n}")
        reg.close()
    if hashes:
        store = hashstore.HashStore(os.path.join(folder, "hash_store.db"), create=True)
        store.close() if hasattr(store, "close") else None
        # closing(): "with connect()" commits and leaves the file open, and
        # Windows deletes no open file.
        with closing(sqlite3.connect(os.path.join(folder, "hash_store.db"))) as db, db:
            db.executemany("INSERT INTO hashes (digest, algo, source_id, category) "
                           "VALUES (?, 'sha256', 1, 1)", [(f"{n:064x}",) for n in range(hashes)])
    for name in ("cases.db", "hash_store.db"):
        path = os.path.join(folder, name)
        if os.path.exists(path):
            stamp = time.time() - age
            os.utime(path, (stamp, stamp))
    return folder


PROBE = r"""
import json, os, sqlite3, sys
sys.path.insert(0, os.environ["PROJECT"])
sys.frozen = True
sys.executable = os.environ["EXE"]
from fme.web import media_gui as g
def count(path, table):
    if not os.path.exists(path):
        return None
    with sqlite3.connect(path) as db:
        return db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
print(json.dumps({"state": g.STATE_DIR, "registry": g.REGISTRY_PATH, "store": g.STORE_PATH,
                  "cases": count(g.REGISTRY_PATH, "cases"),
                  "hashes": count(g.STORE_PATH, "hashes"),
                  "out_root": g.DEFAULT_OUT_ROOT, "carried": g.CARRIED_OVER}))
"""


def run_release(folder, account, settings=None):
    env = {k: v for k, v in os.environ.items() if k != "FME_DATA_DIR"}
    env.update(PROJECT=PROJECT, EXE=os.path.join(folder, "ForensicMediaExtractor.exe"),
               LOCALAPPDATA=account, XDG_CONFIG_HOME=account, HOME=os.path.join(ROOT, "home"))
    if settings is not None:
        where = os.path.join(account, "forensic-media-extractor" if os.name != "nt"
                             else "ForensicMediaExtractor")
        os.makedirs(where, exist_ok=True)
        with open(os.path.join(where, "settings.json"), "w", encoding="utf-8") as fh:
            json.dump(settings, fh)
    done = subprocess.run([sys.executable, "-c", PROBE], env=env, capture_output=True,
                          text=True, cwd=ROOT)
    if done.returncode:
        print(done.stderr[-1500:])
        return {}
    return json.loads(done.stdout.strip().splitlines()[-1])


print("Upgrading from the release beside it")
release("2026.11.344", cases=40, hashes=25)
new = release("2026.11.346")
account = os.path.join(ROOT, "account-a")
got = run_release(new, account)
check("the 40 cases are there", got.get("cases") == 40, got.get("cases"))
check("and the store's 25 hashes", got.get("hashes") == 25, got.get("hashes"))
check("kept per account now, not in the release folder",
      got.get("registry", "").startswith(account) and got.get("store", "").startswith(account),
      got.get("registry"))
check("results no longer default to inside the release folder",
      not got.get("out_root", "").startswith(DOWNLOADS), got.get("out_root"))
check("nor under Documents, which Windows may sync to OneDrive",
      "Documents" not in got.get("out_root", "").split(os.sep), got.get("out_root"))
check("the originals are left where they were",
      os.path.exists(os.path.join(DOWNLOADS, "FME-v2026.11.344-windows", "cases.db")))
again = run_release(release("2026.11.347"), account)
check("the next release reads the same list, and brings nothing over",
      again.get("cases") == 40 and not any(again.get("carried", {}).values()), again.get("carried"))

print("Several earlier releases: the newest")
shutil.rmtree(DOWNLOADS)
release("2026.11.340", cases=5, age=86400 * 30)
release("2026.11.344", cases=12, age=60)
got = run_release(release("2026.11.346"), os.path.join(ROOT, "account-b"))
check("the list the examiner used last", got.get("cases") == 12, got.get("cases"))

print("Not another program's file")
shutil.rmtree(DOWNLOADS)
other = os.path.join(DOWNLOADS, "SomeOtherTool")
os.makedirs(other)
with closing(sqlite3.connect(os.path.join(other, "cases.db"))) as db, db:
    db.execute("CREATE TABLE tickets (id INTEGER)")
got = run_release(release("2026.11.346"), os.path.join(ROOT, "account-c"))
check("a cases.db without FME's tables is not taken", not got.get("carried", {}).get("cases.db")
      and got.get("cases") in (0, None), got.get("carried"))

print("An account that already has a list")
shutil.rmtree(DOWNLOADS)
account = os.path.join(ROOT, "account-d")
release("2026.11.344", cases=3)
first = run_release(release("2026.11.345"), account)
release("2026.11.344", cases=9)                   # more cases appear in an old folder
second = run_release(release("2026.11.346"), account)
check("is not overwritten", first.get("cases") == 3 and second.get("cases") == 3,
      (first.get("cases"), second.get("cases")))

print("A store whose path was set")
shutil.rmtree(DOWNLOADS)
release("2026.11.344", hashes=7)
shared = os.path.join(ROOT, "share", "office_store.db")
got = run_release(release("2026.11.346"), os.path.join(ROOT, "account-e"),
                  settings={"store_path": shared})
check("is used where it was set, and nothing is brought over for it",
      got.get("store") == shared and not got.get("carried", {}).get("hash_store.db"),
      (got.get("store"), got.get("carried")))

print("A store too large to copy")
shutil.rmtree(DOWNLOADS)
old = release("2026.11.344", hashes=11)
new = release("2026.11.346")
MOVE = r"""
import json, os, sys
sys.path.insert(0, os.environ["PROJECT"])
from fme.web import media_gui as g
g._COPY_LIMIT = 0                      # every store is "large"
state = os.environ["STATE"]
os.makedirs(state, exist_ok=True)
came = g._carry_over("hash_store.db", state, os.environ["NEW"])
print(json.dumps({"came": came, "there": os.path.exists(os.path.join(state, "hash_store.db"))}))
"""
env = dict(os.environ, PROJECT=PROJECT, NEW=new, STATE=os.path.join(ROOT, "state-f"))
done = subprocess.run([sys.executable, "-c", MOVE], env=env, capture_output=True, text=True)
moved = json.loads(done.stdout.strip().splitlines()[-1]) if done.returncode == 0 else {}
check("is moved, not copied: it is in the account's folder and no longer in the old one",
      moved.get("there") and not os.path.exists(os.path.join(old, "hash_store.db")),
      moved or done.stderr[-300:])
with closing(sqlite3.connect(os.path.join(ROOT, "state-f", "hash_store.db"))) as db:
    count = db.execute("SELECT COUNT(*) FROM hashes").fetchone()[0]
check("whole", count == 11, count)

shutil.rmtree(ROOT, ignore_errors=True)
print("\nALL CHECKS PASS" if ok else "\nFAILURES ABOVE")
sys.exit(0 if ok else 1)
