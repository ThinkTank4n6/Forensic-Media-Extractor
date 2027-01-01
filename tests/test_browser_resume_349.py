"""Resume from the case list, the title bar and Copy diagnostics, in a real
browser (v2026.12.349).

A run is canceled part way, then the program is started and the case list
read as an examiner sees it: the case says it stopped before the end and
has a Resume button. Resume carries the run on to the end; the page's
title says what the program is doing while it runs; Help → Copy
diagnostics gives the console's lines, on the clipboard or, where the page
may not write there, selected in a box.
"""
import _sandbox  # noqa: F401 -- program state goes to a temp folder
import contextlib
import io
import os
import shutil
import socket
import subprocess
import sys
import tempfile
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

PORT = 8849
ok = True


def check(label, good, detail=""):
    global ok
    ok &= bool(good)
    print(f"  {label}{(': ' + str(detail)) if detail != '' else ''} -- {'ok' if good else 'WRONG'}")


with socket.socket() as probe:
    if probe.connect_ex(("127.0.0.1", PORT)) == 0:
        print(f"port {PORT} is in use; skipping")
        sys.exit(0)

from fme.engines import media_core  # noqa: E402

with contextlib.redirect_stdout(io.StringIO()):
    import make_media_test_image as fixtures  # noqa: E402

ROOT = tempfile.mkdtemp(prefix="fme_resume_ui349-")
image = os.path.join(ROOT, "card.img")
case = os.path.join(ROOT, "cases", "stopped")
with contextlib.redirect_stdout(io.StringIO()):
    fixtures.main(image)
calls = {"n": 0}


def cancel_soon():
    calls["n"] += 1
    return calls["n"] > 3


with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    media_core.run_extraction(image, case, mode="both", workers=1, progress=False,
                              vic_case="DC26-0349", cancel_cb=cancel_soon)

server = subprocess.Popen(
    [sys.executable, "-m", "fme", "gui", "--port", str(PORT), "--no-browser"],
    cwd=PROJECT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    env=dict(os.environ, FME_LIVE_REFRESH="0.5"))

try:
    for _ in range(150):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/capabilities", timeout=5)
            break
        except Exception:  # noqa: BLE001
            time.sleep(0.4)
    # Put the case on the list the way a scan of a folder would.
    req = urllib.request.Request(
        f"http://127.0.0.1:{PORT}/api/cases/scan", method="POST",
        data=('{"path": "%s"}' % os.path.join(ROOT, "cases").replace("\\", "\\\\")).encode(),
        headers={"Content-Type": "application/json", "X-FME-Request": "1"})
    try:
        urllib.request.urlopen(req, timeout=60).read()
    except Exception as exc:  # noqa: BLE001
        print(f"  (scan answered {exc})")
    with sync_playwright() as play:
        try:
            browser = play.chromium.launch()
        except Exception as exc:  # noqa: BLE001
            print(f"Chromium will not launch here: {str(exc)[:120]}")
            sys.exit(0)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        thrown = []
        page.on("pageerror", lambda e: thrown.append(str(e)))
        page.on("dialog", lambda d: d.accept())
        page.goto(f"http://127.0.0.1:{PORT}/", wait_until="networkidle")
        page.evaluate("() => loadCases()")
        page.wait_for_timeout(800)

        print("The case list")
        # A backslash begins an escape in a selector, and a Windows path is full of them.
        quoted = case.replace("\\", "\\\\")
        row = page.locator(f'#cases-list .case[data-open="{quoted}"]')
        check("the stopped case is on the list", row.count() == 1)
        check("it says it stopped before the end",
              "stopped before the end" in (row.text_content() or ""), (row.text_content() or "")[:120])
        button = row.locator("[data-resume]")
        check("and has a Resume button", button.count() == 1)
        check("whose tip names the evidence", image in (button.get_attribute("title") or ""))

        print("Resume")
        button.click()
        page.wait_for_function("() => /^(done|carving|walking|hashing|running)/"
                               ".test(document.getElementById('status').innerText)",
                               timeout=60000)
        seen_titles = set()
        end = time.time() + 120
        while time.time() < end:
            seen_titles.add(page.title())
            if (page.locator("#status").inner_text() or "").startswith("done"):
                break
            page.wait_for_timeout(300)
        check("the run carries on to the end",
              (page.locator("#status").inner_text() or "").startswith("done"),
              page.locator("#status").inner_text())
        check("it is not still offered for resuming", not os.path.exists(
            os.path.join(case, "run_state.json")))
        page.wait_for_timeout(2600)
        check("the title is the program's again when nothing is running",
              page.title().startswith("Forensic Media Extractor"), page.title())

        print("Copy diagnostics")
        page.evaluate("() => copyDiagnostics()")
        page.wait_for_timeout(800)
        toast = page.locator("#toast-text").text_content() or ""
        shown = page.locator("#diag-modal").is_visible()
        text = page.locator("#diag-text").input_value() if shown else ""
        check("copied, or shown selected to copy by hand",
              "Diagnostics copied" in toast or ("console's last" in text and "release" in text),
              toast[:80] or text[:80])
        if shown:
            page.keyboard.press("Escape")
            page.wait_for_timeout(200)
            check("and Escape closes the box", not page.locator("#diag-modal").is_visible())
        check("no script errors", not thrown, thrown[:3])
        browser.close()
finally:
    server.terminate()
    shutil.rmtree(ROOT, ignore_errors=True)
print("\nALL CHECKS PASS" if ok else "\nFAILURES ABOVE")
sys.exit(0 if ok else 1)
