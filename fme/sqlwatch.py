# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Christopher A. Tankelewicz (ThinkTank4n6)
"""Every statement FME runs against a SQLite file, timed.

SQLite keeps no slow-query log: it is a library inside this process, and
the only one who can time a statement is the caller. So every database
FME opens is opened through ``connect()`` here, which hands back an
ordinary ``sqlite3`` connection whose cursors keep three numbers for each
statement: how often it ran, how long SQLite spent in it (running it and
handing back its rows), and how many rows it returned or changed.

A statement is known by its text with every value taken out, so the
record never holds a hash, a path or a case number -- only the shape of
the question. A run that takes longer than the threshold is a *slow* run:
it is counted, printed to the console, written to the log file if one was
named, and the first time a statement is slow SQLite is asked how it
answers it (``EXPLAIN QUERY PLAN``), which is where "SCAN derived" shows
that an index is missing.

Nothing here changes what a statement does or returns. Reading rows by
iterating a cursor is done 256 rows at a time rather than one, so that
the time measured is SQLite's and not the caller's work between rows;
the rows not yet asked for are held, and every way of reading takes
from them first.

Help > Database activity in the interface shows what this module holds.
"""
from __future__ import annotations

import collections
import os
import re
import sqlite3
import threading
import time

__all__ = ["connect", "named", "snapshot", "reset", "threshold", "set_threshold",
           "set_log", "normalize", "DEFAULT_MS"]

DEFAULT_MS = 250            # a run longer than this is slow
MAX_STATEMENTS = 600        # distinct statements kept; the rest are "other"
MAX_EVENTS = 200            # slow runs remembered, newest last
MAX_SQL = 600               # characters of a statement kept
BATCH = 256                 # rows fetched at a time when a cursor is iterated
LOG_BYTES = 1_000_000       # the log file is started again past this
SAY_FIRST = 3               # slow runs of one statement said in full ...
SAY_EVERY = 100             # ... and then one in this many

_lock = threading.Lock()
_stats: dict = {}                       # (db, statement) -> _Stat
_events = collections.deque(maxlen=MAX_EVENTS)
_keys: dict = {}                        # raw SQL -> normalized statement
_since = time.time()
_threshold = None                       # seconds; None = read the environment
_log_path = ""
_quiet = False                          # tests: no console lines


def _after_fork() -> None:
    # A child made by fork while another thread held the lock would wait on
    # it for ever. FME's own workers are spawned, not forked; this is for
    # whatever imports it that is not.
    global _lock
    _lock = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)


class _Stat:
    __slots__ = ("runs", "slow", "errors", "seconds", "worst", "rows",
                 "plan", "last")

    def __init__(self):
        self.runs = self.slow = self.errors = self.rows = 0
        self.seconds = self.worst = 0.0
        self.plan = ""
        self.last = 0.0


_STRING = re.compile(r"'(?:[^']|'')*'")
_BLOB = re.compile(r"\b[xX]'[0-9a-fA-F]*'")
_NUMBER = re.compile(r"(?<![\w.\"\[$:@?])-?\b\d+(?:\.\d+)?\b")
_PLACEHOLDERS = re.compile(r"\(\s*\?(?:\s*,\s*\?)+\s*\)")
_VALUES = re.compile(r"(\(\?\+\))(?:\s*,\s*\(\?\+\))+")
_SPACE = re.compile(r"\s+")


def normalize(sql) -> str:
    """*sql* with its values taken out: the shape of the statement.

    Quoted text and numbers become ``?``; a list of placeholders of any
    length becomes ``(?+)``, so ``IN (?,?,?)`` and ``IN (?,?)`` are one
    statement. Names in double quotes or brackets are kept: they are
    table and column names.
    """
    text = str(sql)
    text = _BLOB.sub("?", text)
    text = _STRING.sub("?", text)
    text = _NUMBER.sub("?", text)
    text = _SPACE.sub(" ", text).strip()
    text = _PLACEHOLDERS.sub("(?+)", text)
    text = _VALUES.sub(r"\1", text)
    if len(text) > MAX_SQL:
        text = text[:MAX_SQL] + " ..."
    return text


