"""Every statement FME runs against a database is timed (v2026.12.351).

SQLite keeps no slow-query log, so fme/sqlwatch.py is one: every database
the program opens is opened through it, and each statement's runs, time
and rows are kept under the statement's text with its values taken out.
This checks that the watching changes nothing a caller can see, that what
is kept never holds a value, that a slow run is counted, logged and
explained, and that no module opens a database behind its back.
"""
import _sandbox  # noqa: F401 -- program state goes to a temp folder, not the tree
import ast
import os
import sqlite3
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
sys.path.insert(0, PROJECT)

from fme import sqlwatch

ok = True
sqlwatch._quiet = True


def check(label, passed, detail=""):
    global ok
    ok &= bool(passed)
    print(f"   {label}: {bool(passed)}" + (f"  ({detail})" if detail and not passed else ""))


def stat(sql_part, db=None):
    for row in sqlwatch.snapshot()["statements"]:
        if sql_part in row["sql"] and (db is None or row["db"] == db):
            return row
    return None


print("a watched connection answers as sqlite3's own does")
sqlwatch.reset()
sqlwatch.set_threshold(600000)
plain = sqlite3.connect(":memory:")
watched = sqlwatch.named("test:t", ":memory:", check_same_thread=False)
check("it is a sqlite3.Connection", isinstance(watched, sqlite3.Connection))
for con in (plain, watched):
    con.row_factory = sqlite3.Row
    con.executescript("CREATE TABLE a (x INTEGER, y TEXT); CREATE INDEX a_x ON a(x);")
    con.executemany("INSERT INTO a VALUES (?,?)", ((i, f"v{i}") for i in range(1000)))
    con.commit()


def answers(con):
    out = []
    out.append([tuple(r) for r in con.execute("SELECT x, y FROM a WHERE x < ? ORDER BY x", (5,))])
    out.append(con.execute("SELECT COUNT(*) AS n FROM a").fetchone()["n"])
    cur = con.cursor()
    cur.execute("SELECT x FROM a ORDER BY x")
    out.append([tuple(r) for r in cur.fetchmany(3)])
    out.append(tuple(cur.fetchone()))
    out.append(len(cur.fetchall()))
    out.append(cur.fetchone())
    out.append(sum(1 for _ in con.execute("SELECT x FROM a")))        # past one batch
    # Every way of reading, mixed on one cursor: each row once, in order.
    cur = con.execute("SELECT x FROM a ORDER BY x")
    seen = []
    for r in cur:
        seen.append(r[0])
        if len(seen) == 2:
            break                                   # leaves a batch half read
    seen.append(next(cur)[0])
    seen.append(cur.fetchone()[0])
    seen.extend(r[0] for r in cur.fetchmany(300))  # across the held rows and past them
    for r in cur:
        seen.append(r[0])
        if len(seen) == 310:
            break
    seen.extend(r[0] for r in cur.fetchall())
    out.append(seen)
    out.append(cur.fetchone())
    out.append(cur.fetchmany(5))
    cur.execute("SELECT 1")                         # a new statement drops held rows
    out.append([tuple(r) for r in cur])
    out.append(tuple(next(con.execute("SELECT 7"))))
    out.append(con.execute("UPDATE a SET y='z' WHERE x < 10").rowcount)
    out.append({r["y"] for r in con.execute("SELECT y FROM a WHERE x IN (?,?,?)", (1, 2, 500))})
    with con:
        con.execute("DELETE FROM a WHERE x = ?", (999,))
    out.append(con.execute("SELECT COUNT(*) FROM a").fetchone()[0])
    out.append(con.execute("SELECT x FROM a WHERE x = -1").fetchone())
    out.append(dict(con.execute("SELECT x, y FROM a WHERE x > 995")))
    out.append(seen == sorted(seen) and len(seen) == len(set(seen)))
    try:
        con.execute("SELECT nope FROM a")
        out.append("no error")
    except sqlite3.OperationalError as exc:
        out.append(str(exc))
    return out


