"""The time zones a report can be written in are there (v2026.12.353).

Windows has no time zone database Python can read. Without the tzdata
package no zone but UTC is known there, and a report asked for in Eastern
time is written in UTC. The package was in no requirements file and in no
build: the first full run of the tests on Windows found it, through four
tests that failed on a time. This one says it by name.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
sys.path.insert(0, PROJECT)

from fme.engines import timeutil

ok = True


def check(label, passed, detail=""):
    global ok
    ok &= bool(passed)
    print(f"   {label}: {bool(passed)}" + (f"  ({detail})" if detail and not passed else ""))


print("the zones")
for name in ("America/New_York", "America/Los_Angeles", "Europe/London", "Asia/Tokyo"):
    check(f"{name} is known", timeutil.zone(name) is not None,
          "no time zone database: pip install tzdata")
check("and there is a list for the examiner to choose from",
      len(timeutil.available_zones()) > 300, len(timeutil.available_zones()))
shown = timeutil.show("2024-06-01T14:00:00+00:00", "America/New_York")
check("a time is shown in the zone asked for, not in UTC",
      shown == "2024-06-01 10:00:00 -04:00 (EDT)", shown)

print("\nwhere it is declared")
text = open(os.path.join(PROJECT, "requirements.txt"), encoding="utf-8").read()
check("requirements.txt asks for tzdata",
      any(line.split("#")[0].strip().lower().startswith("tzdata") for line in text.splitlines()))
spec = open(os.path.join(PROJECT, "packaging", "fme.spec"), encoding="utf-8").read()
check("the Windows build bundles it, zones included",
      '"tzdata"' in spec and 'collect_submodules("tzdata")' in spec)
release = open(os.path.join(PROJECT, ".github", "workflows", "release_windows.yml"),
               encoding="utf-8").read()
check("and a build without it is refused", '"tzdata"' in release)

print("\nALL CHECKS PASS" if ok else "\nFAILURES ABOVE")
sys.exit(0 if ok else 1)