def _key(sql) -> str:
    if type(sql) is not str:
        return normalize(sql)
    key = _keys.get(sql)
    if key is None:
        key = normalize(sql)
        if len(_keys) < 4 * MAX_STATEMENTS:     # f-string SQL must not grow this for ever
            _keys[sql] = key
    return key


def threshold() -> float:
    """Seconds past which a run is slow."""
    if _threshold is not None:
        return _threshold
    try:
        ms = float(os.environ.get("FME_SLOW_QUERY_MS", "") or DEFAULT_MS)
    except ValueError:
        ms = DEFAULT_MS
    return max(0.001, ms / 1000.0)


def set_threshold(ms) -> float:
    """Set the threshold in milliseconds (1 to 600,000); returns seconds."""
    global _threshold
    ms = float(ms)
    if not 1 <= ms <= 600_000:           # also refuses NaN
        raise ValueError("the threshold is between 1 and 600,000 milliseconds")
    _threshold = ms / 1000.0
    return _threshold


def set_log(path) -> None:
    """Name the file slow runs are written to ('' for none)."""
    global _log_path
    _log_path = os.fspath(path) if path else ""


def _stat(db, key) -> _Stat:
    """The record for one statement; call with the lock held."""
    stat = _stats.get((db, key))
    if stat is None:
        if len(_stats) >= MAX_STATEMENTS:
            key = "(other statements)"
            stat = _stats.get((db, key))
            if stat is not None:
                return stat
        stat = _stats[(db, key)] = _Stat()
    return stat


def _write_log(line) -> None:
    path = _log_path
    if not path:
        return
    try:
        if os.path.exists(path) and os.path.getsize(path) > LOG_BYTES:
            os.replace(path, path + ".1")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass                              # a log that cannot be written stops nothing


# FME_SQL_AUDIT=<folder>: every distinct statement this process runs is
# written there once, with how SQLite answers it. Running the test suite
# with it set is how docs/QUERIES.md is made (tools/query_audit.py).
_AUDIT = os.environ.get("FME_SQL_AUDIT", "")


def _audit_line(db, key, plan) -> None:
    try:
        import json
        os.makedirs(_AUDIT, exist_ok=True)
        with open(os.path.join(_AUDIT, f"{os.getpid()}.jsonl"), "a",
                  encoding="utf-8") as fh:
            fh.write(json.dumps({"db": db, "sql": key, "plan": plan}) + "\n")
    except OSError:
        pass


class _Run:
    """One execution of one statement, from execute() to its last row."""
    __slots__ = ("db", "key", "sql", "params", "seconds", "rows", "event")

    def __init__(self, db, sql, params):
        self.db = db
        self.key = _key(sql)
        self.sql = sql
        self.params = params
        self.seconds = 0.0
        self.rows = 0
        self.event = None

    def add(self, cursor, seconds, rows=0, first=False, error=False):
        before = self.seconds
        self.seconds = total = before + seconds
        self.rows += rows
        limit = threshold()
        crossed = before <= limit < total
        with _lock:
            stat = _stat(self.db, self.key)
            if first:
                stat.runs += 1
                stat.last = time.time()
            if error:
                stat.errors += 1
            stat.seconds += seconds
            stat.rows += rows
            if total > stat.worst:
                stat.worst = total
            if crossed:
                stat.slow += 1
                self.event = {"at": time.time(), "db": self.db, "sql": self.key,
                              "seconds": total, "rows": self.rows}
                _events.append(self.event)
            elif self.event is not None:
                self.event["seconds"] = total
                self.event["rows"] = self.rows
            need_plan = crossed and not stat.plan
            known = stat.plan
            audit = _AUDIT and first and stat.runs == 1
            nth = stat.slow
        if not (audit or crossed):
            return
        try:                              # telling of it must never fail the statement
            if audit:
                _audit_line(self.db, self.key, _plan(cursor, self.sql, self.params))
            if not crossed:
                return
            plan = known
            if need_plan:
                plan = _plan(cursor, self.sql, self.params)
                if plan:
                    with _lock:
                        _stat(self.db, self.key).plan = plan
            # A statement slow ten thousand times in a loop is said three
            # times and then every hundredth; the count has them all.
            if nth > SAY_FIRST and nth % SAY_EVERY:
                return
            line = (f"[slow query] {self.db}: {total:.2f} s so far"
                    + (f" (slow {nth:,} times)" if nth > SAY_FIRST else "")
                    + f" -- {self.key[:200]}"
                    + (f" -- plan: {plan[:200]}" if plan else ""))
            if not _quiet:
                print(line, flush=True)
            _write_log(time.strftime("%Y-%m-%d %H:%M:%S ") + line)
        except Exception:
            pass


