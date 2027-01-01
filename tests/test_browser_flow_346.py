"""The usability review of v2026.11.345, in a real browser (v2026.11.346).

An extraction is started the way an examiner starts one -- New extraction,
an image, Start -- and the case is reviewed at 1440 x 900 and 1280 x 720.

  * a hint goes once its step is done, and no message covers the file's
    details;
  * a video tile shows a placeholder, never a broken image, until its
    poster is made;
  * Start is on screen as soon as an image is in use;
  * a tile is labeled with the file's own name and how it was found;
  * the first two rows of tiles are on screen at 1280 x 720;
  * no white field on the dark theme, and nothing case-only lit with no case.
"""
import _sandbox  # noqa: F401 -- program state goes to a temp folder
import contextlib
import io
import json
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

with contextlib.redirect_stdout(io.StringIO()):
    import make_media_test_image as fixtures  # noqa: E402

ROOT = os.path.join(tempfile.gettempdir(), "fme_flow346-") + str(os.getpid())
PORT = 8846
ok = True


def check(label, good, detail=""):
    global ok
    ok &= bool(good)
    print(f"  {label}{(': ' + str(detail)) if detail != '' else ''} -- {'ok' if good else 'WRONG'}")


with socket.socket() as probe:
    if probe.connect_ex(("127.0.0.1", PORT)) == 0:
        print(f"port {PORT} is in use; skipping")
        sys.exit(0)

shutil.rmtree(ROOT, ignore_errors=True)
os.makedirs(ROOT)
# A path as long as an examiner's: it once took the line above the tiles to
# two, and only Windows' longer temporary folder showed it.
image = os.path.join(ROOT, "Evidence received 2026-12-28", "Item 14 - SanDisk Ultra", "card.img")
os.makedirs(os.path.dirname(image))
with contextlib.redirect_stdout(io.StringIO()):
    fixtures.main(image)
server = subprocess.Popen(
    [sys.executable, "-m", "fme", "gui", "--port", str(PORT), "--no-browser"],
    cwd=PROJECT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    env=dict(os.environ, FME_LIVE_REFRESH="0.5"))


def api(path):
    with urllib.request.urlopen(f"http://127.0.0.1:{PORT}{path}", timeout=60) as r:
        return json.loads(r.read())


def overlap(a, b):
    return bool(a and b and a["x"] < b["x"] + b["width"] and b["x"] < a["x"] + a["width"]
                and a["y"] < b["y"] + b["height"] and b["y"] < a["y"] + a["height"])


