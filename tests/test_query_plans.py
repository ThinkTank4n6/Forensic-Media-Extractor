"""The statements the audit flagged are answered from an index (v2026.12.351).

Every statement the program runs against its own databases was listed with
SQLite's plan for it (docs/QUERIES.md, tools/query_audit.py). Most already
used an index. These are the ones that read a whole table to answer a
question about a few of its rows, and the hash server's summary, which
read every row of its access log -- under the lock every request waits
on -- to add up two counts per person.
"""
import _sandbox  # noqa: F401 -- program state goes to a temp folder, not the tree
import os
import sqlite3
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
sys.path.insert(0, PROJECT)

from fme.review import casedb, hashserver, stash

ok = True
root = tempfile.mkdtemp(prefix="fme_plans_")


def check(label, passed, detail=""):
    global ok
    ok &= bool(passed)
    print(f"   {label}: {bool(passed)}" + (f"  ({detail})" if detail and not passed else ""))


def plan(path, sql, params=()):
    con = sqlite3.connect(path)
    try:
        return "; ".join(str(r[-1]) for r in con.execute("EXPLAIN QUERY PLAN " + sql, params))
    finally:
        con.close()


def searched(text, table):
    """Answered by looking rows up, not by reading the table through."""
    return f"SCAN {table}" not in text or "COVERING INDEX" in text


print("the case")
case_path = os.path.join(root, "case.db")
case = casedb.CaseDB(case_path)
case.close()
got = plan(case_path, "DELETE FROM file_flags WHERE flag_id=?", (1,))
check("removing a flag finds its files by the flag", "SEARCH file_flags" in got, got)
got = plan(case_path, "SELECT flag_id FROM file_flags WHERE sha256=?", ("a",))
check("a file's flags are still found by the file", "SEARCH file_flags" in got, got)
got = plan(case_path, "SELECT sha256 FROM decisions WHERE category=?", (1,))
check("the files of a category by the category", "SEARCH decisions" in got, got)
got = plan(case_path, "SELECT sha256, value FROM derived WHERE rowid IN "
           "(SELECT rowid FROM derived WHERE kind=?) ORDER BY rowid", ("k",))
check("derived results of one kind without reading the others",
      "SCAN derived" not in got, got)

print("\nthe stash")
stash_path = os.path.join(root, "stash.db")
kept = stash.Stash(stash_path)
got = plan(stash_path, "SELECT category, COUNT(*) AS n FROM stash GROUP BY category")
check("its count by category is read from an index, with nothing sorted",
      "COVERING INDEX" in got and "TEMP B-TREE" not in got, got)

print("\nthe gallery's pages")
from fme.review import fileindex
index = fileindex.FileIndex()
rows = [{"rel_path": f"images/f{i:05d}.jpg", "kind": "image", "ext": "jpg",
         "size": (i * 7919) % 100003, "deleted": False, "sha256": f"{i:064x}",
         "source_path": f"/p/{i}.jpg", "mtime": f"2024-01-{1 + i % 28:02d}",
         "captured": "", "container": False} for i in range(3000)]
index.sync(rows)
for sort in ("name", "size", "type", "modified", "captured"):
    first = index.query(sort=sort, limit=50)["seqs"]
    expression = fileindex.SORTS[sort]
    text = "; ".join(str(r[-1]) for r in index._con.execute(
        f"EXPLAIN QUERY PLAN SELECT seq FROM files ORDER BY {expression} ASC, seq ASC "
        f"LIMIT 50 OFFSET 0"))
    check(f"a page sorted by {sort} is read in order from an index, not sorted again",
          "TEMP B-TREE" not in text and "INDEX" in text, text)
    by_hand = sorted(range(len(rows)), key=lambda i: (
        {"name": rows[i]["rel_path"].lower(), "size": rows[i]["size"],
         "type": rows[i]["ext"], "modified": rows[i]["mtime"],
         "captured": rows[i]["captured"]}[sort], i))[:50]
    check("  and is the same page", first == by_hand)
