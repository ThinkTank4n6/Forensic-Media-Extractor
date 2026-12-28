# Security checks

What is checked, by what, how often, and what was set aside and why.
This is the same set of checks EaveLuxOS runs, pointed at this program
(v2026.12.351), plus what a forensic tool has to ask of itself that no
scanner knows to.

A clean scan is not proof that a program is secure. Each of these looks
from one side; none of them is a penetration test, and none has been run
by anyone independent of the author.

## What runs on GitHub

The **Security scans** workflow (`.github/workflows/security.yml`) runs on
every push to `main`, every Monday, and on demand. It publishes and
changes nothing, and a failure does not stop a release: it shows red on
the Actions page.

| job | tool | what it looks at | where the result is |
| --- | --- | --- | --- |
| `packages` | pip-audit | every Python package `requirements.txt` installs, against published advisories | the job's log; red when an advisory applies |
| `codeql` | GitHub CodeQL | the Python and JavaScript source, for injection, path handling, unsafe deserialization and the like | the repository's **Security** tab, under Code scanning |
| `zap` | OWASP ZAP full scan | a throwaway copy of the interface started on the runner, with no case in it; attacked over HTTP | a report attached to the run (**Artifacts** → `zap-report`) |

The ZAP job is slow, so it does not run on a push. It sends the header
this program's own page sends (`X-FME-Request`), so that it reaches the
routes behind the request guard instead of only testing the refusal.

The vendored readers (`fme/vendor/`) are left out of CodeQL: they are
other people's code, kept byte for byte as `vendored.json` records, and a
finding in one goes to its author.

`requirements.txt` gives floors, not pins, so `packages` audits the
versions pip chooses on the day. The Windows release is built the same
way, from the same file.

## What the tests check on every push

- `tests/test_security_headers.py` -- every reply from the interface and
  from the hash server carries the headers below, and nothing made from a
  case may be kept by a browser.
- `tests/test_access_key.py` -- an interface other machines can reach
  answers nothing without its access key, and the key does not stay in
  the address.
- `tests/test_request_guard*.py`, `tests/test_hashserver_forms.py` -- only
  this program's own page may send a request that changes anything; a
  rebound host name is refused; the hash server's admin forms are refused
  from another site.
- `tests/test_sqlite_uri.py`, `tests/test_vendor.py`,
  `tests/test_licenses.py` -- paths into SQLite are escaped; the vendored
  code is what was recorded; what is bundled is licensed and listed.

## Headers on every reply

Set in one place, `fme/http_headers.py`, for the interface and the hash
server.

| header | value | why |
| --- | --- | --- |
| `X-Content-Type-Options` | `nosniff` | a reply is only what its type says; a recovered file is never guessed to be a page |
| `X-Frame-Options` | `DENY` | no other page can show this one inside itself |
| `Referrer-Policy` | `no-referrer` | an address here (it can hold a case folder) is never sent to another site |
| `Cross-Origin-Resource-Policy` | `same-origin` | another site cannot load a picture from here into its own page |
| `Cross-Origin-Opener-Policy` | `same-origin` | another site cannot keep a handle on this window |
| `Permissions-Policy` | camera, microphone, place and the rest off | the page asks for none of them |
| `Cache-Control` | `no-store` | see below |
| `Server` | `Forensic Media Extractor` | which server and which Python is not said |

The page itself also carries a Content-Security-Policy that runs only its
own script (`request_guard.page_policy`), and replies that hand back
evidence carry a sandbox policy.

**Nothing made from a case is written to the browser's cache.** Until
v2026.12.351 thumbnails, video frames and posters were sent with a
one-day cache lifetime. A browser keeps such a reply in its disk cache --
a folder in the examiner's own Windows account -- until it needs the
room, which is long after the day is up and long after the case is
closed or archived. The case folder already holds every rendering
(`_previews/`), so nothing is lost but a local file read. Measured in
Chromium on a 300-picture case: grading and scrolling make the same
number of requests as before. The base map's tiles, which are the same
for every case, keep their caching.

