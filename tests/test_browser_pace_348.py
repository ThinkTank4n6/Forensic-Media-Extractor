"""The status line says how fast and how long, and the speed advice shows
(v2026.12.348), in a real browser.

The server's status answers are stood in for, so each state the page must
draw is drawn on demand: the walk's listing, the walk with a total, a
carve with a rate and an estimate, a phase too young for an estimate,
and the advice about a spinning disk -- kept after the run ends, cleared
by the next one. Errors and unreadable files are counted apart.
"""
import _sandbox  # noqa: F401 -- program state goes to a temp folder
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
sys.path.insert(0, PROJECT)
sys.path.insert(0, HERE)

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    print("playwright is not installed; skipping the browser checks.")
    sys.exit(0)

PORT = 8848
ok = True


def check(label, good, detail=""):
    global ok
    ok &= bool(good)
    print(f"  {label}{(': ' + str(detail)) if detail != '' else ''} -- {'ok' if good else 'WRONG'}")


with socket.socket() as probe:
    if probe.connect_ex(("127.0.0.1", PORT)) == 0:
        print(f"port {PORT} is in use; skipping")
        sys.exit(0)

server = subprocess.Popen(
    [sys.executable, "-m", "fme", "gui", "--port", str(PORT), "--no-browser"],
    cwd=PROJECT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

NOTE = ("The evidence is on a spinning hard drive, so the carve uses 4 workers "
        "rather than 16.")
state = {"answer": {}}


def answer(route):
    body = {"ok": True, "status": "running", "files": [], "files_known": 0,
            "recovered": 0, "done": 0, "total": 0, "phase": "starting",
            "counts": {}, **state["answer"]}
    route.fulfill(status=200, content_type="application/json", body=json.dumps(body))


def shows(page, want, timeout=6000):
    """Wait for the status line to say something, and return what it says."""
    end = time.time() + timeout / 1000
    text = ""
    while time.time() < end:
        text = page.locator("#status").text_content() or ""
        if all(w in text for w in want):
            return text
        page.wait_for_timeout(150)
    return text


try:
    for _ in range(150):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/capabilities", timeout=5)
            break
        except Exception:  # noqa: BLE001
            time.sleep(0.4)
    with sync_playwright() as play:
        try:
            browser = play.chromium.launch()
        except Exception as exc:  # noqa: BLE001
            print(f"Chromium will not launch here: {str(exc)[:120]}")
            sys.exit(0)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        thrown = []
        page.on("pageerror", lambda e: thrown.append(str(e)))
        page.goto(f"http://127.0.0.1:{PORT}/", wait_until="networkidle")
        page.route("**/api/status**", answer)
        page.get_by_text("New extraction").first.click()     # where the status line is
        page.wait_for_timeout(400)
        hint = page.locator("#workers-hint").text_content() or ""
        check("the workers hint says what Auto does on a hard drive",
              "spinning" in hint, hint[:90])

        print("Listing, then walking with a total")
        state["answer"] = {"phase": "counting", "done": 12345}
        page.evaluate("() => { jobId = 'fake-348'; poll(); }")
        text = shows(page, ["listing the files", "12,345"])
        check("the listing says how many so far", "12,345" in text, text)

        state["answer"] = {"phase": "filesystem", "done": 40 * 10**9, "total": 100 * 10**9,
                           "recovered": 5000, "rate": 85 * 10**6, "eta": 2 * 3600 + 700,
                           "counts": {"walk_total": 57000, "walk_seen": 23456,
                                      "errors": 762, "unreadable": 12,
                                      "db_errors": 600},
                           "notes": [NOTE]}
        text = shows(page, ["40%", "85 MB/s"])
        check("the walk has a percentage and files of a total",
              "40%" in text and "23,456 of 57,000 files" in text, text)
        check("a read speed and a rounded estimate",
              "85 MB/s" in text and "about 2 h 10 min left" in text, text)
        page.evaluate("() => { const b = document.getElementById('job-badge'); b.style.display = 'inline-block'; }")
        page.wait_for_timeout(900)
        badge = page.locator("#job-badge").text_content() or ""
        check("the badge, on screen in every view, carries the progress",
              "walk 40%" in badge and "about 2 h 10 min left" in badge, badge)
        bar = page.evaluate("() => document.getElementById('bar').style.width")
        check("the bar moves for the walk", bar == "40%", bar)
        counts = page.locator("#status-counts").text_content() or ""
        check("unreadable files and other errors are counted apart",
              "12 unreadable" in counts and "750 other errors (600 in databases)" in counts,
              counts)
        note = page.locator("#speed-notes")
        check("the spinning-disk advice shows", note.is_visible()
              and "spinning" in (note.text_content() or ""))
        sticky = page.evaluate("() => document.getElementById('start-bar').contains(document.getElementById('speed-notes'))")
        check("and is not inside the sticky start bar", not sticky)

        print("Carving, young and settled")
        state["answer"] = {"phase": "carve", "done": 10**9, "total": 500 * 10**9,
                           "recovered": 7, "rate": 4.2 * 10**6, "eta": None,
                           "notes": [NOTE]}
        text = shows(page, ["carving", "4.2 MB/s"])
        check("a young phase shows its rate and no estimate",
              "4.2 MB/s" in text and "left" not in text, text)
        state["answer"]["eta"] = 3 * 86400
        text = shows(page, ["days"])
        check("a long estimate is said in days", "about 3 days left" in text, text)
        state["answer"]["eta"] = 50
        text = shows(page, ["a minute"])
        check("a short one as a minute", "about a minute left" in text, text)

        print("After the run")
        state["answer"] = {"status": "done", "phase": "finished", "notes": [NOTE]}
        page.wait_for_timeout(1500)
        check("the advice stays when the run ends: it says why it was slow",
              note.is_visible())
        badge = page.locator("#job-badge").text_content() or ""
        check("and the badge loses the progress", "%" not in badge and "left" not in badge, badge)
        page.evaluate("() => showSpeedNotes(null)")
        check("and goes when the next run starts", not note.is_visible())
        page.evaluate("() => { jobId = null; }")
        check("no script errors", not thrown, thrown[:3])
        browser.close()
finally:
    server.terminate()
print("\nALL CHECKS PASS" if ok else "\nFAILURES ABOVE")
sys.exit(0 if ok else 1)