mine, theirs = answers(watched), answers(plain)
check("every answer is the same", mine == theirs,
      next((f"{a!r} != {b!r}" for a, b in zip(mine, theirs) if a != b), ""))
check("a row is still the caller's row factory's",
      isinstance(watched.execute("SELECT 1 AS one").fetchone(), sqlite3.Row))

print("\nwhat is kept")
row = stat("SELECT x, y FROM a WHERE x < ?")
check("the statement, once, with its run counted", row and row["runs"] == 1)
check("and the rows it returned", row and row["rows"] == 5, row)
row = stat("INSERT INTO a VALUES")
check("rows written by executemany are counted", row and row["rows"] == 1000, row)
row = stat("SELECT x FROM a", "test:t")
check("rows read by iterating are counted", stat("SELECT x FROM a")["rows"] >= 1000)
row = stat("SELECT nope")
check("a statement that failed is counted as an error", row and row["errors"] == 1)
check("under the name the connection was given",
      {r["db"] for r in sqlwatch.snapshot()["statements"]} == {"test:t"})

print("\nno value is kept")
secret_hash = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
watched.execute(f"SELECT y FROM a WHERE y = '{secret_hash}' AND x = 4417 AND y != 'O''Brien'")
watched.execute("SELECT y FROM a WHERE y = ?", ("C:\\Cases\\2026-0412\\suspect.jpg",))
kept = repr(sqlwatch.snapshot())
check("not a quoted value written into the statement", secret_hash not in kept)
check("not a number written into it", "4417" not in kept)
check("not a parameter", "suspect" not in kept and "2026-0412" not in kept)
check("placeholder lists of any length are one statement",
      sqlwatch.normalize("SELECT 1 WHERE x IN (?,?,?)") == sqlwatch.normalize("SELECT 1 WHERE x IN (?, ?)"))
check("and so are multi-row inserts",
      sqlwatch.normalize("INSERT INTO t VALUES (?,?),(?,?),(?,?)")
      == sqlwatch.normalize("INSERT INTO t VALUES (?,?)"))
check("names in double quotes are kept: they are tables and columns",
      '"my table"' in sqlwatch.normalize('SELECT "col 1" FROM "my table" WHERE k = \'v\''))
check("a column named with a digit is not taken for a number",
      "sha256" in sqlwatch.normalize("SELECT sha256, md5 FROM t WHERE t2.c1 = 3"))

print("\na slow run")
sqlwatch.reset()
log = os.path.join(tempfile.mkdtemp(prefix="fme_sqlwatch_"), "slow.log")
sqlwatch.set_log(log)
sqlwatch.set_threshold(1)                        # one millisecond
big = sqlwatch.named("test:big", ":memory:")
big.execute("CREATE TABLE derived (sha256 TEXT, kind TEXT, value TEXT)")
big.executemany("INSERT INTO derived VALUES (?,?,?)",
                ((f"{i:064x}", "k%d" % (i % 7), "x" * 40) for i in range(120000)))
big.commit()
rows = big.execute("SELECT sha256 FROM derived WHERE kind = ?", ("k3",)).fetchall()
snap = sqlwatch.snapshot()
row = stat("FROM derived WHERE kind")
check("is counted as slow", row and row["slow"] == 1, row)
check("with how SQLite answered it: a scan of the table",
      row and "SCAN" in row["plan"] and "derived" in row["plan"], row and row["plan"])
event = next((e for e in snap["events"] if "WHERE kind" in e["sql"]), None)
check("is in the list of slow runs with its rows and time",
      event and event["rows"] == len(rows) and event["seconds"] > 0.001, event)
check("is written to the log file, without its value",
      os.path.exists(log) and "FROM derived WHERE kind = ?" in open(log).read()
      and "k3" not in open(log).read())
big.execute("CREATE INDEX derived_kind ON derived(kind)")
check("and its worst time is kept", row["worst"] > 0 and row["worst"] + 0.001 >= row["average"])
check("the totals add up", snap["total_slow"] >= 1 and snap["total_runs"] >= 3
      and abs(sum(r["share"] for r in snap["statements"]) - 1) < 0.01)

