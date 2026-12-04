"""FME opens in a window of its own, with the console kept (v2026.12.348).

pywebview is stood in for: the window cannot be opened on a test machine,
and what matters is the program's side of it.

  * the window is the default when pywebview is there; --browser and --app
    ask for a browser, --no-browser for nothing, --window for the window;
  * the window is made with the program's title and address, downloads
    allowed and outside links sent to the browser;
  * closing with nothing running closes;
  * closing with a run going asks; "no" keeps the window open and the run
    going; "yes" stops the run cleanly -- its cancel flag is set and the
    window waits for it -- before closing;
  * a window that will not open (no WebView2) falls back to the browser
    and the server keeps running.
"""
import _sandbox  # noqa: F401 -- program state goes to a temp folder
import os
import sys
import threading
import time
import types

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


class Event(list):
    def __iadd__(self, handler):
        self.append(handler)
        return self


class FakeWindow:
    def __init__(self, title, url, **kw):
        self.title, self.url, self.kw = title, url, kw
        self.events = types.SimpleNamespace(closing=Event())
        self.destroyed = threading.Event()

    def destroy(self):
        # As pywebview does: closing asks the guard again.
        if self.events.closing[0]():
            self.destroyed.set()


def fake_webview(fail=False):
    made = []

    def create_window(title, url, **kw):
        win = FakeWindow(title, url, **kw)
        made.append(win)
        return win

    def start(**kw):
        if fail:
            raise RuntimeError("WebView2 runtime is not installed")

    return types.SimpleNamespace(create_window=create_window, start=start,
                                 settings={}, made=made)


