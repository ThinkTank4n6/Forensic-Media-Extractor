"""Upgrade (media_gui, v2026.11.345): a new release opens with no cases. Exit 1 = bug."""
import glob, os, sqlite3, sys, tempfile
root = tempfile.mkdtemp(); account = os.path.join(root, "LOCALAPPDATA", "ForensicMediaExtractor")
def registry_path(exe, fixed):                               # media_gui.REGISTRY_PATH, frozen
    if not fixed: return os.path.join(os.path.dirname(exe), "cases.db")   # beside the .exe
    target = os.path.join(account, "cases.db"); os.makedirs(account, exist_ok=True)
    found = glob.glob(os.path.join(os.path.dirname(os.path.dirname(exe)), "*", "cases.db"))
    if found and not os.path.exists(target):                 # the fix: per account, carried once
        with sqlite3.connect(max(found, key=os.path.getmtime)) as src, sqlite3.connect(target) as dst:
            src.backup(dst)
    return target
old_dir, new_exe = os.path.join(root, "FME-v344"), os.path.join(root, "FME-v346", "FME.exe")
os.makedirs(old_dir); os.makedirs(os.path.dirname(new_exe))
with sqlite3.connect(os.path.join(old_dir, "cases.db")) as db:   # what .344 kept beside its .exe
    db.execute("CREATE TABLE cases (out_dir TEXT)")
    db.executemany("INSERT INTO cases VALUES (?)", [(f"H:/Cases/{n}",) for n in range(40)])
with sqlite3.connect(registry_path(new_exe, "--fixed" in sys.argv)) as db:
    db.execute("CREATE TABLE IF NOT EXISTS cases (out_dir TEXT)")
    seen = db.execute("SELECT COUNT(*) FROM cases").fetchone()[0]
print(f"cases under the old release: 40   the new release shows: {seen}"); sys.exit(0 if seen == 40 else 1)
