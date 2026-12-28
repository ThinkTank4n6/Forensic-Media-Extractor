# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Christopher A. Tankelewicz (ThinkTank4n6)
"""List every statement FME runs against a database, with SQLite's plan.

    set FME_SQL_AUDIT=%TEMP%\\fme_sql      (Linux: export FME_SQL_AUDIT=/tmp/fme_sql)
    python tests/runner.py
    python tools/query_audit.py %TEMP%\\fme_sql > docs/QUERIES.md

With FME_SQL_AUDIT set, fme/sqlwatch.py writes each distinct statement a
process runs, once, with the answer to EXPLAIN QUERY PLAN. This script
joins what every process wrote and prints it by database, marking the
statements that read a whole table (SCAN) -- the ones to look at when a
table is large. A SCAN is not a fault by itself: reading every row of a
table is the right plan for a statement that wants every row.
"""
from __future__ import annotations

import collections
import glob
import json
import os
import re
import sys

# Tables that grow with the evidence: a SCAN of one of these is worth a look.
LARGE = {"derived", "decisions", "audit", "files", "hashes", "undo_items",
         "file_flags", "kept_ungraded", "access", "stash", "duplicates",
         "grade_changes", "masks"}
# Databases FME does not own and never writes: no index can be added to them.
NOT_OURS = {"evidence", "NSRL file", "map file"}


def scans(plan: str) -> list:
    """Tables read row by row with no index: "SCAN t", not "SCAN t USING
    INDEX i", which is a read in the index's order (a sorted page, a count
    from the index alone)."""
    found = set()
    for step in (plan or "").split(";"):
        m = re.search(r"\bSCAN (?:TABLE )?(\w+)", step)
        if m and "INDEX" not in step:
            found.add(m.group(1).lower())
    return sorted(found)


def main(folder: str) -> int:
    seen = collections.OrderedDict()
    for path in sorted(glob.glob(os.path.join(folder, "*.jsonl"))):
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row["db"].startswith("test:"):
                    continue              # a test's own scratch database
                key = (row["db"], row["sql"])
                if key not in seen or (row.get("plan") and not seen[key]):
                    seen[key] = row.get("plan", "")
    by_db = collections.defaultdict(list)
    for (db, sql), plan in seen.items():
        by_db[db].append((sql, plan))
    print("# Every statement FME runs against a database\n")
    print("Made by `tools/query_audit.py` from a run of the test suite with "
          "`FME_SQL_AUDIT` set; do not edit by hand. Values are taken out of "
          "each statement. **SCAN** marks a statement that reads, row by row "
          "and with no index, a whole table that grows with the evidence. "
          "That is the right plan for a statement that wants every row; "
          "CHANGELOG v2026.12.351 says which were changed and which left.\n")
    print(f"{len(seen)} statements in {len(by_db)} databases.\n")
    flagged = 0
    for db in sorted(by_db):
        rows = sorted(by_db[db])
        print(f"## {db} ({len(rows)})\n")
        if db in NOT_OURS:
            print("Not FME's own file: read-only, and no index can be added to it.\n")
        for sql, plan in rows:
            large = [t for t in scans(plan) if t in LARGE] if db not in NOT_OURS else []
            flagged += bool(large)
            mark = f" **SCAN {', '.join(large)}**" if large else ""
            print(f"- `{sql}`{mark}")
            if plan:
                print(f"  - plan: {plan}")
        print()
    print(f"{flagged} statements read a whole large table.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1
                  else os.environ.get("FME_SQL_AUDIT", "")))