fresh = fileindex.FileIndex()
made = [r[0] for r in fresh._con.execute(
    "SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'i_sort_%'")]
check("an index for a sort is not made until a page is sorted that way", not made, made)

print("\nthe hash server's people and log")
accounts_path = os.path.join(root, "users.db")
accounts = hashserver.Accounts(accounts_path)
got = plan(accounts_path, "SELECT name, role, disabled FROM users WHERE token_hash=?", ("x",))
check("a request finds its person by the token's hash", "SEARCH users" in got, got)
got = plan(accounts_path, "SELECT who, action, COUNT(*) AS n, MAX(at) AS last "
           "FROM access GROUP BY who, action")
check("the summary's counts come from an index alone, with nothing sorted",
      "COVERING INDEX access_who" in got and "TEMP B-TREE" not in got, got)
got = plan(accounts_path, "SELECT who, detail FROM access WHERE action='contribute'")
check("contributions are read without reading past the lookups",
      "SEARCH access" in got, got)

print("\nthe summary says what it said")
token = accounts.add("Avery", "contribute")
accounts.add("Blake", "read")
import random
rng = random.Random(7)
expected = {}
for i in range(4000):
    who = rng.choice(["Avery", "Blake", "Casey"])
    action = rng.choice(["lookup", "lookup", "lookup", "contribute", "import", "sign-in"])
    case_name = f"DC26-{rng.randrange(40):04d}"
    detail = (f"{rng.randrange(900)} hash(es) as {case_name}" if action == "contribute"
              else f"{rng.randrange(900)} hash(es)")
    accounts.record(who, action, detail, "10.0.0.5", version="2026.12.351")
    entry = expected.setdefault(who, {"lookups": 0, "contributions": 0, "cases": set()})
    if action == "lookup":
        entry["lookups"] += 1
    elif action == "contribute":
        entry["contributions"] += 1
        entry["cases"].add(case_name)
summary = accounts.summary()
people = {p["who"]: p for p in summary["people"]}
check("every person is there", set(people) == set(expected), set(people))
check("lookups per person", all(people[w]["lookups"] == e["lookups"] for w, e in expected.items()))
check("contributions per person",
      all(people[w]["contributions"] == e["contributions"] for w, e in expected.items()))
check("distinct cases per person, the client's version not part of the name",
      all(people[w]["cases"] == len(e["cases"]) for w, e in expected.items()),
      {w: (people[w]["cases"], len(e["cases"])) for w, e in expected.items()})
check("the total of lookups", summary["lookups"] == sum(e["lookups"] for e in expected.values()))
last = max(r["at"] for r in accounts.access(5))
check("each person's latest time", max(p["last"] for p in people.values()) == last)
usage = {p["who"]: p for p in accounts.usage()["people"]}
check("the usage page agrees on lookups and cases",
      all(usage[w]["lookups"] == e["lookups"] and usage[w]["case_count"] == len(e["cases"])
          for w, e in expected.items()))
versions = accounts.client_versions()
check("and who runs which version", {v["version"] for v in versions} == {"2026.12.351"}
      and {v["who"] for v in versions} == set(expected))

print("\na report does not hold up a request")
rows = accounts._report("SELECT who, action, detail, at FROM access ORDER BY at")
next(rows)                                   # the report is part way through the log
done = []


def request():
    accounts.record("Avery", "lookup", "1 hash(es)", "10.0.0.5")
    done.append(accounts.identify(token))


worker = threading.Thread(target=request, daemon=True)
started = time.time()
worker.start()
worker.join(10)
check("a lookup is recorded and its person found while the report is being read",
      bool(done) and done[0] and time.time() - started < 5,
      f"{time.time() - started:.1f} s, {done}")
rest = sum(1 for _ in rows)
check("and the report reads on to the end", rest >= 3999, rest)
accounts.close()

print("\nALL CHECKS PASS" if ok else "\nFAILURES ABOVE")
sys.exit(0 if ok else 1)