try:
    for _ in range(150):
        try:
            api("/api/capabilities")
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
        thrown, broken = [], []
        page.on("pageerror", lambda e: thrown.append(str(e)))
        page.on("dialog", lambda d: d.accept())
        page.goto(f"http://127.0.0.1:{PORT}/", wait_until="networkidle")

        print("Before any case")
        check("'Back to the case' is not lit with no case",
              page.locator('.ribbon-item.on:has-text("Back to the case")').count() == 0)
        white = page.evaluate("""() => ['search', 'unlock-password'].map(id => {
            const el = document.getElementById(id);
            return el ? [id, getComputedStyle(el).backgroundColor] : [id, 'missing']; })
            .filter(([, bg]) => bg === 'rgb(255, 255, 255)')""")
        check("no white field on the dark theme", not white, white)
        said = page.locator("#containers").text_content() or ""
        caps = api("/api/capabilities")
        check("no 'install pytsk3' where the vendored reader reads those volumes",
              not ((caps.get("vendor_fs") or {}).get("available") and "pytsk3" in said), said)
        check("and .E01 is listed when either reader opens it",
              ".E01" in said or not any(".E01" in c for c in caps.get("containers", [])), said)

        # ---- START ---------------------------------------------------------
        print("Starting an extraction")
        page.get_by_text("New extraction").first.click()
        page.wait_for_timeout(500)
        check("and not after New extraction either, with no case yet",
              page.locator('.ribbon-item.on:has-text("Back to the case")').count() == 0)
        check("New extraction says what to do", page.locator("#toast").is_visible()
              and "Load / Inspect" in (page.locator("#toast-text").text_content() or ""))
        page.locator("#path").fill(image)
        page.locator("#btn-load").click()
        page.wait_for_selector("#btn-use:visible, #btn-change:visible", timeout=60000)
        if page.locator("#btn-use").is_visible():
            page.locator("#btn-use").click()
        page.wait_for_selector("#btn-change:visible", timeout=60000)
        page.wait_for_timeout(300)
        check("and once the image is in use, the hint is gone",
              not page.locator("#toast").is_visible()
              or "Load / Inspect" not in (page.locator("#toast-text").text_content() or ""))
        page.set_viewport_size({"width": 1280, "height": 720})
        page.wait_for_timeout(300)
        start_box = page.locator("#btn-start").bounding_box()
        col = page.evaluate("""() => { const c = document.getElementById('controls-col');
            const r = c.getBoundingClientRect(); const cs = getComputedStyle(c);
            const bar = getComputedStyle(document.getElementById('start-bar'));
            return [Math.round(r.top), Math.round(r.bottom), c.scrollHeight, c.clientHeight,
                    cs.position, cs.overflowY, cs.maxHeight, bar.position, window.scrollY,
                    document.documentElement.scrollHeight]; }""")
        check("Start is on screen at 1280 x 720 once the image is in use, without scrolling",
              start_box and start_box["y"] + start_box["height"] <= 720
              and page.locator("#btn-start").is_enabled(), (start_box, col))
        page.locator("#controls-col").evaluate("el => el.scrollTop = el.scrollHeight / 2")
        page.wait_for_timeout(200)
        mid = page.locator("#btn-start").bounding_box()
        check("and stays there while the settings scroll",
              mid and mid["y"] + mid["height"] <= 720, mid)
        page.set_viewport_size({"width": 1440, "height": 900})
        # (START-VISIBLE)
        page.locator("#btn-start").click()
        for _ in range(240):
            status = page.locator("#status").text_content() or ""
            if status.startswith(("done", "stopped", "canceled")):
                break
            page.wait_for_timeout(500)
        shown_broken = page.evaluate("""() => [...document.querySelectorAll('#gallery img.poster')]
            .filter(i => !(i.complete && i.naturalWidth > 0)
                    && getComputedStyle(i).visibility !== 'hidden').length""")
        videos = page.locator("#gallery img.poster").count()
        check("a video tile whose poster is not made yet shows no broken image",
              videos and shown_broken == 0, f"{shown_broken} of {videos}")
        page.wait_for_timeout(1500)
        if page.locator("#wellbeing-card").is_visible():
            page.locator("#wellbeing-ok").click()
            page.wait_for_timeout(300)

        # ---- REVIEW --------------------------------------------------------
        print("Reviewing")
        page.locator("#gallery .card a.thumb").first.click()
        page.wait_for_timeout(600)
        page.evaluate("toast('A message, as an export or a store check gives one.')")
        page.wait_for_timeout(200)
        check("a message does not cover the file's details",
              not overlap(page.locator("#toast").bounding_box(),
                          page.locator("#details-col").bounding_box()),
              (page.locator("#toast").bounding_box(), page.locator("#details-col").bounding_box()))
        page.set_viewport_size({"width": 1280, "height": 720})
        page.wait_for_timeout(400)
        box = page.locator("#toast").bounding_box()
        check("nor at 1280 x 720, and it stays on screen",
              not overlap(box, page.locator("#details-col").bounding_box())
              and box and box["x"] >= 0, box)
        page.set_viewport_size({"width": 1440, "height": 900})
        page.wait_for_timeout(4000)
        tiles = page.evaluate("""() => [...document.querySelectorAll('#gallery img.poster')].map(i => ({
            loaded: i.dataset.loaded === '1', hidden: getComputedStyle(i).visibility === 'hidden',
            placeholder: !!i.parentElement.querySelector('.vidph'),
            asked: /[&]try=\\d+/.test(i.getAttribute('src'))}))""")
        check("each video tile shows its poster, or the placeholder while the page asks again",
              tiles and all(t["loaded"] and not t["hidden"]
                            or (t["hidden"] and t["placeholder"] and t["asked"]) for t in tiles),
              tiles)
        for _ in range(60):
            settled = page.evaluate("""() => [...document.querySelectorAll('#gallery img.poster')]
                .every(i => i.dataset.loaded === '1')""")
            if settled:
                break
            page.wait_for_timeout(500)
        asked = page.evaluate("""async () => {
            const i = document.querySelector('#gallery img.poster');
            const r = await fetch(i.getAttribute('src'));
            return [r.status, r.headers.get('content-type')]; }""")
        check("a clip no decoder can read settles on 'no preview' and is not asked for again",
              settled and asked[0] == 200 and "svg" in (asked[1] or ""), asked)
        names = page.evaluate("""() => [...document.querySelectorAll('#gallery .card')].map(c => [
            c.querySelector('.nm').textContent, c.querySelector('.nm').title,
            c.querySelector('.sub').textContent.replace(/\\s+/g, ' ').trim()])""")
        own = [n for n in names if n[0] in ("IMG_0001.JPG", "IMG_0002.PNG", "ANIM.GIF")]
        check("a tile shows the file's own name, the stored one in its tooltip",
              len(own) == 3 and all("\nStored as file_" in n[1] for n in own), names[:4])
        carved = [n for n in names if "Stored as carved_" in n[1]]
        check("a carved file keeps its stored name, badged carved",
              carved and all(n[0].startswith("carved_") and "carved" in n[2] for n in carved),
              carved[:2])
        deleted = [n for n in names if "Stored as deleted_" in n[1]]
        check("a deleted file is badged deleted", deleted and all("deleted" in n[2] for n in deleted),
              deleted[:2])
        card = page.locator("#gallery .card").nth(2)
        acts = card.locator(".acts")
        card.hover()
        page.wait_for_timeout(250)
        hidden_opacity = acts.evaluate("e => getComputedStyle(e).opacity")
        card.locator("a.thumb").click()
        page.wait_for_timeout(300)
        check("a click on a picture picks it, and the picked tile shows its actions -- "
              "not every tile, and not under the cursor",
              hidden_opacity == "0" and acts.evaluate("e => getComputedStyle(e).opacity") == "1"
              and "picked" in (card.get_attribute("class") or ""), hidden_opacity)
        page.evaluate("applyTileSize(100)")
        page.wait_for_timeout(200)
        small = page.locator("#gallery .card").nth(1)
        small.locator("a.thumb").click()
        page.wait_for_timeout(300)
        check("on small tiles the click still picks, and the buttons are left to the details pane",
              "picked" in (small.get_attribute("class") or "")
              and small.locator(".acts").evaluate("e => getComputedStyle(e).display") == "none")
        page.evaluate("applyTileSize(170)")
        page.wait_for_timeout(200)
        check("and lie over the picture, not in a row of their own",
              acts.evaluate("e => getComputedStyle(e).position") == "absolute")
        card.locator("a.thumb").click()
        page.wait_for_timeout(300)
        card.locator("button[data-reveal]").click()
        page.wait_for_timeout(300)
        shown = page.evaluate("""async () => {
            const poster = document.querySelector('#gallery img.poster');
            const picture = document.querySelector('#gallery img:not(.poster)');
            if (!poster || !picture) return null;
            showPoster(poster.dataset.poster, picture.getAttribute('src'));
            await new Promise(r => setTimeout(r, 1500));
            return [poster.dataset.loaded === '1', getComputedStyle(poster).visibility]; }""")
        check("and a poster that arrives is shown", shown == [True, "visible"], shown)
        page.set_viewport_size({"width": 1280, "height": 720})
        page.evaluate("window.scrollTo(0, 0)")
        page.wait_for_timeout(500)
        rows = page.evaluate("""() => {
            const cards = [...document.querySelectorAll('#gallery .card')];
            const tops = [...new Set(cards.map(c => Math.round(c.getBoundingClientRect().top)))].sort((a, b) => a - b);
            const bar = document.getElementById('cat-bar').getBoundingClientRect();
            return {tops, barHeight: Math.round(bar.height),
                    second: cards.find(c => Math.round(c.getBoundingClientRect().top) === tops[1])
                                 ?.getBoundingClientRect().bottom}; }""")
        wrapped = page.evaluate("""() => [...document.querySelectorAll('#gallery .card .nm')]
            .filter(n => n.getBoundingClientRect().height > 20).map(n => n.textContent)""")
        check("a tile's name is one line, so every row is the same height", not wrapped, wrapped)
        strip = page.evaluate("""() => {
            const s = document.getElementById('review-source');
            return [document.getElementById('review-strip').offsetHeight, s.title]; }""")
        check("the case's source is one line however long its path, whole in its tooltip",
              strip[0] < 40 and strip[1].endswith("card.img"), strip)
        check("the categories are one row", rows["barHeight"] < 40, rows["barHeight"])
        check("and two rows of tiles are on screen at 1280 x 720, page at the top",
              len(rows["tops"]) >= 2 and rows["second"] and rows["second"] <= 712, rows)
        tall = page.evaluate("""() => [...document.querySelectorAll('#gallery .card .acts .tiny')]
            .some(b => b.getBoundingClientRect().height > 26)""")
        check("a tile's buttons are one line each", not tall)
        page.set_viewport_size({"width": 1440, "height": 900})
        # (REVIEW-MORE)

        check("no script errors", not thrown, thrown[:3])
        browser.close()
finally:
    server.terminate()
    shutil.rmtree(ROOT, ignore_errors=True)
print("\nALL CHECKS PASS" if ok else "\nFAILURES ABOVE")
sys.exit(0 if ok else 1)
