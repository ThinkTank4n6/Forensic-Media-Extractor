"""The headers every reply carries, and what a browser may keep (v2026.12.351).

The checks EaveLuxOS gets from OWASP ZAP, pip-audit and CodeQL were pointed
at this program. What a scan of the interface reports first is what a reply
does not say: that it must not be guessed at, framed, loaded into another
site's page, or kept. And one thing no scanner knows to ask of a forensic
tool: a picture from a case was being written to the browser's own cache,
a folder in the examiner's Windows account that outlives the case.
"""
import _sandbox  # noqa: F401 -- program state goes to a temp folder, not the tree
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
sys.path.insert(0, PROJECT)

from fme import http_headers
from fme.web import media_gui, request_guard

ok = True
# Two stand-in routes, added before the first request: one for a route that
# asks for its reply to be cached (as /api/thumb and /api/frame do), one
# under the base map.
from flask import Response


@media_gui.app.route("/api/_test_cached")
def _test_cached():                                # stands for /api/thumb, /api/frame ...
    response = Response(b"x", mimetype="image/jpeg")
    response.headers["Cache-Control"] = "public, max-age=86400"
    response.headers["Expires"] = "Thu, 01 Jan 2099 00:00:00 GMT"
    return response


@media_gui.app.route("/api/basemap/_test_cached")
def _test_map_cached():
    response = Response(b"x", mimetype="image/png")
    response.headers["Cache-Control"] = "private, max-age=3600"
    return response


client = media_gui.app.test_client()


def check(label, passed, detail=""):
    global ok
    ok &= bool(passed)
    print(f"   {label}: {bool(passed)}" + (f"  ({detail})" if detail and not passed else ""))


def carries_all(response):
    return [name for name, value in http_headers.HEADERS.items()
            if response.headers.get(name) != value]


print("the interface")
for path, what in (("/", "the page"), ("/api/cases", "an API answer"),
                   ("/nowhere", "a page that does not exist"),
                   ("/api/file?job=none&file=x", "a refused request for evidence"),
                   ("/manual", "the manual")):
    reply = client.get(path)
    missing = carries_all(reply)
    check(f"{what} carries every header", not missing, f"{path}: {missing}")
    check("  and may not be kept by the browser",
          reply.headers.get("Cache-Control") == "no-store", reply.headers.get("Cache-Control"))
reply = client.post("/api/dbwatch/reset")
check("a refusal carries them too", reply.status_code == 403 and not carries_all(reply))
page = client.get("/")
check("the page keeps its own content policy",
      "script-src 'nonce-" in page.headers.get("Content-Security-Policy", ""))

print("\nwhat a route asked to be cached")
reply = client.get("/api/_test_cached")
check("a reply made from a case is not kept, whatever the route set",
      reply.headers.get("Cache-Control") == "no-store" and "Expires" not in reply.headers,
      dict(reply.headers))
reply = client.get("/api/basemap/_test_cached")
check("a base map tile, the same for every case, keeps its caching",
      reply.headers.get("Cache-Control") == "private, max-age=3600")
check("every route that hands back evidence counts as from a case",
      all(request_guard.from_a_case(path) for path in request_guard.EVIDENCE_PATHS))
import re
source = ""
for name in os.listdir(os.path.join(PROJECT, "fme", "web")):
    if name.endswith(".py"):
        source += open(os.path.join(PROJECT, "fme", "web", name), encoding="utf-8").read()
outside = sorted({route for route in re.findall(r'@app\.route\("([^"<]+)', source)
                  if not route.startswith(("/api/", "/maps/"))
                  and route not in ("/", "/favicon.ico", "/manual", "/server-setup", "/doc/")})
check("and no route outside /api/ serves anything but the page, its documents and the map's own files",
      not outside, outside)

print("\nthe hash server")
from fme.review import hashserver
root = tempfile.mkdtemp(prefix="fme_headers_")
server = hashserver.build_app(os.path.join(root, "store.db"), os.path.join(root, "users.db"))
hs = server.test_client()
for path, what in (("/", "its front page"), ("/admin", "the sign-in page"),
                   ("/api/status", "an API refusal")):
    reply = hs.get(path)
    missing = carries_all(reply)
    check(f"{what} carries every header", not missing, f"{path} {reply.status_code}: {missing}")
    check("  and is kept by no browser or proxy",
          reply.headers.get("Cache-Control") == "no-store")
check("the admin pages keep their content policy",
      "script-src 'self'" in hs.get("/admin").headers.get("Content-Security-Policy", ""))

print("\nthe scans")
workflow = open(os.path.join(PROJECT, ".github", "workflows", "security.yml"),
                encoding="utf-8").read()
for job, tool in (("packages", "pip_audit"), ("codeql", "codeql-action/analyze"),
                  ("zap", "zap-full-scan.py")):
    check(f"the Security scans workflow runs {tool}",
          re.search(rf"^  {job}:", workflow, re.M) and tool in workflow)
check("ZAP sends the page's own header, so it reaches the routes behind the guard",
      f"matchstr={request_guard.HEADER}" in workflow)
check("and its set-aside alerts are listed with reasons",
      os.path.exists(os.path.join(PROJECT, ".github", "zap-rules.tsv")))
check("the scans are described for whoever reads the results",
      os.path.exists(os.path.join(PROJECT, "docs", "SECURITY.md")))

print("\nALL CHECKS PASS" if ok else "\nFAILURES ABOVE")
sys.exit(0 if ok else 1)