print("\na statement slow in a loop")
sqlwatch.reset()
before = os.path.getsize(log)
for _ in range(250):
    big.execute("SELECT COUNT(*) FROM derived WHERE value LIKE ?", ("%y",)).fetchone()
row = stat("WHERE value LIKE")
written = open(log).read()[before:].count("value LIKE")
check("every slow run is counted", row["slow"] == 250, row["slow"])
check("but the console and the log are told a handful of times, not 250",
      3 <= written <= 6, written)

print("\nthe threshold")
for bad in (0, -5, 600001, "abc", None, float("nan")):
    try:
        sqlwatch.set_threshold(bad)
        check(f"{bad!r} is refused", False)
    except (TypeError, ValueError):
        check(f"{bad!r} is refused", True)
check("250 ms is taken", abs(sqlwatch.set_threshold(250) - 0.25) < 1e-9)
check("and reported", sqlwatch.snapshot()["threshold_ms"] == 250)

print("\nit cannot grow for ever")
sqlwatch.reset()
many = sqlwatch.named("test:many", ":memory:")
for i in range(sqlwatch.MAX_STATEMENTS + 50):
    many.execute(f'SELECT 1 AS "c{i}"')
snap = sqlwatch.snapshot()
check("past the limit, statements are counted together",
      len(snap["statements"]) <= sqlwatch.MAX_STATEMENTS + 1
      and any(r["sql"] == "(other statements)" and r["runs"] >= 50 for r in snap["statements"]),
      len(snap["statements"]))

print("\nnothing opens a database behind its back")
found = []
for folder, _dirs, files in os.walk(os.path.join(PROJECT, "fme")):
    if os.sep + "vendor" in folder:
        continue                                  # other people's readers, read-only
    for name in files:
        if not name.endswith(".py") or name == "sqlwatch.py":
            continue
        path = os.path.join(folder, name)
        tree = ast.parse(open(path, encoding="utf-8").read())
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "connect"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "sqlite3"):
                found.append(f"{os.path.relpath(path, PROJECT)}:{node.lineno}")
check("no module outside fme/sqlwatch.py calls sqlite3.connect", not found, ", ".join(found))

print("\nthe program's own databases are watched")
sqlwatch.reset()
from fme.review import casedb, registry
root = tempfile.mkdtemp(prefix="fme_sqlwatch_case_")
case = casedb.CaseDB(os.path.join(root, "case.db"))
case.set_category(["ab" * 32], 1)
reg = registry.CaseRegistry(os.path.join(root, "cases.db"))
reg.cases()
names = {r["db"] for r in sqlwatch.snapshot()["statements"]}
check("the case", "case" in names, names)
check("the case list", "case list" in names, names)

print("\nHelp > Database activity")
from fme.web import media_gui
client = media_gui.app.test_client()
got = client.get("/api/dbwatch").get_json()
check("the route answers with the statements",
      got["ok"] and any(r["db"] == "case" for r in got["statements"]))
check("a reset without the page's header is refused",
      client.post("/api/dbwatch/reset").status_code == 403)
head = {"X-FME-Request": "1", "Content-Type": "application/json"}
check("a threshold that is not a number is refused",
      client.post("/api/dbwatch/threshold", data='{"ms": "soon"}', headers=head).status_code == 400)
answer = client.post("/api/dbwatch/threshold", data='{"ms": 400}', headers=head).get_json()
check("a threshold is set", answer["threshold_ms"] == 400)
from fme.review import settings
check("and remembered", settings.load().get("slow_query_ms") == "400")
answer = client.post("/api/dbwatch/reset", data="{}", headers=head).get_json()
check("a reset starts the count again", answer["total_runs"] == 0 and answer["threshold_ms"] == 400)
page = client.get("/").get_data(as_text=True)
check("the page has the view and the Help entry",
      'id="db-modal"' in page and "Database activity" in page and "openDb" in page)

print("\nALL CHECKS PASS" if ok else "\nFAILURES ABOVE")
sys.exit(0 if ok else 1)
