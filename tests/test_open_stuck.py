"""Reopening a case says which part of "Restoring earlier work" it is on,
and a step that hangs prints what every thread is doing (v2026.12.348).

An examiner's older cases sat on "Restoring earlier work on the case" with
nothing in the console, so there was nothing to say what it was waiting
for. Each step of the restore is now named on the page (the stage's
detail), a slow step is timed in the console, and a step still going after
STUCK_SECONDS prints every thread's stack.
"""
import _sandbox  # noqa: F401 -- program state goes to a temp folder
import contextlib
import io
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from fme.web import media_gui  # noqa: E402

ok = True


def check(label, good, detail=""):
    global ok
    ok &= bool(good)
    print(f"  {label}{(': ' + str(detail)) if detail != '' else ''} -- "
          f"{'ok' if good else 'WRONG'}")


def main():
    saved = media_gui.STUCK_SECONDS
    media_gui.STUCK_SECONDS = 0.3
    with media_gui.OPENING_LOCK:
        media_gui.OPENING["stuck348"] = {"stage": "Starting", "stages": ["Starting"]}
    err = io.StringIO()
    try:
        step = media_gui._restore_steps("stuck348", "/cases/older")
        step("Opening the case database")
        with media_gui.OPENING_LOCK:
            shown = dict(media_gui.OPENING["stuck348"])
        check("the page is told the step", shown.get("detail") == "Opening the case database"
              and shown.get("stage") == "Restoring earlier work on the case", shown)
        with contextlib.redirect_stderr(err):
            # faulthandler writes to the file it is given; give it ours.
            real = sys.stderr
            sys.stderr = err
            try:
                time.sleep(0.8)
            finally:
                sys.stderr = real
        said = err.getvalue()
        check("a step that hangs prints every thread's stack",
              "still opening the case database" in said and "Thread" in said, said[:120])
        err.truncate(0)
        step("Reading back similarity groups")
        step(None)
        time.sleep(0.5)
        with media_gui.OPENING_LOCK:
            shown = dict(media_gui.OPENING["stuck348"])
        check("a finished restore clears the detail", shown.get("detail") == "", shown)
        check("and a finished step prints nothing more", "similarity" not in err.getvalue())
    finally:
        media_gui.STUCK_SECONDS = saved
        with media_gui.OPENING_LOCK:
            media_gui.OPENING.pop("stuck348", None)
    print("\nALL OK" if ok else "\nSOMETHING WRONG")
    return 0 if ok else 1


def test_open_stuck():
    assert main() == 0


if __name__ == "__main__":
    sys.exit(main())