_PLANNABLE = ("select", "with", "insert", "update", "delete", "replace")


def _plan(cursor, sql, params) -> str:
    """How SQLite answers *sql*, as one line; '' when it cannot be asked."""
    try:
        if type(sql) is not str or not sql.lstrip().lower().startswith(_PLANNABLE):
            return ""
        if isinstance(params, (list, tuple)) and params \
                and isinstance(params[0], (list, tuple, dict)):
            params = params[0]            # executemany: the first row stands for all
        raw = sqlite3.Cursor(cursor.connection)     # not a watched one
        try:
            rows = raw.execute("EXPLAIN QUERY PLAN " + sql, params or ()).fetchall()
        finally:
            raw.close()
        return "; ".join(str(tuple(row)[-1]) for row in rows)[:MAX_SQL]
    except Exception:
        return ""


class _Cursor(sqlite3.Cursor):
    """A cursor that times what it runs. Everything else is sqlite3's.

    Rows read by iterating are fetched BATCH at a time and held in
    ``_fme_rows`` until asked for; every way of reading (iterating twice,
    ``next``, ``fetchone``/``fetchmany``/``fetchall``) takes from there
    first, so mixing them returns each row once and in order, as
    sqlite3's own cursor does.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._fme = None
        self._fme_rows = collections.deque()

    def _fme_start(self, sql, params, run_it):
        self._fme_rows.clear()
        run = self._fme = _Run(getattr(self.connection, "_fme_db", "?"), sql, params)
        start = time.perf_counter()
        try:
            result = run_it()
        except BaseException:
            run.add(self, time.perf_counter() - start, first=True, error=True)
            run.params = None
            raise
        changed = self.rowcount if self.description is None else 0
        run.add(self, time.perf_counter() - start,
                rows=changed if changed and changed > 0 else 0, first=True)
        if self.description is None:
            run.params = None             # nothing more to read: let the values go
        return result

    def execute(self, sql, parameters=(), /):
        return self._fme_start(sql, parameters,
                               lambda: super(_Cursor, self).execute(sql, parameters))

    def executemany(self, sql, seq_of_parameters, /):
        # The rows may be a generator, read once: the plan is asked without them.
        keep = seq_of_parameters if isinstance(seq_of_parameters, (list, tuple)) else None
        return self._fme_start(
            sql, keep, lambda: super(_Cursor, self).executemany(sql, seq_of_parameters))

    def executescript(self, sql_script, /):
        return self._fme_start(
            "(a script of statements)", None,
            lambda: super(_Cursor, self).executescript(sql_script))

    def _fme_more(self, start, rows):
        run = self._fme
        if run is not None:
            run.add(self, time.perf_counter() - start, rows=rows)

    def fetchone(self):
        if self._fme_rows:
            return self._fme_rows.popleft()
        start = time.perf_counter()
        row = super().fetchone()
        self._fme_more(start, 0 if row is None else 1)
        return row

    def fetchmany(self, size=None):
        size = self.arraysize if size is None else size
        held = self._fme_rows
        rows = []
        while held and len(rows) < size:
            rows.append(held.popleft())
        if len(rows) < size:
            start = time.perf_counter()
            more = super().fetchmany(size - len(rows))
            self._fme_more(start, len(more))
            rows.extend(more)
        return rows

    def fetchall(self):
        rows = list(self._fme_rows)
        self._fme_rows.clear()
        start = time.perf_counter()
        more = super().fetchall()
        self._fme_more(start, len(more))
        return rows + more if rows else more

    def _fme_batch(self) -> bool:
        """Read the next BATCH rows into the held ones; False at the end."""
        start = time.perf_counter()
        rows = super().fetchmany(BATCH)
        self._fme_more(start, len(rows))
        self._fme_rows.extend(rows)
        return bool(rows)

    def __iter__(self):
        held = self._fme_rows
        while True:
            while held:
                yield held.popleft()
            if not self._fme_batch():
                return

    def __next__(self):
        if not self._fme_rows and not self._fme_batch():
            raise StopIteration
        return self._fme_rows.popleft()


class _Connection(sqlite3.Connection):
    """A connection whose cursors are watched ones, and whose commits are timed."""

    def cursor(self, factory=_Cursor):
        return super().cursor(factory)

    # sqlite3's own shortcuts make a plain cursor without asking cursor(),
    # so each is spelled out here over a watched one.
    def execute(self, sql, parameters=(), /):
        return self.cursor().execute(sql, parameters)

    def executemany(self, sql, seq_of_parameters, /):
        return self.cursor().executemany(sql, seq_of_parameters)

    def executescript(self, sql_script, /):
        return self.cursor().executescript(sql_script)

    def commit(self):
        start = time.perf_counter()
        try:
            return super().commit()
        finally:
            spent = time.perf_counter() - start
            if spent >= 0.001:            # a commit with nothing to write is not counted
                _Run(getattr(self, "_fme_db", "?"), "COMMIT", None).add(
                    None, spent, first=True)


def _label(database, db) -> str:
    if db:
        return str(db)
    name = str(database)
    if name.startswith("file:"):
        name = name.split("?", 1)[0]
    name = os.path.basename(name.replace("\\", "/")) or name
    return name[:40] or "?"


def connect(database, *args, db="", **kwargs):
    """``sqlite3.connect`` with the connection watched.

    *db* is the name the statements are filed under ("case", "hash
    store"); without it, the file's own name. Every other argument is
    sqlite3's. A caller that passes its own ``factory`` gets it, unwatched.
    """
    kwargs.setdefault("factory", _Connection)
    con = sqlite3.connect(database, *args, **kwargs)
    try:
        con._fme_db = _label(database, db)
    except AttributeError:
        pass                              # the caller's own factory, without a __dict__
    return con


def named(db, database, *args, **kwargs):
    """``connect`` with the name first: ``named("case", path, ...)``."""
    return connect(database, *args, db=db, **kwargs)


def snapshot() -> dict:
    """What has been measured since the program started (or the last reset)."""
    with _lock:
        rows = [{"db": db, "sql": key, "runs": s.runs, "slow": s.slow,
                 "errors": s.errors, "seconds": round(s.seconds, 4),
                 "worst": round(s.worst, 4),
                 "average": round(s.seconds / s.runs, 5) if s.runs else 0.0,
                 "rows": s.rows, "plan": s.plan, "last": s.last}
                for (db, key), s in _stats.items()]
        events = [dict(e) for e in _events]
    total = sum(r["seconds"] for r in rows)
    for r in rows:
        r["share"] = round(r["seconds"] / total, 4) if total else 0.0
    rows.sort(key=lambda r: (-r["seconds"], r["db"], r["sql"]))
    events.reverse()
    return {"since": _since, "threshold_ms": round(threshold() * 1000, 3),
            "statements": rows, "events": events,
            "total_seconds": round(total, 3),
            "total_runs": sum(r["runs"] for r in rows),
            "total_slow": sum(r["slow"] for r in rows),
            "log": _log_path}


def reset() -> None:
    """Forget what was measured; the threshold and the log file stay."""
    global _since
    with _lock:
        _stats.clear()
        _events.clear()
        _since = time.time()


def report(limit: int = 15) -> str:
    """The statements that used the most time, as text for a log or the console."""
    snap = snapshot()
    lines = [f"Database activity: {snap['total_runs']:,} statements, "
             f"{snap['total_seconds']:.1f} s in SQLite, {snap['total_slow']:,} "
             f"slow (over {snap['threshold_ms']:g} ms)"]
    for r in snap["statements"][:limit]:
        lines.append(f"  {r['seconds']:8.2f} s  {r['runs']:>8,} runs  "
                     f"{r['slow']:>4} slow  worst {r['worst']:.2f} s  "
                     f"[{r['db']}] {r['sql'][:160]}")
        if r["plan"]:
            lines.append(f"            plan: {r['plan'][:200]}")
    return "\n".join(lines)