What an earlier release already left in a browser's cache stays there
until it is cleared: in Chrome or Edge, Clear browsing data → Cached
images and files. The app window keeps its browser data in a folder
pywebview chooses; where that is on Windows has not been checked here,
and clearing it is not something this release does.

## What was looked at by hand (v2026.12.351)

A search of the program's own code (not the vendored readers) for what a
static scanner flags found none of: a shell command built from text,
`eval`/`exec`, `pickle` or `yaml.load` of a file, `extractall` on an
archive, a temporary file by a guessable name, certificate checking
turned off, Flask's debug mode, or a secret made with `random`. MD5 and
SHA-1 are computed because forensic formats carry them, never to protect
anything.

## Set aside, with reasons

`.github/zap-rules.tsv` lists the ZAP alerts that are not acted on:

| rule | what | why |
| --- | --- | --- |
| 10027 | Suspicious comments | words in license and code comments; the source is public |
| 10035 | Strict-Transport-Security not set | the interface is plain HTTP on this machine; on the hash server it would apply to the host on every port |
| 10055 | CSP allows inline styles | the page sets `style=""` attributes throughout, which a nonce cannot cover; a style cannot run script |

pip-audit advisories set aside:

| advisory | what | why |
| --- | --- | --- |
| CVE-2026-137940 (GHSA-rr9w-vmjp-9cg9) | Pillow 13.0.0: an ImageMath divide or modulo on a crafted TIFF crashes the process | no fixed Pillow is on PyPI yet; this program never calls ImageMath (a search of `fme/` and `tools/`, the vendored readers included, finds none). Remove when a fixed Pillow is out. |

CodeQL alerts dismissed as "won't fix", first scan (December 28, 2026):

| rule | count | why |
| --- | --- | --- |
| Uncontrolled data used in path expression | 58 | The paths are the examiner's own: the evidence to open, the set to import, the folder to write to. Opening a path its user names is what the program is for. What stands between those routes and anyone else is the request guard (this machine only, the page's own header, a host check, an access key when other machines can reach it), which is tested. One of the 58 is the hash server's import of a set by its path on the server, which only an administrator can ask for. |
| Clear-text storage of sensitive information (private) | 3 | CodeQL's "private" data is a place, a name, an address. The three lines write the report and the map file, and a file's GPS position and its owner's names are what a forensic report is asked to say. The report is written into the case folder, which is evidence storage and is protected as that. No password or key is in it: the key that opened a volume is never kept in the case. |
| Information exposure through an exception | 13 | The rule is about stack traces. These lines send the error's one-line message, never a traceback: it is how the examiner is told why an image would not open or a set would not import. In the interface the reader is the examiner at their own machine. On the hash server every one is behind a token, and the import and remove routes and the pages are an administrator's; a message there can name a path on the server, to someone already trusted with the store. |
| Construction of a cookie using user-supplied input | 1 | The hash server's sign-in. The token from the form becomes the cookie only after it has matched a stored token's hash, so the value is one the server issued. |
| Overly permissive regular expression range | 1 | `docx_parts._NOT_XML` lists the characters XML 1.0 cannot carry; the ranges are the ones the XML standard gives. |

## What EaveLuxOS has that this program does not

- **Signed releases.** EaveLuxOS updates itself, so its releases are
  signed and the app checks the signature. This program does not update
  itself; a release is checked by its SHA-256 (`certutil`), which shows
  the download is whole, not who made it. Signing is on the list for
  after the stable release.
- **Sign-in alerts, re-asking a password, allowed hours.** Those belong
  to accounts. The interface has none: it answers this machine only, or
  with a per-run access key. The hash server has people and tokens, logs
  every use by person and address, and slows repeated unrecognized
  tokens.

## Not done

- No independent penetration test.
- The ZAP job's report had not been read when this was written. CodeQL's
  and pip-audit's first results are in the tables above.
- The interface run from source without waitress falls back to Flask's
  own server, which is for this machine only.