def main():
    print("Which way it opens:")
    A = lambda **kw: types.SimpleNamespace(**{"no_browser": False, "app_window": False,  # noqa: E731
                                              "browser": False, "window": False, **kw})
    check("a window by default when pywebview is there", media_gui.launch_mode(A(), True) == "window")
    check("a browser when it is not", media_gui.launch_mode(A(), False) == "browser")
    check("--browser asks for a browser", media_gui.launch_mode(A(browser=True), True) == "browser")
    check("--app asks for the app browser", media_gui.launch_mode(A(app_window=True), True) == "app")
    check("--no-browser opens nothing", media_gui.launch_mode(A(no_browser=True, window=True), True) == "none")
    check("--window asks for the window", media_gui.launch_mode(A(window=True), False) == "window")

    real_serve, real_ask, real_open = media_gui.serve, media_gui._ask_yes_no, media_gui.webbrowser.open
    served = threading.Event()

    release = threading.Event()
    import http.server
    import socket

    def free_port():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]

    class Health(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *args):
            pass

    def quick_serve(_app, host, port, quiet=False):
        # A server that answers and stays up until told, as a real one does.
        served.set()
        httpd = http.server.HTTPServer((host, port), Health)
        httpd.timeout = 0.1
        while not release.is_set():
            httpd.handle_request()
        httpd.server_close()

    media_gui.serve = quick_serve
    opened = []
    media_gui.webbrowser.open = lambda url: opened.append(url)
    try:
        print("The window:")
        wv = fake_webview()
        port = free_port()
        result = media_gui.serve_in_window(media_gui.app, "127.0.0.1", port, "FME test",
                                           webview_module=wv, url="http://127.0.0.1:1/")
        win = wv.made[0] if wv.made else None
        check("made with the title and address", result and win and win.title == "FME test"
              and win.url == "http://127.0.0.1:1/")
        check("downloads allowed, outside links to the browser",
              wv.settings.get("ALLOW_DOWNLOADS") and wv.settings.get("OPEN_EXTERNAL_LINKS_IN_BROWSER"))
        check("the server was started", served.is_set())
        check("a closing guard is set", win and len(win.events.closing) == 1)
        guard = win.events.closing[0]
        check("nothing running: it closes", guard() is True)

        cancel = threading.Event()
        with media_gui.JOBS_LOCK:
            media_gui.JOBS["w348"] = {"status": "running", "path": "/cases/big.E01",
                                      "_cancel": cancel}
        asked = []
        media_gui._ask_yes_no = lambda title, q, window=None: asked.append(q) or False
        check("a run going: the close is held, not answered on the window's thread",
              guard() is False)
        for _ in range(40):
            if asked:
                break
            time.sleep(0.05)
        time.sleep(0.1)
        check("'no': the window stays and the run goes on",
              not win.destroyed.is_set() and not cancel.is_set())
        check("the question names the run", asked and "big.E01" in asked[0], asked[:1])

        def run_stops():
            cancel.wait(5)
            time.sleep(0.3)
            with media_gui.JOBS_LOCK:
                media_gui.JOBS["w348"]["status"] = "canceled"
        threading.Thread(target=run_stops, daemon=True).start()
        gate = threading.Event()

        def slow_yes(title, q, window=None):
            gate.wait(5)
            return True
        media_gui._ask_yes_no = slow_yes
        began = time.time()
        first = guard()
        second = guard()           # a second click while the first is asking
        gate.set()
        win.destroyed.wait(10)
        check("'yes': the run is asked to stop, then the window closes",
              first is False and win.destroyed.is_set() and cancel.is_set()
              and media_gui.JOBS["w348"]["status"] == "canceled", round(time.time() - began, 2))
        check("a second click while asking does not ask again", second is False)
        with media_gui.JOBS_LOCK:
            media_gui.JOBS.pop("w348", None)

        print("The title bar:")
        titled = []
        fake = types.SimpleNamespace(set_title=titled.append)
        media_gui.WINDOW_STATE["closed"] = False
        with media_gui.JOBS_LOCK:
            media_gui.JOBS["title349"] = {"status": "running", "phase": "filesystem",
                                          "done": 40, "total": 100, "path": "/x.E01"}
        keeper = threading.Thread(target=media_gui._keep_title, args=(fake, 0.1), daemon=True)
        keeper.start()
        time.sleep(0.35)
        with media_gui.JOBS_LOCK:
            media_gui.JOBS.pop("title349", None)
        time.sleep(0.35)
        media_gui.WINDOW_STATE["closed"] = True
        keeper.join(2)
        check("the window's title follows the run",
              any("walk 40%" in t for t in titled), titled[:2])
        check("and goes back to the program's name", titled
              and titled[-1].startswith("Forensic Media Extractor"), titled[-1:])
        check("set only when it changes", len(titled) == 2, len(titled))
        check("and the keeper stops with the window", not keeper.is_alive())

        print("Screening in a request:")
        stop = threading.Event()
        with media_gui.LONG_REQUESTS_LOCK:
            media_gui.LONG_REQUESTS["scan"] = (stop, "screening")
        check("a screening scan counts as running", any(
            n == "screening" for _j, n in media_gui.running_jobs()))

        def scan_ends():
            stop.wait(5)
            with media_gui.LONG_REQUESTS_LOCK:
                media_gui.LONG_REQUESTS.pop("scan", None)
        threading.Thread(target=scan_ends, daemon=True).start()
        left = media_gui.stop_running_jobs(wait=5)
        check("and is stopped when the window closes", stop.is_set() and not left, left)

        print("No WebView2:")
        served.clear()
        release.set()           # this time the fallback waits on the server
        time.sleep(0.3)
        release = threading.Event()
        threading.Timer(1.5, lambda: release.set()).start()
        wv = fake_webview(fail=True)
        result = media_gui.serve_in_window(media_gui.app, "127.0.0.1", free_port(), "FME test",
                                           webview_module=wv, url="http://127.0.0.1:1/")
        check("falls back to the browser", result and opened == ["http://127.0.0.1:1/"], opened)

        print("Port taken:")
        media_gui.serve = lambda *_a, **_k: None     # the server dies at once
        wv = fake_webview()
        result = media_gui.serve_in_window(media_gui.app, "127.0.0.1", 1, "FME test",
                                           webview_module=wv)
        check("no window over another copy's page", result and not wv.made)
    finally:
        release.set()
        media_gui.serve, media_gui._ask_yes_no = real_serve, real_ask
        media_gui.webbrowser.open = real_open
    print("\nALL OK" if ok else "\nSOMETHING WRONG")
    return 0 if ok else 1


def test_app_window():
    assert main() == 0


if __name__ == "__main__":
    sys.exit(main())
