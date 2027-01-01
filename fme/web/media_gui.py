"""
media_gui.py — standalone GUI for media_core.

A self-contained desktop app: run it and a window opens in your browser
pointed at a local server that only this machine can reach. Nothing is
uploaded anywhere; the image is read directly off your disk.

    python3 media_gui.py                    # opens the GUI
    python3 media_gui.py --port 5050        # different port
    python3 media_gui.py --no-browser       # don't auto-open a browser
    python3 media_gui.py -i case.E01        # pre-fill the image path

This is separate from app.py on purpose — app.py is the FAT32 tool with a
Media Extraction tab bolted on, whereas this is just the media extractor,
with a gallery view of what it recovered. Both can run at once on different
ports; they share media_core and neither needs the other.

Same trust model as app.py: a local single-user tool with no auth, whose
"open image" box takes an arbitrary local path by design. Don't expose the
port to an untrusted network.
"""

# Allow this file to be run directly -- "python fme/engines/media_core.py" --
# as well as imported. Run as a script there is no package context, so the
# project root goes on the path before the package imports below.
if __package__ in (None, ""):  # pragma: no cover - only when run as a script
    import os as _os
    import sys as _sys
    _sys.path.insert(0, _os.path.dirname(_os.path.dirname(
        _os.path.dirname(_os.path.abspath(__file__)))))

import argparse
import inspect as _inspect
import csv
import io
import time
import json
import hashlib
import logging
import mimetypes
import re
import os
import shutil
import sqlite3
from fme import sqlwatch
import contextlib
import glob
import subprocess
import sys
import collections
import threading
import traceback
import uuid
import webbrowser
from dataclasses import asdict
from typing import Optional

from flask import Flask, Response, jsonify, request, send_file

from fme.exports import c4all_export
from fme.review import casedb
from fme.web import compression
from fme.web import request_guard
from fme.review import hashsets
from fme.review import setaside
from fme.review import regions
from fme.review import hashstore
from fme.review import remotestore
from fme.review import settings
from fme import sqlite_uri
from fme.review import registry
from fme.review import savedset
from fme.web import manual
from fme.exports import lava_export
from fme.exports import export_files
from fme.exports import report
from fme.exports import report_html
from fme.engines import content_search
from fme.engines import textures
from fme.engines import face_match
from fme.engines import models
from fme.engines import timeutil
from fme.engines import credentials
from fme.engines import edit_match
from fme.engines import frame_match
from fme.engines import imaging
from fme.engines import screening
from fme.engines.pace import Pace
from fme.engines import similarity
from fme.engines import video_frames
from fme.exports import lava_launch
from fme.engines import media_core
from fme.engines import mount_detect
from fme.exports import vic_import

try:
    from fme.engines import fat32_core
except ImportError:  # pragma: no cover - media_gui works without it
    fat32_core = None

# media_gui and media_core must come from the same release. Rather than
# letting a stale module surface as a cryptic "Unknown option(s): cancel_cb"
# halfway through a job, detect it up front and degrade cleanly.
CORE_VERSION = getattr(media_core, "__version__", "unknown")
CORE_FEATURES = getattr(media_core, "FEATURES", frozenset())
_RUN_PARAMS = _inspect.signature(media_core.run_extraction).parameters
SUPPORTS_CANCEL = "cancel_cb" in _RUN_PARAMS
SUPPORTS_INSPECT = hasattr(media_core, "inspect_image")
SUPPORTS_CUSTOM_SIGS = "extra_signatures" in _RUN_PARAMS

CORE_WARNING = ""
if not (SUPPORTS_CANCEL and SUPPORTS_INSPECT and SUPPORTS_CUSTOM_SIGS):
    missing = [n for n, ok in (("cancel", SUPPORTS_CANCEL),
                               ("image inspection", SUPPORTS_INSPECT),
                               ("custom signatures", SUPPORTS_CUSTOM_SIGS)) if not ok]
    CORE_WARNING = (
        f"media_core.py reports version {CORE_VERSION} and does not support "
        f"{', '.join(missing)}. Those controls are disabled. Replace "
        f"media_core.py with the copy from the same release as this file.")

__version__ = "2.1.0"

import sys


def _app_dir() -> str:
    """Where results go by default.

    Frozen, that is the folder holding the executable. Running from source it
    is the current working directory, not the package: `fme/web/` is library
    code and may be inside site-packages, which is no place for evidence.
    """
    # FME_DATA_DIR puts the program's own state -- the case list, the hash
    # store, media_out/ -- somewhere else: a folder on an evidence drive, a
    # read-only install, or a test that must not write beside the code.
    chosen = os.environ.get("FME_DATA_DIR", "").strip()
    if chosen:
        os.makedirs(chosen, exist_ok=True)
        return os.path.abspath(chosen)
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.getcwd()


def _bundle_dir() -> str:
    """Where this module's own data files live (templates and the like)."""
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.dirname(os.path.abspath(__file__))


BASE_DIR = _app_dir()


def _state_dir() -> str:
    """Where the program's own state is kept: the case list and the default
    hash store.

    Frozen, that was the folder holding the .exe -- and each release is
    extracted to a folder of its own, so every upgrade opened an empty case
    list and, unless a store path was set, an empty hash store, the old ones
    left behind in the previous release's folder (v2026.11.346). It is now
    kept per Windows account beside the settings, which already survived an
    upgrade. FME_DATA_DIR still wins; from source it is the working folder.
    """
    if os.environ.get("FME_DATA_DIR", "").strip():
        return BASE_DIR
    if getattr(sys, "frozen", False):
        where = settings.folder()
        os.makedirs(where, exist_ok=True)
        return where
    return os.getcwd()


# A file this program wrote, recognized by its tables -- never a cases.db
# some other program left in a neighboring folder.
_STATE_FILES = {"cases.db": {"cases"}, "hash_store.db": {"hashes", "store_meta"}}


def _carry_over(name: str, state_dir: str, app_dir: str) -> str:
    """Bring `name` into `state_dir` from the release that last kept it there,
    once: from this .exe's own folder, or from a sibling release folder
    beside it (FME-v2026.11.344-windows next to FME-v2026.11.346-windows),
    the newest. Copied with SQLite's backup, so a database left mid-write is
    copied whole; the original stays where it was. Returns where it came
    from, or "".
    """
    target = os.path.join(state_dir, name)
    if os.path.exists(target) or os.path.abspath(state_dir) == os.path.abspath(app_dir):
        return ""
    parent = os.path.dirname(os.path.abspath(app_dir))
    found = [os.path.join(app_dir, name)]
    for pattern in (os.path.join(parent, "*", name), os.path.join(parent, "*", "*", name)):
        found += glob.glob(pattern)
    candidates = []
    for path in dict.fromkeys(found):
        try:
            with contextlib.closing(sqlwatch.named("program state", 
                    sqlite_uri.ro_uri(path), uri=True)) as db:
                tables = {r[0] for r in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")}
            if _STATE_FILES[name] <= tables:
                candidates.append((os.path.getmtime(path), path))
        except (OSError, sqlite3.Error):
            continue
    if not candidates:
        return ""
    source = max(candidates)[1]
    if os.path.getsize(source) > _COPY_LIMIT:
        return _move_over(name, source, target, state_dir)
    # Its own part file: two copies of the program starting together each
    # wrote the same one.
    part = f"{target}.{os.getpid()}.part"
    try:
        with contextlib.closing(sqlwatch.named("program state", 
                sqlite_uri.ro_uri(source), uri=True)) as src, \
                contextlib.closing(sqlwatch.named("program state", part)) as dst:
            src.backup(dst)
        if os.path.exists(target):          # the other copy got there first
            os.remove(part)
            return ""
        os.replace(part, target)
    except (OSError, sqlite3.Error) as exc:
        logging.getLogger("fme.gui").warning(
            "Could not bring %s over from %s: %s", name, source, exc)
        with contextlib.suppress(OSError):
            os.remove(part)
        return ""
    # LOG is made further down; this runs as the module loads.
    logging.getLogger("fme.gui").warning(
        "Brought %s over from the earlier release at %s; it is now kept in %s.",
        name, source, state_dir)
    return source


# Above this a store is moved, not copied: a store holding Project VIC or
# NSRL sets runs to gigabytes, and copying one held the program's start for
# minutes and doubled the space it took.
_COPY_LIMIT = 512 * 1024 * 1024


def _move_over(name: str, source: str, target: str, state_dir: str) -> str:
    """A large state file moved, with its write-ahead files, when it is on
    the same drive -- instant, and the earlier release (superseded) then
    starts without it. On another drive it is left where it is and the
    settings point at it, so it is still the store in use."""
    try:
        for suffix in ("-wal", "-shm"):
            if os.path.exists(source + suffix):
                os.replace(source + suffix, target + suffix)
        os.replace(source, target)
        logging.getLogger("fme.gui").warning(
            "Moved %s from the earlier release at %s to %s.", name, source, state_dir)
        return source
    except OSError:
        if name == "hash_store.db":
            settings.save({"store_path": source})
            logging.getLogger("fme.gui").warning(
                "The hash store at %s is too large to copy and on another drive; "
                "it is used where it is (Settings shows its path). Move it out of "
                "the release folder before deleting that folder.", source)
            return source
        return ""


STATE_DIR = _state_dir()
CARRIED_OVER = {name: _carry_over(name, STATE_DIR, BASE_DIR)
                for name in ("cases.db",)}
# Where results are written. Defaults to media_out/ beside this script, but
# a 128 GB image can easily produce more than the system drive has spare, so
# it is settable from the command line (--output) and from the page.
def _default_out_root() -> str:
    """Where results go when no folder was chosen. Frozen, not inside the
    release's own folder: a release is replaced by the next one, and an old
    release folder deleted took the cases stored in it (v2026.11.346).

    In the home folder itself, never under Documents: Windows commonly
    redirects Documents into OneDrive, and evidence written there would be
    uploaded to the cloud."""
    if getattr(sys, "frozen", False) and not os.environ.get("FME_DATA_DIR", "").strip():
        return os.path.join(os.path.expanduser("~"), "Forensic Media Extractor Cases")
    return os.path.join(BASE_DIR, "media_out")


DEFAULT_OUT_ROOT = _default_out_root()
OUT_ROOT = DEFAULT_OUT_ROOT
# Created on first use, not at import: passing --output should not leave an
# empty media_out/ sitting beside the script.


def checked_output_root(path: str) -> str:
    """The absolute folder `path` names, created and writable, or an error.
    Changes nothing about where other jobs go."""
    resolved = os.path.abspath(os.path.expanduser(path))
    os.makedirs(resolved, exist_ok=True)
    if not os.access(resolved, os.W_OK):
        raise PermissionError(f"Cannot write to {resolved}")
    return resolved


def set_output_root(path: str) -> str:
    """Point new jobs at a different folder. Returns the absolute path."""
    return _remember_output_root(checked_output_root(path))


def _remember_output_root(resolved: str) -> str:
    """Make an already-checked folder the one later jobs use."""
    global OUT_ROOT
    OUT_ROOT = resolved
    return OUT_ROOT


def output_space(root: str, image_size: int = 0) -> dict:
    """Free space where results will land, and whether it looks sufficient.

    Recovered files can approach the size of the source, so a run started on
    a drive with a few gigabytes free will fail hours in. Better to say so
    before it starts.
    """
    try:
        probe = root
        while probe and not os.path.isdir(probe):   # not created yet
            parent = os.path.dirname(probe)
            if parent == probe:
                break
            probe = parent
        usage = shutil.disk_usage(probe or root)
    except OSError as exc:
        return {"path": root, "error": str(exc)}
    info = {"path": root, "free": usage.free,
            "free_human": media_core.human(usage.free),
            "total_human": media_core.human(usage.total)}
    if image_size:
        info["image_size"] = image_size
        info["tight"] = usage.free < image_size * 0.25
    return info

LOG = logging.getLogger("fme.gui")

app = Flask(__name__)
# Only this program's own page may drive it: see request_guard.
request_guard.install(app)
# A case's file list goes to the page gzipped: 51 MB was 4 MB (compression).
compression.install(app)


class _QuietRequests(logging.Filter):
    """Keep the console readable.

    The page polls job status about twice a second and pulls a thumbnail for
    every recovered file, and Werkzeug logs a line for each. After a run
    finishes, that scroll of GET lines looks exactly like the tool is still
    working when it is not. Successful requests to those two endpoints are
    dropped; everything else -- errors, and every request that changes state
    -- still prints.
    """

    NOISY = ("/api/dbwatch", "/api/status", "/api/active", "/api/file", "/api/capabilities",
             "/api/browse", "/api/sources", "/api/title",
             "/api/screening/status")

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if ' 200 -' not in message and ' 304 -' not in message:
            return True
        return not any(path in message for path in self.NOISY)


logging.getLogger("werkzeug").addFilter(_QuietRequests())

JOBS = {}
JOBS_LOCK = threading.Lock()
# Case folders something is writing to outside a job: a reprocess runs in
# its request, and two at once appended to one manifest.csv.
WRITING: set = set()


def _same_dir(a: str, b: str) -> bool:
    return os.path.normcase(os.path.abspath(a or "")) == \
        os.path.normcase(os.path.abspath(b or ""))


def folder_busy(out_dir: str) -> str:
    """Why this case folder must not be written to now, or "".

    A run in progress has no manifest.json yet, so the case list offered to
    "rebuild" it, and rebuilding wrote a partial manifest into a folder the
    run was still writing; a reprocess could start beside another. Asked
    under JOBS_LOCK so the answer and the claim that follows are one step.
    """
    for job in JOBS.values():
        if job.get("status") == "running" and _same_dir(job.get("out_dir"), out_dir):
            return "an extraction is still writing to this case folder"
    if any(_same_dir(d, out_dir) for d in WRITING):
        return "this case is already being reprocessed"
    return ""

# The image the examiner has loaded and accepted. Extraction runs against
# this and nothing else, so a half-typed path in the box can never become the
# thing that gets carved.
ACTIVE = {"path": None, "info": None}
ACTIVE_LOCK = threading.Lock()

# The id of the most recently started job. A browser reload throws away the
# page's copy, but the extraction itself runs in a thread here and carries on
# regardless -- so the page can ask what it was working on and rejoin it.
LAST_JOB = {"id": None}

# Hash sets loaded for this run of the program. Held in memory because a
# national set is hundreds of megabytes and reloading it per job would make
# the feature unusable.
HASH_SETS: list = []
HASH_LOCK = threading.Lock()

# The store kept between cases. Default beside the program so it is found
# without configuration; point it at a share to use one across an office.
# The list of cases processed here. Beside the program by default, so it is
# found without configuration; put it on a share to see an office's cases.
REGISTRY_PATH = os.path.join(STATE_DIR, "cases.db")
REGISTRY: dict = {"db": None}
REGISTRY_LOCK = threading.Lock()


def _registry():
    with REGISTRY_LOCK:
        if REGISTRY["db"] is None:
            REGISTRY["db"] = registry.CaseRegistry(REGISTRY_PATH)
        return REGISTRY["db"]


if not settings.load().get("store_path"):
    # A store whose path was set is wherever it was set; the default one
    # moves with the case list.
    CARRIED_OVER["hash_store.db"] = _carry_over("hash_store.db", STATE_DIR, BASE_DIR)
STORE_PATH = (settings.load().get("store_path")
              or os.path.join(STATE_DIR, "hash_store.db"))
STORE: dict = {"db": None}
STORE_LOCK = threading.Lock()


# What a shared store needs beyond its address: who is asking, and which
# certificate to trust. Held for the session only -- a token is the holder's
# identity on a store full of this material, and an examination machine is
# the wrong place to write one down.
STORE_TOKEN = {"token": "", "cert": ""}

# What this machine remembered last time. Retyping an address, a
# certificate path and a token every morning is not security: it is how a
# token ends up in a text file on somebody's desktop.
_REMEMBERED = settings.load()
if _REMEMBERED.get("store_token"):
    STORE_TOKEN["token"] = _REMEMBERED["store_token"]
if _REMEMBERED.get("store_cert"):
    STORE_TOKEN["cert"] = _REMEMBERED["store_cert"]

# The results folder, which was saved and never read back.
#
# Settings took it, wrote it to the settings file, and the next launch
# ignored it: the store path, the token and the certificate were
# restored here and this was not. An examiner set a central folder,
# saw it in Settings, and every run still went to the default beside
# the program.
#
# Restored defensively, because the folder may be on a drive that is
# not attached today: if it cannot be used, the program says so once
# and keeps the default rather than refusing to start.
if _REMEMBERED.get("output_root"):
    try:
        set_output_root(_REMEMBERED["output_root"])
    except (OSError, PermissionError) as _exc:
        LOG.warning("The saved results folder %s cannot be used (%s). "
                    "Results will go to %s until it is changed in "
                    "Settings.", _REMEMBERED["output_root"], _exc, OUT_ROOT)


def _store(path: str = "", create: bool = True):
    """The hash store in use: a file here, or a server on another machine.

    A URL gives a client to the shared store rather than a local database.
    The rest of the program calls the same methods either way, so nothing
    else has to know which it is holding.
    """
    global STORE_PATH
    where = path or STORE_PATH
    if remotestore.looks_remote(where):
        with STORE_LOCK:
            if path:
                STORE_PATH = path.rstrip("/")
            # Built per call rather than cached: a changed token or address
            # should take effect at once, and there is no file to hold open.
            return remotestore.RemoteHashStore(
                STORE_PATH, STORE_TOKEN["token"],
                ca_cert=STORE_TOKEN.get("cert", ""))
    with STORE_LOCK:
        if path and os.path.abspath(path) != STORE_PATH:
            if STORE["db"] is not None:
                STORE["db"].close()
                STORE["db"] = None
            STORE_PATH = os.path.abspath(path)
        if STORE["db"] is None:
            # Opening is not creating. A store is made by importing into it,
            # which is deliberate; opening a path that holds nothing should
            # say so rather than quietly producing an empty one.
            STORE["db"] = hashstore.HashStore(STORE_PATH, create=create)
        return STORE["db"]


def _store_warning(path: str) -> str:
    """What to say about where somebody has just pointed the store."""
    if remotestore.looks_remote(path):
        return ""
    if hashstore.is_network_path(path):
        return ("That path is on a network share. A hash store is a SQLite "
                "database and needs file locking that shares implement badly "
                "or not at all: it will be slow, it can fail with a disk I/O "
                "error, and two machines writing to it can corrupt it "
                "quietly. Keep the store on a disk in the machine that holds "
                "it and reach it from here with its address instead — that "
                "is what the hash store server is for.")
    return ""

# One open case database per job output folder. Review decisions live beside
# the recovered files, keyed by hash, so they survive the program closing.
CASES: dict = {}
CASE_LOCK = threading.Lock()


_DIGEST_INDEX: dict = {}


def _foreign_digests(job_id: str, digests) -> list:
    """The digests among these that are not files of this job's case.

    A grading is written into the case of the job it names. When the page
    showed one case's files under another's job -- a slow open overtaken by
    a newer one -- a grading of one of them went into the wrong case.db and
    was answered "ok" (v2026.11.319). Refused instead.
    """
    wanted = {str(d).lower() for d in digests if d}
    if not wanted:
        return []
    with JOBS_LOCK:
        rows = (JOBS.get(job_id) or {}).get("files") or []
        # Kept beside the job, not in it: the job is sent to the page whole.
        held = _DIGEST_INDEX.get(job_id)
        if held is None or held[0] is not rows or held[1] != len(rows):
            held = (rows, len(rows),
                    {str(f.get("sha256") or "").lower() for f in rows})
            _DIGEST_INDEX[job_id] = held
    return sorted(wanted - held[2])


def _refuse_foreign(job_id: str, digests):
    """An error response if any digest is not this case's, else None."""
    stray = _foreign_digests(job_id, digests)
    if not stray:
        return None
    return error_response(ValueError(
        f"{len(stray)} of these file(s) are not in this case (the page may be "
        f"showing another case). Nothing was changed; reopen the case."),
        status=409)


def _sync_stash(case, job_id: str, digests) -> None:
    """Make the examiner's stash say what the case now says about these files.

    A person's grade in the case's own scheme goes in; anything else -- an
    undone grade, an uncategorized file, a hash set's grade, an examiner's
    own category (10 and up, which means something only in its case) --
    comes out. The stash only ever added: an undone CAM grade stayed, and
    was applied to the next case holding the file (v2026.11.319).
    """
    if settings.load().get("stash_on", "1") == "0" or not digests:
        return
    try:
        from fme.review import stash as _stash
        by_digest = _job_index(job_id, "sha256")
        names = {c["code"]: c["name"] for c in case.categories()}
        keep, drop = [], []
        for digest in digests:
            decided = case.decision(digest)
            file = by_digest.get(digest) or {}
            ids = [digest, file.get("md5", ""), file.get("sha1", "")]
            code = decided.get("category")
            if (code is None or code == case.uncategorized or decided.get("auto")
                    or code not in case.scheme.codes):
                drop += [d for d in ids if d]
            else:
                keep.append({"sha256": digest, "md5": ids[1], "sha1": ids[2],
                             "category": code, "label": names.get(code, "")})
        own = _stash.Stash(settings.load().get("stash_path", ""))
        try:
            if drop:
                own.forget(drop)
            if keep:
                own.add(keep, note=getattr(case, "case_number", "") or "",
                        region=case.region)
        finally:
            own.close()
    except Exception as exc:  # noqa: BLE001
        # A grading is never lost over the stash -- but said where it is seen.
        LOG.warning("could not update the stash: %s", exc)
        traceback.print_exc()


def _case_for(job_id: str):
    """The case database for a job, opened on first use."""
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        out_dir = job["out_dir"] if job else None
        examiner = (job or {}).get("examiner", "")
        case_number = (job or {}).get("case_number", "")
    if not out_dir:
        return None
    with CASE_LOCK:
        held = CASES.get(out_dir)
        if held is not None and not _still_its_file(held):
            # The case.db this handle has open is no longer the one in the
            # folder -- deleted, or replaced by a restore from backup. Kept,
            # every grading went into the old file and was answered "ok"
            # (v2026.11.319).
            CASES.pop(out_dir, None)
            try:
                held.close(force=True)
            except Exception:  # noqa: BLE001 - it is being let go of
                pass
        if not os.path.isdir(out_dir):
            return None         # the case folder is gone; nothing to open
        if out_dir not in CASES:
            # A new case takes the region chosen in Settings; one that
            # exists keeps the region it was made under.
            CASES[out_dir] = casedb.open_case(
                out_dir, examiner, case_number,
                region=settings.load().get("category_region") or "US")
            # Every request borrows this one handle; none of them may close it.
            CASES[out_dir].shared = True
            try:
                # An examiner's own categories and flags should be there from
                # the first file, not re-created by hand in every case.
                savedset.apply(out_dir,
                               os.path.join(BASE_DIR, savedset.DEFAULT_NAME))
            except (OSError, ValueError, sqlite3.Error):
                pass    # a scheme is a convenience; never fail a case over it
            CASES[out_dir]._identity = _file_identity(CASES[out_dir].path)
        case = CASES[out_dir]
    # Who is grading: the examiner this machine says, not whoever ran the
    # extraction -- a reviewer's grades were credited to the extractor, and
    # a case not in the registry recorded no name at all (v2026.11.319).
    case.examiner = (settings.load().get("examiner") or "").strip() or examiner \
        or case.examiner
    return case


def _file_identity(path: str):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_dev, st.st_ino)


def _still_its_file(case) -> bool:
    """Is the case.db this handle opened still the file at its path?"""
    now = _file_identity(case.path)
    return now is not None and now == getattr(case, "_identity", now)


def _release_case(out_dir: str) -> bool:
    """Close a case's handle, unless a run is still writing to it."""
    with JOBS_LOCK:
        busy = any(j.get("out_dir") == out_dir and j.get("status") == "running"
                   for j in JOBS.values())
    if busy:
        return False
    with CASE_LOCK:
        held = CASES.pop(out_dir, None)
    if held is not None:
        try:
            held.close(force=True)
        except Exception:  # noqa: BLE001
            pass
    return True

# Custom carve signatures for this run of the program, mirroring the FAT32
# tool's per-session list. Held server-side so every job picks them up
# without the browser having to resend them.
CUSTOM_SIGNATURES = []
SIG_LOCK = threading.Lock()

# How often a running job reads the files it has found into the page.
LIVE_REFRESH_SECONDS = float(os.environ.get("FME_LIVE_REFRESH") or 4.0)
# Phases whose progress counts bytes of evidence, so a rate is a read speed.
BYTE_PHASES = frozenset({"carve", "hash", "filesystem"})

# .json: a Project VIC export with its media beside it opens as a case.
IMAGE_EXTENSIONS = {".img", ".dd", ".raw", ".e01", ".e02", ".ex01", ".l01",
                    ".json",
                    ".001", ".bin", ".vmdk", ".vhd", ".vhdx", ".qcow", ".qcow2",
                    # The rest the vendored reader opens: picked out in the
                    # file chooser like the others (v2026.11.338).
                    ".lx01", ".s01", ".aff", ".aff4", ".ad1", ".dmg",
                    ".sparseimage", ".asif"}

DEFAULT_IMAGE_PATH = ""


def error_response(exc, status=400):
    return jsonify({"ok": False, "error": str(exc)}), status


# --------------------------------------------------------------------------
# API
# --------------------------------------------------------------------------
def _vendor_fs_status() -> dict:
    """What the extra reader adds, and under what terms."""
    try:
        from fme.engines import vendor_fs
        return vendor_fs.status()
    except Exception:  # noqa: BLE001 - its absence is not a failure
        return {"available": False, "kinds": []}


def _openable_containers() -> list:
    found = ["raw/dd/img", "split raw (.001…)"]
    vendored = False
    try:
        vendored = media_core.ewfprobe_available()
    except Exception:  # noqa: BLE001 - a capability list is never a failure
        vendored = False
    if media_core.pyewf is not None or vendored:
        found.append(".E01/.Ex01/.L01/.Lx01")
    if vendored:
        found += ["AFF4", "AD1", "DMG/sparseimage", "VHD/VHDX", "QCOW2", "ASIF"]
    return found


@app.route("/api/capabilities")
def api_capabilities():
    return jsonify({
        "ok": True,
        "pytsk3": media_core.tsk_enabled(),
        "pyewf": media_core.pyewf is not None,
        "vendor_fs": _vendor_fs_status(),
        "filesystems": (["FAT12/16/32", "exFAT", "NTFS", "HFS+"] + (["APFS (TSK)"] if "apfs" in media_core.tsk_kinds() else ["APFS (vendored reader)"])
                        if media_core.tsk_enabled()
                        else ["FAT32 (via fat32_core)"]),
        # What can be opened, whoever reads it. It listed only what libewf
        # added, and the page then said "install libewf-python for .E01" on
        # every machine without it -- where the vendored reader opens .E01,
        # and AFF4, AD1, DMG, VHD(X), QCOW2 and ASIF besides (v2026.11.346).
        "containers": _openable_containers(),
        "engine": media_core._engine_description(),
        "default_path": DEFAULT_IMAGE_PATH,
        "release": media_core.RELEASE,
        "remembered": {
            "store_path": _REMEMBERED.get("store_path", ""),
            "store_cert": _REMEMBERED.get("store_cert", ""),
            "token_saved": bool(_REMEMBERED.get("store_token")),
            "where": settings.path(),
        },
        "gui_version": __version__,
        "gui_path": os.path.abspath(__file__),
        "core_path": getattr(media_core, "__file__", "?"),
        "core_version": CORE_VERSION,
        "core_warning": CORE_WARNING,
        "supports": {"cancel": SUPPORTS_CANCEL, "inspect": SUPPORTS_INSPECT,
                     "custom_signatures": SUPPORTS_CUSTOM_SIGS},
        "has_fat32_core": fat32_core is not None,
        "mixed_install": media_core.mixed_install(),
        "similarity": similarity.status(),
        "video_frames": video_frames.status(),
        "models_on": _accel_status(),
        "imaging": imaging.status(),
        "decode_notes": imaging.noticed(),
        "lava_installed": bool(lava_launch.find_lava()),
        "lava_website": lava_launch.LAVA_WEBSITE,
        "cpu_count": os.cpu_count() or 1,
        "default_workers": (media_core.default_workers()
                            if hasattr(media_core, "default_workers") else 1),
        "supports_workers": "workers" in getattr(media_core, "DEFAULT_OPTIONS", {}),
    })


@app.route("/api/inspect")
def api_inspect():
    """Open the image and report what it is, before any long job starts."""
    if not SUPPORTS_INSPECT:
        return error_response(RuntimeError(CORE_WARNING))
    path = (request.args.get("path") or "").strip()
    if not path:
        return error_response(ValueError("No image path provided"))
    try:
        return jsonify({"ok": True, "info": media_core.inspect_image(path)})
    except Exception as exc:  # noqa: BLE001
        return error_response(exc)


@app.route("/api/vic/import", methods=["POST"])
def api_vic_import():
    """Import a Project VIC export's media, or match a hash set against a
    finished job."""
    data = request.get_json(force=True) or {}
    vic_path = (data.get("path") or "").strip()
    if not vic_path or not os.path.isfile(vic_path):
        return error_response(FileNotFoundError(f"No such file: {vic_path}"))

    job_id = data.get("job", "")
    if job_id:
        with JOBS_LOCK:
            job = JOBS.get(job_id)
        if job is None:
            return error_response(KeyError("Unknown job_id"), status=404)
        manifest = os.path.join(job["out_dir"], "manifest.json")
        if not os.path.isfile(manifest):
            return error_response(FileNotFoundError("That job has no manifest"))
        csv_path = os.path.join(job["out_dir"], "project_vic_matches.csv")
        try:
            result = vic_import.match_manifest(vic_path, manifest, csv_path)
        except (OSError, ValueError) as exc:
            return error_response(exc)
        result.pop("rows", None)
        return jsonify({"ok": True, "mode": "match", "result": result})

    job_id = uuid.uuid4().hex
    # Read once: OUT_ROOT is rebound by other requests.
    job_root = OUT_ROOT
    os.makedirs(job_root, exist_ok=True)
    out_dir = os.path.join(job_root, job_id)
    cancel = threading.Event()
    with JOBS_LOCK:
        JOBS[job_id] = {"status": "running", "done": 0, "total": 0,
                        "recovered": 0, "phase": "projectvic", "files": [],
                        "summary": None, "error": None, "path": vic_path,
                        "out_dir": out_dir, "_cancel": cancel}
    try:
        # A case like any other (v2026.11.336): it was imported into a
        # folder nothing listed, so it could not be opened again.
        _registry().register(out_dir, source=vic_path)
    except (OSError, sqlite3.Error):
        pass

    def progress(done, total, recovered, phase, stats=None):
        with JOBS_LOCK:
            JOBS[job_id].update(done=done, total=total, recovered=recovered,
                                phase=phase)

    def run():
        try:
            summary, files, categories = _import_vic_case(
                job_id, vic_path, out_dir,
                files_root=(data.get("files_root") or "").strip(),
                verify=not data.get("no_verify"),
                progress=progress, cancel=cancel.is_set)
            _categorize_from_vic(job_id, summary, categories)
            with JOBS_LOCK:
                JOBS[job_id].update(
                    status="canceled" if summary.get("canceled") else "done",
                    phase="finished", summary=summary,
                    recovered=len(files),
                    files=_file_entries(files))
        except Exception as exc:  # noqa: BLE001
            with JOBS_LOCK:
                JOBS[job_id].update(status="error", error=str(exc))
            traceback.print_exc()

    with JOBS_LOCK:
        LAST_JOB["id"] = job_id   # so a page reload can rejoin this run
    threading.Thread(target=run, daemon=True).start()
    return jsonify({"ok": True, "mode": "import", "job_id": job_id})


def _import_vic_case(job_id: str, vic_path: str, out_dir: str, *,
                     files_root: str = "", verify: bool = True,
                     progress=None, cancel=None) -> tuple:
    """Run a Project VIC export -- Physical Analyzer's, or anyone's -- as a
    case: its media copied into the case and verified against the record.

    Answers (summary, files, categories): {sha256: the category the export
    gave}, for _categorize_from_vic once the job holds the files.
    """
    summary = vic_import.import_media(
        vic_path, out_dir, files_root=files_root, verify=verify,
        progress_cb=progress, cancel_cb=cancel)
    files = summary.pop("files", [])
    categories = summary.pop("categories", {})
    try:
        _registry().refresh(out_dir)
    except (OSError, sqlite3.Error):
        pass
    return summary, files, categories


def _categorize_from_vic(job_id: str, summary: dict, categories: dict) -> dict:
    """Grade the case's files as the export graded them.

    Through _apply_hash_categories, so the export is treated as a hash set:
    only a file nobody has graded is changed, the record's VICS category is
    mapped onto the case's scheme, and the decision is marked as the set's,
    not the examiner's. A file whose bytes did not match its record is not
    in the map (import_media leaves it out).
    """
    if not categories:
        return {"categorized": 0}
    name = summary.get("source_application") or "Project VIC"
    label = f"{name} export"
    lookup = {digest: [{"kind": "projectvic", "category": cat, "set": label}]
              for digest, cat in categories.items()}
    try:
        result = _apply_hash_categories(job_id, lookup)
    except (OSError, sqlite3.Error) as exc:
        print(f"[projectvic] categories not applied: {exc}", flush=True)
        return {"categorized": 0, "error": str(exc)}
    summary["vic_categorized"] = result.get("categorized", 0)
    with JOBS_LOCK:
        if job_id in JOBS:
            JOBS[job_id]["vic_categorized"] = result.get("categorized", 0)
    return result


def _print_finished(summary: dict, files: list) -> None:
    """Say plainly, on the console, that the work is over.

    Anything printed after this is the browser fetching thumbnails, not the
    extraction continuing.
    """
    canceled = summary.get("canceled") or summary.get("cancelled")
    line = "=" * 66
    print(f"\n{line}")
    if summary.get("source_unavailable"):
        print("  STOPPED -- THE EVIDENCE COULD NOT BE READ ANY MORE")
        print(f"  {summary['source_unavailable']}")
        print("  This case is INCOMPLETE. Reconnect the drive and run it again.")
    else:
        print("  CANCELED" if canceled else "  FINISHED")
    print(line)
    print(f"  Source        : {summary.get('image', '')}")
    print(f"  Files recovered: {len(files)}")
    for key, label in (("fs_files", "from the file system"),
                       ("carved_files", "carved"),
                       ("db_files", "from database blobs"),
                       ("embedded_files", "embedded in other files"),
                       ("folder_files", "from the folder scan"),
                       ("package_files", "from the package")):
        if summary.get(key):
            print(f"     {summary[key]:>8}  {label}")
    print(f"  Duplicates    : {summary.get('duplicates_suppressed', 0)} collapsed")
    if summary.get("output_failure"):
        print(f"  STOPPED       : the output failed ({summary['output_failure']})"
              " -- this case is INCOMPLETE")
    if summary.get("write_failed") or summary.get("read_failed"):
        print(f"  NOT RECOVERED : {summary.get('write_failed', 0)} write failure(s),"
              f" {summary.get('read_failed', 0)} evidence read failure(s)"
              " -- listed under 'failures' in manifest.json")
    print(f"  Elapsed       : {summary.get('elapsed_seconds', 0)}s")
    print(f"  Output        : {summary.get('output_dir', '')}")
    if summary.get("project_vic"):
        print(f"  Project VIC   : {summary['project_vic']}")
    if summary.get("lava"):
        print(f"  LAVA          : {summary['lava']}{os.sep}_lava_data.lava")
    print(f"{line}")
    print("  Nothing further is running. Log lines after this point are the")
    print("  browser loading previews.\n")


class _ManifestTail:
    """The rows appended to a manifest.csv since the last look.

    The run appends to the manifest as it goes, so each look reads from
    where the last one stopped and returns only what is new. A row can be
    caught half-written -- the last line without its newline, or a quoted
    field whose line break has not arrived -- so a look takes only complete
    lines, and if what it took does not parse into whole rows it takes
    nothing and tries again at the next look, once the writer has finished.
    """

    def __init__(self, path: str):
        self.path = path
        self.pos = 0
        self.header = None
        # Set when the file turned out shorter than what was already read
        # -- rewritten, not appended to -- so the caller starts its list
        # again from what this look returns.
        self.restarted = False
        self.identity = None
        self.skipped = 0            # damaged rows dropped, for whoever asks

    def read_new(self) -> list:
        self.restarted = False
        try:
            with open(self.path, "rb") as fh:
                # Replaced, not appended to: OutputManager rewrites the
                # manifest whole and renames it into place. Shorter was the
                # only sign looked for, and a rewrite is usually as long or
                # longer -- so the tail went on reading the new file from
                # the old one's byte offset, part way through some row.
                st = os.fstat(fh.fileno())
                identity = (st.st_dev, st.st_ino)
                replaced = self.identity is not None and identity != self.identity
                self.identity = identity
                fh.seek(0, os.SEEK_END)
                if replaced or fh.tell() < self.pos:
                    self.pos, self.header, self.restarted = 0, None, True
                fh.seek(self.pos)
                chunk = fh.read()
        except OSError:
            return []
        cut = chunk.rfind(b"\n")
        if cut < 0:
            return []
        text = chunk[:cut + 1].decode("utf-8", "replace")
        try:
            rows = [r for r in csv.reader(io.StringIO(text, newline="")) if r]
        except csv.Error:
            return []
        header = self.header
        if header is None:
            if not rows:
                return []
            header, rows = rows[0], rows[1:]
        if rows and len(rows[-1]) != len(header):
            return []               # a row still being written; next look
        # A wrong-length row with whole rows after it is not being written:
        # it is damaged, and waiting for it -- as this once did for any bad
        # row -- would hold the live gallery and Details at that row for the
        # rest of the run. It is dropped, and said so.
        bad = sum(1 for row in rows if len(row) != len(header))
        if bad:
            self.skipped += bad
            rows = [row for row in rows if len(row) == len(header)]
            LOG.warning("%s: %d row(s) with the wrong number of fields were "
                        "skipped; manifest.json, written at the end, is not "
                        "affected", self.path, bad)
        self.header = header
        self.pos += cut + 1
        return [dict(zip(header, row)) for row in rows]


def _live_row(row: dict) -> Optional[dict]:
    """A manifest.csv row as the same record manifest.json would hold.

    CSV holds text. This used to convert a few fields by hand -- size,
    deleted, instances, the coordinates -- and pass the rest on as text, so
    `container` arrived as "False", which is true: every file in the live
    gallery counted as a container and was hidden unless Show containers
    was on, and `animated` was true for all of them. Read through the same
    function a resume uses, every field gets the type the Record declares,
    and the live view cannot disagree with the finished one. None for a row
    that does not read as a record.
    """
    rec = media_core._record_from_row(row)
    return asdict(rec) if rec is not None else None


_RECORDS_CACHE: dict = {}
_RECORDS_LOCK = threading.Lock()


class _CaseRecords:
    """One case's records: read once, then only what has been appended.

    Keyed on (mtime, size), a cache of the whole parse missed on every
    click during a run -- the file grows between any two -- so each click
    parsed the whole manifest again: 10.9 s at 200,000 rows, with the GIL
    held, stalling the status poll and the extraction thread with it.
    """

    def __init__(self, out_dir: str):
        self.out_dir = out_dir
        # _ManifestTail keeps a byte offset; two clicks reading one tail at
        # once would each advance it past rows the other never parsed.
        self.lock = threading.Lock()
        self.json_key = None
        self.files, self.dups = [], []
        self.tails = (_ManifestTail(os.path.join(out_dir, "manifest.csv")),
                      _ManifestTail(os.path.join(out_dir, "duplicates.csv")))

    def refresh(self) -> tuple:
        json_path = os.path.join(self.out_dir, "manifest.json")
        try:
            st = os.stat(json_path)
        except FileNotFoundError:
            st = None
        if st is not None:
            key = (st.st_mtime_ns, st.st_size)
            if key != self.json_key:
                with open(json_path, encoding="utf-8") as fh:
                    manifest = json.load(fh)
                self.files = manifest.get("files", [])
                self.dups = manifest.get("duplicates", [])
                self.json_key = key
            return self.files, self.dups
        if not os.path.isfile(self.tails[0].path):
            raise FileNotFoundError(
                f"Nothing has been recorded in {self.out_dir} yet: neither "
                f"manifest.json nor manifest.csv is there.")
        held = [self.files, self.dups]
        for i, tail in enumerate(self.tails):
            fresh = [rec for rec in map(_live_row, tail.read_new())
                     if rec is not None]
            # Rebound, never appended to: another request may still be
            # walking the list it was handed.
            if tail.restarted:
                held[i] = fresh
            elif fresh:
                held[i] = held[i] + fresh
        self.files, self.dups = held
        return self.files, self.dups


def _feed_case_records(out_dir: str, tail: "_ManifestTail", before: int,
                       records: list) -> None:
    """Hand rows the run has just parsed to the case's Details cache.

    Only when the cache stands exactly where the run's look began: if a
    Details click has read on its own since, the two are not at the same
    place, and adding these would list some rows twice. Skipping costs only
    the parse the cache will then do itself.
    """
    with _RECORDS_LOCK:
        entry = _RECORDS_CACHE.get(out_dir)
        if entry is None:
            entry = _RECORDS_CACHE[out_dir] = _CaseRecords(out_dir)
            while len(_RECORDS_CACHE) > 8:
                _RECORDS_CACHE.pop(next(iter(_RECORDS_CACHE)))
    with entry.lock:
        mine = entry.tails[0]
        if tail.restarted:
            entry.files = list(records)
        elif mine.pos == before and mine.header in (None, tail.header):
            entry.files = entry.files + records
        else:
            return
        mine.pos, mine.header, mine.identity = tail.pos, tail.header, tail.identity


def case_records(out_dir: str) -> tuple:
    """(files, duplicates) for a case folder, as manifest.json holds them.

    From manifest.json once a run has written it, and from manifest.csv and
    duplicates.csv while the run is still going -- manifest.json is written
    only at the end, so the details pane, which read it on every click,
    answered "[Errno 2] No such file or directory" for any file clicked
    during a run. Each case keeps its parse and reads only what was
    appended since (_CaseRecords).
    """
    with _RECORDS_LOCK:
        entry = _RECORDS_CACHE.pop(out_dir, None) or _CaseRecords(out_dir)
        _RECORDS_CACHE[out_dir] = entry         # reinserted: least recent first
        while len(_RECORDS_CACHE) > 8:
            _RECORDS_CACHE.pop(next(iter(_RECORDS_CACHE)))
    with entry.lock:
        return entry.refresh()


#### Opening a case, with progress (v2026.11.331) ############################
#
# Opening a case of 220,000 files read a 160 MB manifest, built an entry for
# every file, restored the earlier hash matches and similarity, and recounted
# the case -- ten seconds and more inside one request, with nothing on the
# screen. It looked hung; a second click started it again. The page now asks
# for it in the background and polls /api/cases/opening, which says what it
# is doing and how far through it is.
#
# The entries are also kept beside the manifest (OPEN_CACHE), keyed to the
# manifest's size and time and to this build: building them was half the
# time, and they are the same on every open.
OPENING: dict = {}
OPENING_LOCK = threading.Lock()
OPEN_CACHE = ".fme_files_cache.json"


def _opening(job_id: str, **changes) -> None:
    with OPENING_LOCK:
        if job_id in OPENING:
            entry = OPENING[job_id]
            # Every stage passed, in order, as well as the one now: a stage
            # over in a few milliseconds -- the kept file list read back --
            # fell between two looks and was never seen (v2026.11.340).
            stage = changes.get("stage")
            if stage and (entry.get("stages") or [None])[-1] != stage:
                entry.setdefault("stages", []).append(stage)
            entry.update(changes)


def _open_cache_key(manifest_path: str) -> dict:
    info = os.stat(manifest_path)
    return {"size": info.st_size, "mtime_ns": info.st_mtime_ns,
            "build": media_core.RELEASE,
            "formats": sorted(PREVIEWABLE) + ["|"] + sorted(CONVERTIBLE)}


def _read_with_progress(path: str, job_id: str, stage: str) -> bytes:
    size = os.path.getsize(path) or 1
    parts, read = [], 0
    with open(path, "rb") as fh:
        while True:
            piece = fh.read(8 * 1024 * 1024)
            if not piece:
                break
            parts.append(piece)
            read += len(piece)
            _opening(job_id, stage=stage, done=read, total=size, unit="bytes")
    return b"".join(parts)


def _case_entries(out_dir: str, job_id: str) -> tuple:
    """(entries, summary, file count) for a case folder: from the kept
    entries when they still match the manifest, otherwise built afresh and
    kept for next time."""
    manifest_path = os.path.join(out_dir, "manifest.json")
    cache_path = os.path.join(out_dir, OPEN_CACHE)
    key = _open_cache_key(manifest_path)
    try:
        if os.path.isfile(cache_path):
            kept = json.loads(_read_with_progress(
                cache_path, job_id, "Reading the case's prepared file list"))
            if kept.get("key") == key and isinstance(kept.get("files"), list):
                return kept["files"], dict(kept.get("summary") or {}), len(kept["files"])
    except (OSError, ValueError):
        pass        # rebuilt below; a damaged copy is only a slower open
    manifest = json.loads(_read_with_progress(
        manifest_path, job_id, "Reading the case's list of files"))
    rows = manifest.get("files", [])
    total = len(rows)
    entries = []
    shown_again = _media_holding_a_find(rows)
    for n, row in enumerate(rows):
        entries.append(_job_file_entry(row, shown_again))
        if n % 5000 == 0:
            _opening(job_id, stage="Preparing the files for the gallery",
                     done=n, total=total, unit="files")
    summary = dict(manifest.get("summary", {}))
    try:
        # Serialized now, before anything adds to the entries; written in
        # the background so the open does not wait on the disk.
        text = json.dumps({"key": key, "summary": summary, "files": entries},
                          separators=(",", ":"))

        def keep():
            tmp = cache_path + f".{os.getpid()}.{threading.get_ident()}.part"
            try:
                with open(tmp, "w", encoding="utf-8") as fh:
                    fh.write(text)
                os.replace(tmp, cache_path)
            except OSError:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
        threading.Thread(target=keep, daemon=True, name="open-cache").start()
    except (TypeError, ValueError):
        pass
    return entries, summary, total


# Jobs whose files were let go because their case was opened again: the id
# is kept so a request naming one is told so, rather than answered from an
# empty list as if the case had no files.
RELEASED_JOBS: set = set()


def _release_older_copies(out_dir: str, keep: str) -> int:
    """Every open of a case made a new job holding the case's whole file
    list, and none was ever let go: about 200 MB a time for a case of
    221,292 files, so a day of reopening one large case on a 16 GB machine
    held gigabytes of lists nobody could reach (v2026.11.335). Earlier copies
    of the same case are released when it is opened again; another case
    stays open, so two cases side by side in two windows still work."""
    from fme.review import galleryquery
    freed = []
    with JOBS_LOCK:
        for other, job in JOBS.items():
            if (other == keep or job.get("released")
                    or job.get("status") == "running" or not job.get("out_dir")
                    or not _same_dir(job["out_dir"], out_dir)):
                continue
            freed.append(job.get("files") or [])
            job.update(files=[], hash_matches={}, released=True)
            RELEASED_JOBS.add(other)
    for files in freed:
        galleryquery.CACHE.forget(files)
    if freed:
        LOG.info("let go of %d earlier copy(ies) of %s", len(freed), out_dir)
    return len(freed)


@app.before_request
def _refuse_released_job():
    """A request for a copy of a case that was opened again since -- a second
    window left on it -- is told so plainly. Answered from the released
    copy's empty list it would have shown a case with no files."""
    if not RELEASED_JOBS:
        return None
    ident = request.args.get("job") or request.args.get("job_id")
    # A large body is not read twice for this: the routes that write by hash
    # refuse a file the job does not hold (_refuse_foreign), and a released
    # job holds none.
    if not ident and request.method == "POST" and (request.content_length or 0) < 2 ** 20:
        body = request.get_json(silent=True)
        if isinstance(body, dict):
            ident = body.get("job") or body.get("job_id")
    if ident and ident in RELEASED_JOBS:
        return error_response(LookupError(
            "This case was opened again since this window opened it. Reload "
            "the page and open the case again."), status=410)
    return None


# What a picture's results are made from its decoded pixels -- and so made
# wrong while the decoder was wrong. Hash matches, grades and notes are not.
_DECODED_KINDS = ("similarity", "edit_fingerprints", "screening", "faces_*",
                  "faces_scanned_*", "content_vectors_*")


def _refresh_texture_renders(job_id: str) -> dict:
    """Make again what was made from a texture by an older decoder.

    A case keeps tiles, full-size previews and each picture's similarity,
    faces, fingerprints and descriptions made when it was first looked at.
    Until v2026.11.343 a tiled iOS app snapshot was decoded scrambled, and
    all of that was made from the scrambled picture -- and is keyed by the
    file's hash and path, which a better decoder does not change. Opening a
    case made before then drops what came from its textures, once
    (textures.DECODE_VERSION, kept in the case), and the gallery and the
    next pass make them again.
    """
    case = _case_for(job_id)
    if case is None:
        return {}
    try:
        made = int(case.meta_value("texture_decode", "1") or 1)
    except (ValueError, sqlite3.Error):
        made = 1
    if made >= textures.DECODE_VERSION:
        return {}
    with JOBS_LOCK:
        job = JOBS.get(job_id) or {}
        out_dir = job.get("out_dir", "")
        found = [(f.get("rel_path", ""), f.get("sha256", "")) for f in job.get("files") or []
                 if str(f.get("rel_path", "")).lower().endswith(".ktx")]
    removed, kept = 0, []
    for rel, digest in found:
        for path in (_thumb_path(out_dir, rel),
                     os.path.join(out_dir, "_previews", digest[:2], digest + ".jpg")
                     if digest else ""):
            if not path:
                continue
            try:
                os.remove(path)
                removed += 1
            except FileNotFoundError:
                pass
            except OSError:
                kept.append(path)          # held open, on Windows: try next open
    try:
        dropped = case.drop_derived([d for _, d in found], _DECODED_KINDS)
        if not kept:
            # Only once nothing the older decoder drew is left: a tile that
            # could not be removed would otherwise be shown for good.
            case.set_meta_value("texture_decode", textures.DECODE_VERSION)
    except sqlite3.Error as exc:
        print(f"[open] texture renders not refreshed: {exc}", flush=True)
        return {}
    if found:
        print(f"[open] {len(found)} texture(s) decoded again: {removed} tile(s) "
              f"and preview(s) and {dropped} result(s) made by the older decoder "
              f"were dropped", flush=True)
    if kept:
        print(f"[open] {len(kept)} tile(s) or preview(s) could not be removed; "
              f"tried again when the case is next opened", flush=True)
    return {"textures": len(found), "files_removed": removed, "results_dropped": dropped,
            "not_removed": len(kept)}


STUCK_SECONDS = 60


def _restore_steps(job_id: str, out_dir: str):
    """step(name): say the restore has reached `name`, and print in the
    console how long the step before it took when that was more than a few
    seconds. step(None) ends the last one. The page's stage stays "Restoring
    earlier work on the case", with the step under it as its detail."""
    state = {"name": None, "at": time.time(), "timer": None}

    def stuck(name, began):
        # Still on the same step a minute later: say what every thread of
        # the program is doing, so a hang names its own cause. An examiner
        # saw this stage sit with an empty console and nothing to send.
        if state["name"] != name or state["at"] != began:
            return
        print(f"[open] {os.path.basename(out_dir)}: still {name.lower()} after "
              f"{STUCK_SECONDS} s. What each part of the program is doing "
              f"(send this to whoever maintains FME):", file=sys.stderr, flush=True)
        import traceback
        names = {t.ident: t.name for t in threading.enumerate()}
        for ident, frame in sys._current_frames().items():
            print(f"\nThread {names.get(ident, ident)}:", file=sys.stderr)
            print("".join(traceback.format_stack(frame)), file=sys.stderr, end="")
        sys.stderr.flush()

    def step(name):
        now = time.time()
        if state["timer"] is not None:
            state["timer"].cancel()
            state["timer"] = None
        if state["name"] and now - state["at"] > 5:
            print(f"[open] {os.path.basename(out_dir)}: {state['name'].lower()} "
                  f"took {now - state['at']:.0f} s", flush=True)
        state["name"], state["at"] = name, now
        if name:
            timer = threading.Timer(STUCK_SECONDS, stuck, args=(name, now))
            timer.daemon = True
            timer.start()
            state["timer"] = timer
        if name:
            _opening(job_id, stage="Restoring earlier work on the case",
                     detail=name, done=0, total=0, unit="")
        else:
            _opening(job_id, detail="")
    return step


def _open_case(out_dir: str, job_id: str) -> dict:
    """A finished case turned back into a job: what /api/cases/open answers.
    Progress goes to OPENING[job_id] when the page is polling for it."""
    entries, summary, count = _case_entries(out_dir, job_id)
    _opening(job_id, stage="Restoring earlier work on the case", done=0,
             total=0, unit="")
    book = _registry()
    known = book.get(out_dir)
    # What is on disk now, not what the run wrote then: a ProjectVIC.json
    # written by an export after the run was reported as missing on every
    # reopen, and one since deleted as present (v2026.11.320, U11).
    summary["reopened"] = True
    summary.pop("project_vic", None)
    for where in (out_dir, os.path.join(out_dir, "export"), os.path.join(out_dir, "report")):
        try:
            found = sorted(n for n in os.listdir(where)
                           if n.lower().startswith("projectvic") and n.lower().endswith(".json"))
        except OSError:
            continue
        if found:
            summary["project_vic"] = os.path.join(where, found[0])
            break
    with JOBS_LOCK:
        JOBS[job_id] = {
            "status": "done", "done": 1, "total": 1,
            "recovered": count, "phase": "finished",
            "files": entries,
            "summary": summary, "error": None,
            "path": summary.get("image", ""), "out_dir": out_dir,
            "examiner": known.get("examiner", ""),
            "case_number": known.get("case_number", ""),
            "_cancel": threading.Event(), "reopened": True,
        }
        LAST_JOB["id"] = job_id
    # Each step of the restore says what it is doing, on the page and -- when
    # it is slow -- in the console. "Restoring earlier work on the case" sat
    # on screen with nothing to say which part was waiting (v2026.12.348).
    step = _restore_steps(job_id, out_dir)
    step("Letting go of earlier copies of the case")
    _release_older_copies(out_dir, job_id)
    step("Opening the case database")
    case = _case_for(job_id)
    step("Checking texture previews made by an older decoder")
    _refresh_texture_renders(job_id)
    # Bring back what earlier sessions worked out, so a reopened case is
    # where it was left rather than where it started.
    restored = {}
    if case is not None:
        step("Reading back hash-set matches")
        matches = case.derived("hash_matches")
        step("Reading back similarity groups")
        similarity_rows = case.derived("similarity")
        step("Reading back screening scores")
        screened = case.derived("screening")
        step("Putting earlier results on the files")
        if screened:
            for entry in JOBS[job_id]["files"]:
                found = screened.get(entry.get("sha256"))
                if found:
                    apply_screening(entry, found)
        restored = {"hash_matches": len(matches),
                    "similarity": len(similarity_rows)}
        with JOBS_LOCK:
            if matches:
                JOBS[job_id]["hash_matches"] = matches
                for entry in JOBS[job_id]["files"]:
                    if entry.get("sha256") in matches:
                        entry["hash_sets"] = matches[entry["sha256"]]
            if similarity_rows:
                by_path = {row["out_path"]: row for row in similarity_rows.values()
                           if row.get("out_path")}
                JOBS[job_id]["similarity"] = {
                    "hashes": {p: r["dhash"] for p, r in by_path.items() if r.get("dhash")},
                    "phashes": {p: r["phash"] for p, r in by_path.items() if r.get("phash")},
                    "membership": {p: r["group"] for p, r in by_path.items()
                                   if r.get("group")},
                    "stack_membership": {p: r["stack"] for p, r in by_path.items()
                                         if r.get("stack")},
                    "max_distance": 8, "restored": True,
                }
                sizes = {}
                for row in similarity_rows.values():
                    group = row.get("group")
                    if group:
                        sizes[group] = sizes.get(group, 0) + 1
                for entry in JOBS[job_id]["files"]:
                    row = similarity_rows.get(entry.get("sha256"))
                    if row:
                        entry["similar_group"] = row.get("group")
                        entry["similar_count"] = sizes.get(row.get("group"), 1)
            _entries_changed(job_id)

    step(None)
    # The tiles, made ahead from now on: a case opened from the list had
    # every one made while the examiner waited for its page (v2026.11.326).
    _start_prefill(job_id)
    _opening(job_id, stage="Counting the case", done=0, total=0, unit="")
    book.touch(out_dir)
    book.refresh(out_dir)
    return {"ok": True, "job_id": job_id, "out_dir": out_dir,
            "files": count, "restored": restored, "case": book.get(out_dir)}


OPENING_KEPT = 600      # seconds a finished open's answer waits to be collected


def _open_case_in_background(out_dir: str, job_id: str) -> None:
    now = time.time()
    with OPENING_LOCK:
        # An answer nobody came for -- the page was closed while the case
        # opened -- is dropped rather than kept for the life of the program.
        for stale in [k for k, v in OPENING.items()
                      if v.get("ready") and now - v.get("finished", now) > OPENING_KEPT]:
            OPENING.pop(stale, None)
        OPENING[job_id] = {"stage": "Starting", "stages": ["Starting"],
                           "done": 0, "total": 0,
                           "unit": "", "ready": False, "error": None,
                           "out_dir": out_dir, "started": time.time()}

    def work():
        try:
            result = _open_case(out_dir, job_id)
            _opening(job_id, ready=True, result=result, stage="Ready",
                     finished=time.time())
        except ValueError as exc:
            # json's errors are ValueErrors: a manifest cut short or damaged.
            LOG.warning("opening %s failed: %s", out_dir, exc)
            _opening(job_id, ready=True, finished=time.time(), error=(
                f"manifest.json in {out_dir} could not be read -- it is damaged "
                f"or was cut short ({exc}). If the run was interrupted, "
                f"\"rebuild its list\" in the case list puts it back."))
        except OSError as exc:
            LOG.warning("opening %s failed: %s", out_dir, exc)
            _opening(job_id, ready=True, finished=time.time(),
                     error=f"the case folder could not be read: {exc}")
        except Exception as exc:  # noqa: BLE001 - said to the page, not lost
            LOG.exception("opening %s failed", out_dir)
            _opening(job_id, ready=True, finished=time.time(),
                     error=f"{type(exc).__name__}: {exc}")
    threading.Thread(target=work, daemon=True, name="open-case").start()


# A job's files by path and by SHA-256, for requests that need one file.
# /api/frames, /api/preview and every grading's stash sync walked the whole
# list -- 220,000 entries -- for one, holding the job lock while they did.
# A job's list is replaced, never edited in place, so an index made for one
# list object stays right until the list is replaced.
_INDEXES: dict = {}
_INDEXES_LOCK = threading.Lock()


def _entries_changed(job_id: str) -> None:
    """Say that a job's entries were changed in place. Call with JOBS_LOCK
    held, after the change.

    Everything kept about a job's files -- the gallery's filtered pages and
    counts (galleryquery.CACHE), the facet tables, _job_index -- is kept
    against the list object, because a list is replaced, never edited. A
    similarity run, a hash store check and a screening edit the entries of
    the same list instead. Until v2026.11.332 their write to case.db moved
    the decisions' version and the counts were made again; since the counts
    are adjusted for the decisions that changed, and those runs change none,
    the gallery counted "0 groups" after a run had found two
    (tests/test_gallery_after_inplace.py). A new list of the same entries
    tells every one of them at once.
    """
    job = JOBS.get(job_id)
    if job is not None and isinstance(job.get("files"), list):
        job["files"] = list(job["files"])


def _job_index(job_id: str, key: str = "rel_path") -> dict:
    with JOBS_LOCK:
        rows = (JOBS.get(job_id) or {}).get("files") or []
    with _INDEXES_LOCK:
        held = _INDEXES.get((job_id, key))
        if held is not None and held[0] is rows:
            return held[1]
    index = {}
    for row in rows:
        index.setdefault(row.get(key), row)
    with _INDEXES_LOCK:
        _INDEXES[(job_id, key)] = (rows, index)
        if len(_INDEXES) > 16:
            _INDEXES.pop(next(iter(_INDEXES)))
    return index


def _job_record(job_id: str, rel_path: str):
    return _job_index(job_id, "rel_path").get(rel_path)


def _evidence_name(path: str) -> str:
    """The name a stored file had on the evidence, from the open case it is
    in, or "". Asked by the texture decoder (textures.evidence_name): an
    iPhone snapshot's @2x scale decides how its blocks are laid out, and the
    stored name has lost the "@".
    """
    full = os.path.abspath(path)
    with JOBS_LOCK:
        jobs = [(jid, j.get("out_dir")) for jid, j in JOBS.items() if j.get("out_dir")]
    for jid, out_dir in jobs:
        root = os.path.abspath(out_dir)
        try:
            inside = os.path.commonpath([root, full]) == root and full != root
        except ValueError:                 # another drive, on Windows
            inside = False
        if not inside:
            continue
        # Recorded with the separator of the system the run was made on.
        # Asked for with "/" alone, no file was ever found on Windows.
        rel = os.path.relpath(full, root)
        record = _job_record(jid, rel) or _job_record(jid, rel.replace(os.sep, "/"))
        if record and record.get("source_path"):
            return record["source_path"]
    return ""


textures.evidence_name = _evidence_name


# Display copies being made (/api/playable), by the copy's path. Made inside
# the request until v2026.11.332, which held one of the browser's six
# connections and a server thread for the whole transcode -- minutes for a
# long clip on a processor -- the stall the frame queue was built to remove.
PLAYABLE: dict = {}
PLAYABLE_LOCK = threading.Lock()


def _playable_state(full: str, out_dir: str, digest: str) -> dict:
    """{state: ready|making|failed, ...}, starting the copy if nothing is."""
    from fme.engines import gpu_video
    target = gpu_video.playable_path(out_dir, digest)
    if os.path.isfile(target) and os.path.getsize(target):
        with PLAYABLE_LOCK:
            done = PLAYABLE.pop(target, None) or {}
        return {"state": "ready", "how": done.get("how", "kept")}
    with PLAYABLE_LOCK:
        held = PLAYABLE.get(target)
        if held and held["state"] == "failed":
            # Said once, then forgotten: a Settings change may make it work.
            PLAYABLE.pop(target, None)
            return dict(held)
        if held:
            return dict(held)
        PLAYABLE[target] = {"state": "making", "started": time.time()}

    def make():
        made = gpu_video.make_playable(full, out_dir, digest)
        with PLAYABLE_LOCK:
            PLAYABLE[target] = ({"state": "ready", "how": made.get("how", "kept")}
                                if made.get("ok") else
                                {"state": "failed", "error": made.get("error", "")})
    threading.Thread(target=make, daemon=True, name="playable").start()
    return {"state": "making"}



def _store_scan(job: dict, data: dict) -> dict:
    """Check a finished run against everything in the store, and the
    examiner's stash: the matches kept with the case and applied to the files
    nobody has graded. Raises OSError, sqlite3.Error or ValueError when the
    store cannot be read. Run on a thread for the page (STORE_SCANS), since a
    case of 200,000 files is minutes against a shared store, and a request
    held that long left the examiner with a button reading "Checking..." and
    no word of when it ended (v2026.11.334)."""
    manifest = os.path.join(job["out_dir"], "manifest.json")
    if not os.path.isfile(manifest):
        raise FileNotFoundError("That job has no manifest")
    store = _store()
    result = store.scan_manifest(manifest)
    return _apply_store_result(job, data, result)


def _apply_store_result(job: dict, data: dict, result: dict, csv: bool = True,
                        only=None) -> dict:
    """What a store check found, kept with the case and applied: the whole
    case's (`_store_scan`, at the end of a run or from the button), or one
    batch's while the run is still going (`_LiveStoreCheck`, `only` naming
    the batch's files and no CSV until the end)."""
    # The examiner's own stash, checked in the same pass. It holds what
    # they decided in earlier cases, which is the whole reason it exists:
    # filling it as they work and never consulting it means grading the
    # same file twice. Where it disagrees with the shared store the
    # disagreement is reported and neither category is applied.
    stash_found, stash_clash = {}, []
    if (data.get("use_stash", True)
            and settings.load().get("stash_on", "1") != "0"):
        try:
            from fme.review import stash as _stash

            store_said = {}
            for row in result["rows"]:
                digest = (row.get("record") or {}).get("sha256", "")
                for match in row.get("matches") or []:
                    if match.get("category") is not None:
                        store_said[digest] = dict(
                            match, region=match.get("region") or "US")
                        break
            checked = _stash.check(
                [{"sha256": (row.get("record") or {}).get("sha256", ""),
                  "md5": (row.get("record") or {}).get("md5", "")}
                 for row in result["rows"]],
                settings.load().get("stash_path", ""), store_said)
            stash_found = {row["sha256"]: row for row in checked["matched"]
                           if row.get("sha256")}
            stash_clash = checked["disagreements"]
        except Exception as exc:  # noqa: BLE001
            LOG.warning("the stash could not be checked: %s", exc)

    csv_path = os.path.join(job["out_dir"], "hash_store_matches.csv")
    if csv:
        hashsets.write_csv(
            {"rows": [{"record": r["record"],
                       "matches": [{"set": m["source"], "kind": m["kind"],
                                    "note": m["note"] or "",
                                    "record": m.get("record") or {}}
                                   for m in r["matches"]]}
                      for r in result["rows"]]}, csv_path)

    lookup = {}
    for row in result["rows"]:
        digest = row["record"].get("sha256")
        if digest and row["matches"]:
            lookup.setdefault(digest, [
                {"set": m["source"], "kind": m["kind"],
                 # Carried so a set that asserts a category can be acted on,
                 # not only displayed.
                 "category": m.get("category"),
                 "note": " · ".join(x for x in (
                     m["note"] or (f"category {m['category']}"
                                   if m["category"] is not None else ""),
                     f"matched on {m['matched_on']}") if x),
                 # Everything the set recorded about this file, so a match
                 # can be acted on rather than only noticed.
                 "record": m.get("record") or {},
                 # The scheme the store's bare codes are in. Dropped here
                 # before v2026.11.318, so every store match read as US.
                 # A server from before regions sends none: a US store.
                 "region": m.get("region") or "US",
                 "via": "store"}
                for m in row["matches"]])

    # The examiner's own earlier decisions, alongside the unit's. Added
    # here so one file carries both and each says which it came from -- a
    # match with no source is how somebody comes to rely on a category
    # nobody chose.
    for digest, entry in stash_found.items():
        if not digest:
            continue
        lookup.setdefault(digest, []).append({
            "set": "your stash", "kind": "stash",
            "category": entry.get("category"),
            "note": "you graded this in an earlier case",
            # None for a row from before v2026.11.318: never applied.
            "region": entry.get("region"),
            "record": {}, "via": "stash"})

    case = _case_for(data.get("job", ""))
    if case is not None:
        # Same as the per-session sets: a match made now should still be
        # there tomorrow, and in a report written next week. Merged by
        # origin: this replaces the store's and the stash's earlier matches
        # and keeps the session sets'. A dict update replaced each file's
        # whole list, session matches included.
        case.merge_derived("hash_matches", lambda saved: hashsets.merge_matches(
            saved, lookup, {"store", "stash"}, only=only))

    with JOBS_LOCK:
        merged = hashsets.merge_matches(
            JOBS[data["job"]].get("hash_matches") or {}, lookup,
            {"store", "stash"}, only=only)
        JOBS[data["job"]]["hash_matches"] = merged
        for entry in JOBS[data["job"]]["files"]:
            entry["hash_sets"] = merged.get(entry.get("sha256"), [])
        _entries_changed(data["job"])
    # A file the stash and the store grade differently is reported as a
    # disagreement "neither has been applied" -- and was then auto-graded
    # anyway, by whichever code sorted first.
    applied = _apply_hash_categories(
        data["job"], lookup, hold=[c.get("sha256", "") for c in stash_clash]) \
        if data.get("autocategorize", True) else {"categorized": 0}
    described = _describe_from_store(case, lookup) \
        if case is not None and data.get("autocategorize", True) else 0
    return ({"ok": True, "csv": csv_path, "checked": result["checked"],
                    "locations": result.get("locations", result["checked"]),
                    "matched": result["matched"],
                    "unmatched": result["unmatched"],
                    "by_source": result["by_source"], "applied": applied,
                    # Files with any match, the store's or the stash's, once.
                    "matched_files": len(lookup),
                    "described": described,
                    "your_stash": len(stash_found),
                    "stash_disagreements": stash_clash})


def _describe_from_store(case, lookup: dict) -> int:
    """Fill in the note of a file the store describes, where it has none.

    A case contributed to the store takes its notes with it as descriptions
    (hashstore.described); a later case meeting the same file starts with
    what was written about it, and says whose words they are. A note the
    examiner has written here is never replaced.
    """
    described = {d: m for d, m in lookup.items()
                 if any(x.get("via") == "store" and x.get("kind") == "case"
                        and (x.get("record") or {}).get("Description") for x in m)}
    if case is None or not described:
        return 0               # nothing to read the whole case's notes for
    try:
        decided = case.decisions()
    except sqlite3.Error:
        return 0
    wrote = 0
    for digest, matches in described.items():
        if (decided.get(digest) or {}).get("note"):
            continue
        for match in matches:
            text = str((match.get("record") or {}).get("Description") or "").strip()
            if match.get("via") == "store" and match.get("kind") == "case" and text:
                try:
                    if case.set_note_if_empty(
                            digest, f"{text}\n(described in {match.get('set')}, "
                                    f"from the hash store)"):
                        wrote += 1
                except sqlite3.Error:
                    pass
                break
    return wrote


def _store_if_set_up():
    """The store, if one has been set up -- never one made empty by asking.
    None when there is none, or it cannot be reached just now."""
    where = STORE_PATH
    if not where or (not remotestore.looks_remote(where) and not os.path.isfile(where)):
        return None
    try:
        return _store(create=False)
    except (OSError, sqlite3.Error, ValueError) as exc:
        LOG.warning("the hash store could not be opened: %s", exc)
        return None


def _store_result_for(store, records: list) -> dict:
    """These records looked up in the store at once, in the shape
    scan_manifest gives for a whole case: one row per record, its matches one
    per source, and which of its hashes each source matched on."""
    digests_of = []
    wanted = set()
    for rec in records:
        digests = sorted({(rec.get(k) or "").lower()
                          for k in ("md5", "sha1", "sha256")} - {""})
        digests_of.append(digests)
        wanted.update(digests)
    if not wanted:
        return {"rows": [], "checked": 0, "matched": 0, "unmatched": 0,
                "by_source": {}}
    if isinstance(store, remotestore.RemoteHashStore):
        hits = store.lookup(sorted(wanted))     # per digest already
    else:
        hits = store.lookup(sorted(wanted), per_digest=True)
    by_digest: dict = {}
    for hit in hits:
        by_digest.setdefault((hit.get("digest") or "").lower(), []).append(hit)
    rows, by_source, matched = [], {}, 0
    for rec, digests in zip(records, digests_of):
        per_source: dict = {}
        for digest in digests:
            for hit in by_digest.get(digest, []):
                entry = per_source.get(hit.get("source"))
                if entry is None:
                    entry = dict(hit)
                    entry["matched_on"] = str(hit.get("matched_on") or hit.get("algo") or "")
                    per_source[hit.get("source")] = entry
                else:
                    algos = set(entry["matched_on"].split(", ")) | {
                        str(hit.get("matched_on") or hit.get("algo") or "")}
                    entry["matched_on"] = ", ".join(sorted(a for a in algos if a))
        matches = list(per_source.values())
        if matches:
            matched += 1
            for m in matches:
                by_source[m.get("source")] = by_source.get(m.get("source"), 0) + 1
        rows.append({"record": rec, "matches": matches})
    return {"rows": rows, "checked": len(rows), "matched": matched,
            "unmatched": len(rows) - matched, "by_source": by_source}


class _LiveStoreCheck:
    """A run checked against the hash store while it is still going
    (v2026.11.336).

    The store was asked only once a run had finished, and only by the page:
    an examiner re-processing a phone whose pictures were all graded in an
    earlier case watched 129,230 files arrive as Uncategorized, and if the
    page was closed, reloaded or on another case when the run ended, nothing
    asked at all. Every few thousand files now, the new ones are looked up
    in the store (and the stash) and what they were graded as applied as
    they arrive -- set by a hash set, never over a grading made by hand --
    and the whole case is checked again by the server when the run ends.

    On its own thread: a shared store is a network call, and the extraction
    never waits for it.
    """

    BATCH = 5000
    # Seconds, for a run that trickles. FME_LIVE_STORE_EVERY shortens it so
    # a test's run -- seconds long -- is checked while it is still going, as
    # an examiner's always is; at 15 s it never was, and a hang there passed
    # every test here and failed on GitHub's slower runner (v2026.11.337).
    EVERY = float(os.environ.get("FME_LIVE_STORE_EVERY") or 15.0)

    def __init__(self, job_id: str):
        self.job_id = job_id
        self.pending: list = []
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.finished = threading.Event()
        self.ending = False
        self.counts = {"checked": 0, "matched": 0, "categorized": 0}
        self.thread = threading.Thread(target=self._work, daemon=True,
                                       name="store-live")
        self.thread.start()

    def add(self, records) -> None:
        records = [r for r in records if r.get("sha256") or r.get("md5")]
        if not records:
            return
        with self.lock:
            self.pending.extend(records)
            full = len(self.pending) >= self.BATCH
        if full:
            self.wake.set()

    def end(self, wait: float = 120.0) -> None:
        """What is left is checked, and the thread let go."""
        self.ending = True
        self.wake.set()
        self.finished.wait(wait)

    def _work(self) -> None:
        _lower_this_thread()
        try:
            while True:
                self.wake.wait(self.EVERY)
                self.wake.clear()
                with self.lock:
                    batch, self.pending = self.pending[:self.BATCH], self.pending[self.BATCH:]
                    more = bool(self.pending)
                if batch:
                    self._check(batch)
                if more:
                    self.wake.set()
                elif self.ending:
                    return
        finally:
            self.finished.set()

    def _check(self, records: list) -> None:
        with JOBS_LOCK:
            job = JOBS.get(self.job_id)
        if job is None:
            return
        store = _store_if_set_up()
        stash_on = settings.load().get("stash_on", "1") != "0"
        if store is None and not stash_on:
            return
        try:
            result = (_store_result_for(store, records) if store is not None else
                      {"rows": [{"record": r, "matches": []} for r in records],
                       "checked": len(records), "matched": 0,
                       "unmatched": len(records), "by_source": {}})
            answer = _apply_store_result(
                job, {"job": self.job_id}, result, csv=False,
                only={(r.get("sha256") or "").lower() for r in records})
        except Exception as exc:  # noqa: BLE001 - the run goes on; said in the log
            LOG.warning("checking new files against the hash store failed: %s", exc)
            return
        self.counts["checked"] += result["checked"]
        self.counts["matched"] += answer.get("matched_files", result["matched"])
        self.counts["categorized"] += (answer.get("applied") or {}).get("categorized", 0)
        with JOBS_LOCK:
            if self.job_id in JOBS:
                JOBS[self.job_id]["live_store"] = dict(self.counts)


# job id -> {"state": running|done|failed, "started", "finished", "result"
# or "error"}: the store checks running or finished on a thread.
STORE_SCANS: dict = {}
STORE_SCANS_LOCK = threading.Lock()


def _store_scan_in_background(job_id: str, job: dict, data: dict) -> dict:
    """Start the check on a thread, once per case at a time; what it is now.
    A check finished in the last two minutes is the answer, unless `again`:
    the server checks a run when it ends (v2026.11.336), and the page's own
    check after a run would otherwise do a large case's work twice."""
    with STORE_SCANS_LOCK:
        held = STORE_SCANS.get(job_id)
        if held and held["state"] == "running":
            return dict(held)
        if (held and held["state"] == "done" and not data.get("again")
                and time.time() - held.get("finished", 0) < 120):
            return dict(held)
        STORE_SCANS[job_id] = {"state": "running", "started": time.time()}

    def work():
        try:
            answer = {"state": "done", "result": _store_scan(job, data)}
        except (OSError, sqlite3.Error, ValueError) as exc:
            answer = {"state": "failed", "error": str(exc) or type(exc).__name__}
        except Exception as exc:  # noqa: BLE001 - said on the page, not lost on a thread
            LOG.exception("the store check failed")
            answer = {"state": "failed", "error": f"{type(exc).__name__}: {exc}"}
        with STORE_SCANS_LOCK:
            STORE_SCANS[job_id] = dict(STORE_SCANS.get(job_id) or {}, **answer,
                                       finished=time.time())
    threading.Thread(target=work, daemon=True, name="store-check").start()
    return {"state": "running"}

def _accel_status() -> dict:
    from fme.engines import accel
    return accel.status()


# Which files are not for grading -- containers, and recovered databases and
# property lists -- is decided in fme/review/setaside.py, for the gallery
# here and for the reports alike.
_media_holding_a_find = setaside.media_holding_a_find


def _file_entries(rows) -> list:
    """The gallery's entries for these manifest rows, all of one case."""
    rows = list(rows)
    shown_again = _media_holding_a_find(rows)
    return [_job_file_entry(f, shown_again) for f in rows]


def _job_file_entry(f: dict, shown_again=frozenset()) -> dict:
    return {
        "name": os.path.basename(f["out_path"]), "rel_path": f["out_path"],
        "ext": f["ext"], "category": f["category"], "engine": f["engine"],
        "size": f["size"], "size_human": media_core.human(f["size"]),
        "deleted": f["deleted"], "sha256": f["sha256"], "md5": f["md5"],
        "source": f["source_path"] or (f"offset {f['offset']}"
                                       if f["offset"] is not None else ""),
        "fs_type": f["fs_type"],
        # Whole, zone included. Cut to 19 characters, an NTFS time in UTC
        # could not be told from a FAT time on the device's clock, and the
        # year filters counted it in UTC: see galleryquery.year.
        "mtime": timeutil.stored(f, "mtime"),
        "previewable": f["ext"] in PREVIEWABLE,
        # Not drawable as-is, but renderable on request.
        "convertible": f["ext"] in CONVERTIBLE,
        # From the file's own metadata, so the gallery can filter on it
        "captured": timeutil.stored(f, "captured"),
        "latitude": f.get("latitude"), "longitude": f.get("longitude"),
        # Carried for the search box, which matches on all of these.
        "source_path": f.get("source_path", ""),
        "md5": f.get("md5", ""), "sha1": f.get("sha1", ""),
        "camera_make": f.get("camera_make", ""),
        "camera_model": f.get("camera_model", ""),
        "artist": f.get("artist", ""),
        "body_serial": f.get("body_serial", ""),
        "city": f.get("city", ""), "state": f.get("state", ""),
        "country": f.get("country", ""), "animated": bool(f.get("animated")),
        "atime": timeutil.stored(f, "atime"),
        "crtime": timeutil.stored(f, "crtime") or timeutil.stored(f, "ctime"),
        "body_serial_present": bool(f.get("body_serial")),
        # Other media came out of this file: it is in the manifest and the
        # reports, but it is not a picture, so the gallery leaves it out.
        "container": setaside.is_set_aside(f, shown_again),
        # What this tile stands for: identical copies found elsewhere, and
        # how many files look like it.
        "copies": int(f.get("instances") or 1),
        "similar_group": f.get("similar_group"),
        "similar_count": int(f.get("similar_count") or 0),
    }


def _vic_source_info(path: str) -> dict:
    """What the extraction screen shows for a Project VIC export.

    Refused when the file is a hash set with no media beside it -- a
    national Project VIC download, say: run as a case it would import
    nothing. That belongs on the Hashes tab.
    """
    path = os.path.abspath(path)
    beside = vic_import.media_alongside(path)
    if not beside["found"]:
        raise ValueError(
            "this is a Project VIC file, but none of the first "
            f"{beside['looked']} records has its media beside it. A hash set "
            "with no media is loaded on the Hashes tab; an export is opened "
            "here with the folder of files it was written with still next to it")
    header = vic_import.case_header(path)
    records = vic_import.count_records(path)
    size = os.path.getsize(path)
    app_name = header.get("SourceApplicationName") or "unknown program"
    return {
        "path": path, "ok": True, "kind": "projectvic",
        "container": f"Project VIC export ({app_name})",
        "size": size, "size_human": media_core.human(size), "segments": 1,
        "partition_scheme": None, "boot_preview": "", "warnings": [],
        "engine": "Project VIC import", "version": vic_import.__version__,
        "case_number": header.get("CaseNumber", ""),
        "source_application": app_name,
        "records": records,
        "volumes": [{
            "label": "Project VIC export", "offset": 0,
            "size_human": f"{records:,} records", "fs": "projectvic",
            "volume_label": os.path.basename(path),
            "description": (
                f"{records:,} media records. Each file is copied in and "
                f"checked against the hashes in its record; the category "
                f"the export gives is applied to files nobody has graded, "
                f"marked as the export's. Carving and file-system options "
                f"do not apply."),
        }],
    }


def _is_vic_source(path: str) -> bool:
    with ACTIVE_LOCK:
        info = ACTIVE.get("info") or {}
    return info.get("kind") == "projectvic" and \
        os.path.abspath(info.get("path") or "") == os.path.abspath(path)


@app.route("/api/use", methods=["POST"])
def api_use():
    """Accept an inspected image as the one to work on — the equivalent of
    opening a volume in the FAT32 tool. Re-inspects rather than trusting the
    client, so what gets accepted is what the server could actually read."""
    data = request.get_json(force=True) or {}
    path = (data.get("path") or "").strip()
    if not path:
        return error_response(ValueError("No image path provided"))
    if not SUPPORTS_INSPECT:
        if not os.path.exists(path):
            return error_response(FileNotFoundError(f"No such file: {path}"))
        with ACTIVE_LOCK:
            ACTIVE.update(path=os.path.abspath(path), info=None)
        return jsonify({"ok": True, "accepted": True, "info": None,
                        "path": os.path.abspath(path)})

    if os.path.isfile(path) and hashsets.looks_like_vics(path):
        # A Project VIC export -- Physical Analyzer's "Project VIC" export of
        # a processed phone, say -- is run as a case of its own (v2026.11.336).
        try:
            info = _vic_source_info(path)
        except (OSError, ValueError) as exc:
            return error_response(ValueError(f"Not accepted: {exc}"))
        with ACTIVE_LOCK:
            ACTIVE.update(path=info["path"], info=info)
        return jsonify({"ok": True, "accepted": True, "info": info,
                        "path": info["path"]})

    info = media_core.inspect_image(path)
    if not info["ok"]:
        reason = info["warnings"][0] if info["warnings"] else "image could not be opened"
        return error_response(ValueError(f"Not accepted: {reason}"))
    with ACTIVE_LOCK:
        ACTIVE.update(path=info["path"], info=info)
    return jsonify({"ok": True, "accepted": True, "info": info, "path": info["path"]})


@app.route("/api/job/current")
def api_job_current():
    """The job this server is working on, or last worked on.

    Refreshing the page does not stop an extraction -- it runs in a thread
    here, not in the browser -- but the page used to lose the job id and look
    as though the run had been abandoned. This is how it finds its way back.
    """
    with JOBS_LOCK:
        job_id = LAST_JOB["id"]
        job = JOBS.get(job_id) if job_id else None
        if job is None:
            return jsonify({"ok": True, "job_id": None, "status": None})
        payload = {k: v for k, v in job.items() if not k.startswith("_")}
    payload.update(_pace_of(job_id, payload))
    held = payload.get("files") or []
    payload["files_known"] = len(held)
    if _paged(len(held)):
        payload["files"] = []
        payload["paged"] = True
    return jsonify({"ok": True, "job_id": job_id, **payload})


@app.route("/api/active")
def api_active():
    with ACTIVE_LOCK:
        return jsonify({"ok": True, "path": ACTIVE["path"], "info": ACTIVE["info"]})


@app.route("/api/release", methods=["POST"])
def api_release():
    """Let go of the image: the choice, and anything still holding it open.

    An examiner finishing a case wants the drive back. Clearing the label
    is not enough on Windows, where an open handle keeps a device busy and
    the program looks like it is still using an image it has finished with.
    """
    import gc

    # A run still reading the image holds it open, and nothing here can make
    # it stop: releasing used to clear the label and answer "the program is
    # no longer holding it" while an extraction went on reading the drive.
    # It also walked the job table closing each job's "reader" -- a key no
    # job has ever had, so it closed nothing and said so in a field nobody
    # read. The run's own reader is closed by run_extraction when it ends.
    with ACTIVE_LOCK:
        was = ACTIVE.get("path")
        busy = _running_job_for(was) if was else ""
        if busy:
            return error_response(RuntimeError(
                f"An extraction is still reading this image (job {busy}). "
                f"Cancel it, or let it finish, and the program lets go of "
                f"the image by itself."), status=409)
        ACTIVE.update(path=None, info=None)
    gc.collect()        # a reader nothing refers to any more is closed now

    return jsonify({"ok": True, "released": was or "",
                    "note": ("The program is no longer holding it. If the "
                             "drive still will not detach, something else "
                             "has it open -- Windows' own indexer and "
                             "antivirus both do this.")})


# --------------------------------------------------------------------------
# Custom carve signatures (same model as the FAT32 tool's Custom Signatures)
# --------------------------------------------------------------------------
def _build_signature(ext: str, header_hex: str, footer_hex: str, max_size: int):
    """Turn user hex into a signature object. Uses fat32_core's builder when
    it is importable so both tools validate input identically."""
    if fat32_core is not None:
        return fat32_core.signature_from_hex(ext, header_hex, footer_hex, max_size)

    ext = (ext or "").strip().lstrip(".").lower()
    if not ext:
        raise ValueError("File extension is required")
    header_hex = (header_hex or "").strip().replace(" ", "")
    if not header_hex:
        raise ValueError("Header bytes are required")
    try:
        header = bytes.fromhex(header_hex)
    except ValueError as exc:
        raise ValueError(f"Header is not valid hex: {exc}") from exc
    footer = None
    footer_hex = (footer_hex or "").strip().replace(" ", "")
    if footer_hex:
        try:
            footer = bytes.fromhex(footer_hex)
        except ValueError as exc:
            raise ValueError(f"Footer is not valid hex: {exc}") from exc
    if max_size <= 0:
        raise ValueError("Maximum size must be positive")
    return _LocalSignature(ext, header, footer, int(max_size))


class _LocalSignature:
    """Stand-in for fat32_core.FileSignature when running without it.
    media_core reads these attributes by name, so the shape is all that
    matters."""

    def __init__(self, ext, header, footer, max_size):
        self.ext, self.header, self.footer, self.max_size = ext, header, footer, max_size






def _printable(data: bytes) -> str:
    return "".join(chr(b) if 32 <= b < 127 else "." for b in data or b"")


def _common_prefix(items):
    if not items:
        return b""
    out = bytearray()
    for i in range(min(len(x) for x in items)):
        byte = items[0][i]
        if all(x[i] == byte for x in items):
            out.append(byte)
        else:
            break
    return bytes(out)


def _common_suffix(items):
    if not items:
        return b""
    out = bytearray()
    for i in range(1, min(len(x) for x in items) + 1):
        byte = items[0][-i]
        if all(x[-i] == byte for x in items):
            out.insert(0, byte)
        else:
            break
    return bytes(out)


@app.route("/api/sources")
def api_sources():
    """Mounted volumes and raw devices on this machine, so a USB stick can be
    picked from a list instead of typed as a path."""
    try:
        sources = mount_detect.list_attached_sources()
    except Exception as exc:  # noqa: BLE001 - platform quirks are not fatal
        return jsonify({"ok": True, "sources": [], "error": str(exc)})
    for src in sources:
        size = src.get("size")
        src["size_human"] = media_core.human(size) if size else ""
    return jsonify({"ok": True, "sources": sources,
                    "elevated": _is_elevated()})


def _is_elevated() -> bool:
    """Raw device reads need root or Administrator; say so before the read
    fails with a bare permission error."""
    try:
        if os.name == "nt":
            import ctypes
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        return os.geteuid() == 0
    except Exception:  # noqa: BLE001
        return False



def _drive_roots() -> list:
    """Every place worth starting a browse from.

    On Windows that is the drive letters; anywhere else it is the filesystem
    root, the home directory, and the usual mount points. Without this the
    picker could only reach the drive the program happens to be running
    from, because the parent of a drive root is itself.
    """
    roots = []
    if os.name == "nt":
        import string
        for letter in string.ascii_uppercase:
            path = f"{letter}:\\"
            if os.path.exists(path):
                label = path
                try:
                    usage = shutil.disk_usage(path)
                    label = f"{path}  ({media_core.human(usage.free)} free)"
                except OSError:
                    pass          # empty optical drive, disconnected share
                roots.append({"name": label, "path": path})
        return roots

    roots.append({"name": "/", "path": "/"})
    home = os.path.expanduser("~")
    if home and os.path.isdir(home):
        roots.append({"name": home, "path": home})
    for mount_base in ("/media", "/mnt", "/Volumes", "/run/media"):
        if not os.path.isdir(mount_base):
            continue
        try:
            for name in sorted(os.listdir(mount_base))[:12]:
                full = os.path.join(mount_base, name)
                if os.path.isdir(full):
                    roots.append({"name": full, "path": full})
        except OSError:
            continue
    return roots


def _parent_of(path: str):
    """The folder above this one.

    Returns "" at a drive root, meaning "the list of drives" rather than
    "nowhere" -- that distinction is what lets the picker leave the drive it
    started on. None means there really is nothing above.
    """
    absolute = os.path.abspath(path)
    # Not stripped of its last separator first: that made "C:\\" into "C:",
    # which is the folder the program runs in, not the list of drives.
    parent = os.path.dirname(absolute)
    if parent and parent != absolute:
        return parent
    if os.name == "nt":
        return ""          # at a drive root: go up to the drive list
    return None            # at "/": nothing above it


@app.route("/api/browse")
def api_browse():
    """Directory listing for the file picker, on the machine running this."""
    path = request.args.get("path", "").strip()
    roots = _drive_roots()

    if not path:
        if os.name == "nt":
            return jsonify({"ok": True, "path": "", "parent": None,
                            "roots": roots, "at_drive_list": True,
                            "entries": [{"name": r["name"], "path": r["path"],
                                         "is_dir": True, "size_human": None,
                                         "likely_image": False}
                                        for r in roots]})
        path = os.path.expanduser("~") or "/"

    if not os.path.isdir(path):
        return error_response(NotADirectoryError(f"Not a directory: {path}"))
    try:
        names = os.listdir(path)
    except OSError as exc:
        return error_response(exc, status=403)

    entries = []
    for name in names:
        if name.startswith("."):
            continue
        full = os.path.join(path, name)
        try:
            is_dir = os.path.isdir(full)
            size = None if is_dir else os.path.getsize(full)
        except OSError:
            continue
        entries.append({
            "name": name, "path": full, "is_dir": is_dir,
            "size_human": None if size is None else media_core.human(size),
            "likely_image": (not is_dir)
                            and os.path.splitext(name)[1].lower() in IMAGE_EXTENSIONS,
        })
    entries.sort(key=lambda e: (not e["is_dir"], e["name"].lower()))

    return jsonify({"ok": True, "path": os.path.abspath(path),
                    "parent": _parent_of(path), "roots": roots,
                    "at_drive_list": False, "entries": entries,
                    "media_files": sum(1 for e in entries
                                       if not e["is_dir"]
                                       and os.path.splitext(e["name"])[1].lower()
                                       .lstrip(".") in (media_core.IMAGE_EXTS
                                                        | media_core.VIDEO_EXTS))})


# Names Windows will not take for a folder, whatever the machine running this:
# a case folder made here is often copied to a Windows machine later.
_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL",
                   *(f"COM{n}" for n in range(1, 10)), *(f"LPT{n}" for n in range(1, 10))}
_BAD_NAME_CHARACTERS = set('<>:"/\\|?*') | {chr(n) for n in range(32)}


def _folder_name_problem(name: str) -> str:
    """Why this cannot be a folder's name, or "" when it can."""
    if not name:
        return "Type a name for the new folder."
    if name in (".", ".."):
        return "That name means a folder that is already there."
    bad = sorted({c for c in name if c in _BAD_NAME_CHARACTERS})
    if bad:
        shown = " ".join(dict.fromkeys(c if c.isprintable() else "a control character"
                                       for c in bad))
        return f"A folder name cannot contain {shown}."
    if name[-1] in ". ":
        return "A folder name cannot end with a period or a space."
    if name.split(".")[0].upper() in _RESERVED_NAMES:
        return f"Windows reserves the name {name.split('.')[0]}; choose another."
    if len(name) > 200:
        return "That name is too long."
    return ""


@app.route("/api/browse/mkdir", methods=["POST"])
def api_browse_mkdir():
    """Make a folder inside the one the picker is showing (v2026.11.335):
    choosing a results folder used to mean leaving the program to make one.
    One new folder, by name, in a folder that exists -- never a path, never
    a chain of folders, never one that is already there."""
    data = request.get_json(force=True) or {}
    parent = (data.get("parent") or "").strip()
    name = (data.get("name") or "").strip()
    if not parent or not os.path.isdir(parent):
        return error_response(NotADirectoryError(
            "Open the folder the new one should go in first."))
    problem = _folder_name_problem(name)
    if problem:
        return error_response(ValueError(problem))
    full = os.path.join(os.path.abspath(parent), name)
    if os.path.lexists(full):
        return error_response(FileExistsError(
            f"There is already something called {name} in that folder."))
    try:
        os.mkdir(full)
    except OSError as exc:
        return error_response(exc, status=403)
    LOG.info("made folder %s", full)
    return jsonify({"ok": True, "path": full})


def _running_job_for(path: str, locked: bool = False, ignore: str = ""):
    """The id of a job still running on this image, if there is one."""
    wanted = os.path.abspath(path or "")

    def find():
        for job_id, job in JOBS.items():
            if job_id != ignore and job.get("status") == "running" and \
                    os.path.abspath(job.get("path") or "") == wanted:
                return job_id
        return ""

    if locked:
        return find()
    with JOBS_LOCK:
        return find()


@app.route("/api/start", methods=["POST"])
def api_start():
    data = request.get_json(force=True) or {}
    with ACTIVE_LOCK:
        active = ACTIVE["path"]
    path = (data.get("path") or "").strip() or (active or "")
    if not path:
        return error_response(ValueError(
            "No image accepted yet — load an image and press Use This Image."))
    if active and os.path.abspath(path) != active:
        return error_response(ValueError(
            f"That is not the accepted image. Currently in use: {active}. "
            f"Press Change to switch."))
    if not active:
        return error_response(ValueError(
            "Load the image and press Use This Image before extracting."))
    if not os.path.exists(path):
        return error_response(FileNotFoundError(f"No such file: {path}"))
    return _start_run(data, path)


def _start_run(data: dict, path: str, resume_dir: str = ""):
    """Start a run of `path` from a Start request's fields. With
    `resume_dir`, carry on the interrupted run in that case folder instead
    of starting a new case (the case list's Resume, v2026.12.349)."""
    # Encrypted volumes: passwords and key-file paths for this run only. Held
    # by the run's own thread and nowhere else -- not in JOBS, which the page
    # reads back, and not in anything remembered for the next run.
    from fme.engines import unlock
    passwords = data.get("passwords") or []
    if isinstance(passwords, str):
        passwords = passwords.splitlines()
    key_files = [k for k in (str(x).strip() for x in data.get("key_files") or []) if k]
    for key_file in key_files:
        if not os.path.isfile(key_file):
            return error_response(FileNotFoundError(f"Key file not found: {key_file}"))
    credentials = unlock.Credentials(passwords, key_files)
    try:
        unlock.require(credentials)
    except unlock.UnlockUnavailable as exc:
        return error_response(exc)
    data.pop("passwords", None)

    options = {"resume": True} if resume_dir else {}
    if resume_dir:
        # The rest of what the run was started with (the size limits, a
        # RAID set's members), as the note kept it.
        supported = getattr(media_core, "DEFAULT_OPTIONS", {})
        for key, value in (data.get("_resume_options") or {}).items():
            if key in supported and key not in ("resume", "overwrite"):
                options[key] = value
    mode = data.get("mode", "both")
    if mode not in ("both", "fs", "carve"):
        return error_response(ValueError("mode must be both, fs or carve"))
    options["mode"] = mode
    for key in ("images_only", "videos_only", "no_deleted", "include_system",
                "no_dedupe"):
        if key in data:
            options[key] = bool(data[key])
    case_number = (data.get("case_number") or "").strip()
    examiner_name = (data.get("examiner") or "").strip()
    if case_number:
        supported = getattr(media_core, "DEFAULT_OPTIONS", {})
        if data.get("auto_vic", True) and "vic_case" in supported:
            options["vic_case"] = case_number
            options["vic_evidence"] = (data.get("evidence") or "").strip()
        if data.get("auto_lava", True) and "lava_case" in supported:
            options["lava_case"] = case_number
            options["lava_examiner"] = (data.get("examiner") or "").strip()

    for key in ("carve_files", "scan_inside", "artifacts"):
        if key in data and key in getattr(media_core, "DEFAULT_OPTIONS", {}):
            options[key] = bool(data[key])
    for key in ("databases", "db_freespace", "hash_source", "find_members"):
        if key in data and key in getattr(media_core, "DEFAULT_OPTIONS", {}):
            options[key] = bool(data[key])
    if data.get("workers") is not None:
        workers = data["workers"]
        if workers == "auto":
            # Left to the run, which looks at the disk the evidence is on as
            # well as the cores: a spinning drive gets fewer (v2026.12.348).
            options["workers"] = "auto"
        else:
            try:
                options["workers"] = max(1, int(workers))
            except (TypeError, ValueError):
                return error_response(ValueError("workers must be a number or 'auto'"))
        if "workers" not in getattr(media_core, "DEFAULT_OPTIONS", {}):
            options.pop("workers")  # older core: run single-process
    if data.get("align"):
        try:
            options["align"] = max(1, int(data["align"]))
        except (TypeError, ValueError):
            return error_response(ValueError("align must be an integer"))

    with SIG_LOCK:
        stored = list(CUSTOM_SIGNATURES)
    extra_signatures = []
    for raw in stored + list(data.get("custom_signatures") or []):
        try:
            extra_signatures.append(_build_signature(
                raw.get("ext", ""), raw.get("header_hex", ""),
                raw.get("footer_hex", ""),
                int(raw.get("max_size") or 64 * 1024 * 1024)))
        except (ValueError, TypeError) as exc:
            return error_response(ValueError(f"Custom signature: {exc}"))

    # One run per image at a time. A second Start -- a double click is
    # enough -- began a second extraction of the same image into a second
    # case, and the first to finish released the image while the other was
    # still reading it. Checked here, before anything changes, and again
    # where the job is recorded, under the lock, so two requests at the same
    # moment cannot both pass.
    busy = _running_job_for(path)
    if busy:
        return error_response(RuntimeError(
            f"This image is already being extracted (job {busy}). Wait for "
            f"it to finish, or cancel it, before starting another."), status=409)

    # This job's folder is decided here, from this request, and held in a
    # local. It was taken from the module-wide OUT_ROOT after this request
    # had rebound it, so two Starts at once with different folders could
    # each put its case in the other's -- and a Start refused below as busy
    # had already moved every later job's folder.
    root = "" if resume_dir else (data.get("output_root") or "").strip()
    try:
        job_root = (os.path.dirname(resume_dir) if resume_dir else
                    checked_output_root(root) if root else checked_output_root(OUT_ROOT))
    except (OSError, PermissionError) as exc:
        return error_response(exc)

    job_id = uuid.uuid4().hex
    out_dir = resume_dir or os.path.join(job_root, job_id)
    cancel = threading.Event()
    vic_source = _is_vic_source(path)
    if vic_source and not case_number:
        with ACTIVE_LOCK:
            case_number = (ACTIVE.get("info") or {}).get("case_number", "") or ""

    # Taken with the image lock held, in the order /api/release takes them:
    # the accepted image was read at the top of this request and the lock let
    # go, so a release could land in between -- it found no running job,
    # told the examiner the image was let go, and this run then started on it.
    with ACTIVE_LOCK, JOBS_LOCK:
        if not resume_dir and (not ACTIVE["path"] or
                               os.path.abspath(ACTIVE["path"]) != os.path.abspath(path)):
            return error_response(ValueError(
                "The image was released before the run could start. Load it "
                "and press Use This Image again."), status=409)
        busy = _running_job_for(path, locked=True)
        if busy:
            return error_response(RuntimeError(
                f"This image is already being extracted (job {busy})."),
                status=409)
        if resume_dir:
            # One writer in a case folder at a time: two resumes, a resume
            # beside a run still going, or one beside a reprocess, would
            # write one case twice.
            busy_now = folder_busy(resume_dir)
            if busy_now:
                return error_response(RuntimeError(f"Not now: {busy_now}."),
                                      status=409)
        if root:
            # Remembered for the next job only once this one is accepted.
            _remember_output_root(job_root)
        JOBS[job_id] = {"status": "running", "done": 0, "total": 0,
                        "examiner": examiner_name, "case_number": case_number,
                        "recovered": 0, "phase": "starting", "files": [],
                        "summary": None, "error": None, "path": path,
                        "out_dir": out_dir, "_cancel": cancel,
                        # How fast, and how long left: worked out when the
                        # page asks, so a phase that has gone quiet slows on
                        # screen instead of freezing (v2026.12.348).
                        "_pace": Pace()}

    def run():
        # Files are read back from the manifest as the run writes it, so the
        # gallery fills during a run instead of staying empty until the end.
        # On a large exhibit that is the difference between watching a run
        # work and wondering whether it has hung.
        live = {"at": 0.0}
        with JOBS_LOCK:
            pace = JOBS[job_id]["_pace"]
        tail = _ManifestTail(os.path.join(out_dir, "manifest.csv"))
        # Checked against the hash store as files arrive, when there is a
        # store or a stash to ask (v2026.11.336).
        checker = (_LiveStoreCheck(job_id)
                   if (_store_if_set_up() is not None
                       or settings.load().get("stash_on", "1") != "0") else None)

        def refresh_files():
            # Only the rows written since the last look. Re-reading the whole
            # manifest every few seconds, as this once did, ran on the
            # extraction thread and cost more with every file found: measured
            # at 0.5 s a refresh with 25,000 files and 3.0 s with 200,000 --
            # 43% of a large run spent re-reading what it had already shown.
            before = tail.pos
            fresh = tail.read_new()
            if not fresh and not tail.restarted:
                return
            records = [rec for rec in map(_live_row, fresh) if rec is not None]
            entries = _file_entries(records)
            # Details reads the same rows. Parsed here already, they are handed
            # over rather than parsed again on the first click -- 7 s at
            # 200,000 rows, with the GIL held.
            _feed_case_records(out_dir, tail, before, records)
            with JOBS_LOCK:
                before = [] if tail.restarted else JOBS[job_id].get("files", [])
                JOBS[job_id]["files"] = before + entries
            if checker is not None:
                checker.add(records)

        def progress(done, total, recovered, phase, stats=None):
            pace.feed(done, total, phase)
            with JOBS_LOCK:
                JOBS[job_id].update(done=done, total=total,
                                    recovered=recovered, phase=phase)
                if stats and stats.get("speed_notes"):
                    JOBS[job_id]["notes"] = list(stats["speed_notes"])
                # What the run has actually done so far, so a long run can
                # be watched rather than guessed at.
                if stats:
                    JOBS[job_id]["counts"] = media_core.live_counts(stats)
            # Re-reading a growing manifest is cheap but not free, so at most
            # once every few seconds. FME_LIVE_REFRESH shortens it for a
            # test whose whole run is seconds long: at 4 s, GitHub's runner
            # carved the live-gallery test's image in one interval and the
            # page saw nothing until the end (v2026.11.338).
            now = time.time()
            if now - live["at"] >= LIVE_REFRESH_SECONDS:
                live["at"] = now
                refresh_files()

        try:
            vic_categories = None
            if vic_source:
                summary, files, vic_categories = _import_vic_case(
                    job_id, path, out_dir, progress=progress, cancel=cancel.is_set)
            else:
                kwargs = dict(progress_cb=progress, **options)
                if SUPPORTS_CANCEL:
                    kwargs["cancel_cb"] = cancel.is_set
                if SUPPORTS_CUSTOM_SIGS and extra_signatures:
                    kwargs["extra_signatures"] = extra_signatures
                if credentials:
                    kwargs["credentials"] = credentials
                summary = media_core.run_extraction(path, out_dir, **kwargs)
                files = summary.pop("files", [])
                try:
                    _registry().refresh(out_dir)
                except (OSError, sqlite3.Error):
                    pass
            if vic_categories:
                # The export's own grades, before the store is asked -- they
                # were made on these very files -- and before the run is
                # called done, so a page loading the case then sees them.
                _categorize_from_vic(job_id, summary, vic_categories)
            _print_finished(summary, files)
            with JOBS_LOCK:
                JOBS[job_id].update(
                    status="canceled" if (summary.get("canceled")
                                         or summary.get("cancelled")) else "done",
                    phase="finished", summary=summary, recovered=len(files),
                    files=_file_entries(files))
            # The run is over, so let go of the source. An examiner who has
            # finished with an image wants the drive back, and a program
            # that holds it until it closes is one they have to close.
            #
            # Only if the accepted image is still this one. The examiner can
            # accept another image while a run goes on; clearing regardless
            # threw that choice away, and the next Start said no image had
            # been accepted.
            with ACTIVE_LOCK:
                still_ours = (ACTIVE["path"] or "") and \
                    os.path.abspath(ACTIVE["path"]) == os.path.abspath(path)
                if still_ours and not _running_job_for(path, ignore=job_id):
                    ACTIVE.update(path=None, info=None)

            # And make the gallery tiles now, while nobody is waiting.
            threading.Thread(target=_prefill_thumbs, args=(job_id,),
                             daemon=True).start()
            # The whole case checked against the store by the server, now the
            # manifest is whole -- whether or not a page is there to ask.
            # The page's own check after a run joins this one.
            if checker is not None:
                checker.end()
            if _store_if_set_up() is not None and not summary.get("canceled") \
                    and not summary.get("cancelled"):
                with JOBS_LOCK:
                    finished = JOBS.get(job_id)
                if finished is not None:
                    _store_scan_in_background(job_id, finished, {"job": job_id})
        except Exception as exc:  # noqa: BLE001 - surfaced in the UI
            with JOBS_LOCK:
                JOBS[job_id].update(status="error", error=str(exc))
            traceback.print_exc()
            if checker is not None:
                checker.end(wait=0)

    try:
        # Record the case as soon as it starts, so a run that is cancelled or
        # crashes still appears in the list with whatever it produced.
        _registry().register(out_dir, case_number=case_number,
                             evidence=(data.get("evidence") or "").strip(),
                             examiner=examiner_name, source=path)
    except (OSError, sqlite3.Error):
        pass        # the list is a convenience; never fail a run over it

    with JOBS_LOCK:
        LAST_JOB["id"] = job_id   # so a page reload can rejoin this run
    threading.Thread(target=run, daemon=True).start()
    return jsonify({"ok": True, "job_id": job_id})


PREVIEWABLE = {"jpg", "jpeg", "png", "gif", "webp", "bmp", "ico", "avif",
               "mp4", "webm", "mov", "ogv"}


def evidence_match(out_dir: str, path: str) -> str:
    """How *path* was shown to be the evidence the case in *out_dir* was
    made from; ValueError, with the reason, when it is not.

    By the hashes the acquisition stored inside the image when the case
    recorded them (an E01 does), otherwise by size. The media is not read
    and hashed again: that is hours, for a path shown in a list.
    """
    from fme.engines import evidence_hash, image_readers
    try:
        with open(os.path.join(out_dir, "manifest.json"), encoding="utf-8") as fh:
            summary = json.load(fh).get("summary") or {}
    except (OSError, ValueError):
        raise ValueError("This case has no list of its files to check the "
                         "evidence against.") from None
    if not os.path.exists(path):
        raise ValueError(f"No such file or folder: {path}")
    if os.path.isdir(path):
        if summary.get("mode") != "folder":
            raise ValueError("This case was made from an image file, and "
                             "that is a folder.")
        return "a folder; what is in it was not compared"
    size, stored = os.path.getsize(path), {}
    try:
        reader = image_readers.open_image(path)
        try:
            size = reader.size
            stored = evidence_hash.stored_hashes(reader, path)
        finally:
            reader.close()
    except Exception:  # noqa: BLE001 - not an image (a package): its size as a file
        pass
    recorded = (summary.get("evidence") or {}).get("stored") or {}
    shared = sorted(set(recorded) & set(stored))
    if shared:
        differ = [a for a in shared if str(recorded[a]).lower() != stored[a]]
        if differ:
            raise ValueError(
                f"That is a different image: its stored {differ[0].upper()} is "
                f"{stored[differ[0]]}, and this case was made from one with "
                f"{str(recorded[differ[0]]).lower()}.")
        return ("the " + " and ".join(a.upper() for a in shared)
                + " stored in the image match the case's")
    wanted = summary.get("image_size")
    if wanted and int(wanted) not in (size, os.path.getsize(path)):
        raise ValueError(f"That is not the same evidence: it is {size:,} bytes, "
                         f"and this case was made from {int(wanted):,}.")
    return (f"the same size, {size:,} bytes; it stores no hash to compare, "
            f"and it was not hashed again")


def resume_mismatch(source: str, asked: dict, run: dict) -> str:
    """Why the engine would refuse to resume this note now, or ""."""
    opts = dict(media_core.DEFAULT_OPTIONS)
    opts.update({k: v for k, v in asked.items() if k in opts})
    with SIG_LOCK:
        stored = list(CUSTOM_SIGNATURES)
    signatures = []
    for raw in stored:
        try:
            signatures.append(_build_signature(
                raw.get("ext", ""), raw.get("header_hex", ""),
                raw.get("footer_hex", ""), int(raw.get("max_size") or 64 * 1024 * 1024)))
        except (ValueError, TypeError):
            continue
    now = media_core._run_identity(source, opts, signatures)
    changed = sorted(k for k in set(run) | set(now)
                     if k in run and run.get(k) != now.get(k))
    if not changed:
        return ""
    if changed == ["custom_signatures"]:
        return ("The custom carve signatures have changed since this run "
                "started. Put them back as they were (File → Custom "
                "Signatures) to resume it, or start a new case.")
    if "source_size" in changed:
        return (f"The evidence at {source} is not the size it was when this run "
                f"started, so it is not the same evidence. Resume needs the "
                f"same file.")
    return ("This run was started with different settings ("
            + ", ".join(changed) + "); it cannot be resumed with these.")


def _pace_of(job_id: str, job: dict) -> dict:
    """The running job's speed and estimate, as of now.

    Only for the phases that count bytes against a total: a walk with no
    total counts files, and a rate of files is not a read speed. Nothing
    for a job that is not running.
    """
    with JOBS_LOCK:
        pace = (JOBS.get(job_id) or {}).get("_pace")
    if pace is None or job.get("status") != "running":
        return {"rate": None, "eta": None}
    speed = pace.snapshot()
    if speed["phase"] != job.get("phase") or not speed["total"]:
        return {"rate": None, "eta": None}
    return {"rate": speed["rate"] if job.get("phase") in BYTE_PHASES else None,
            "eta": speed["eta"]}


_PHASE_WORDS = {"filesystem": "walk", "carve": "carve", "hash": "hashing",
                "counting": "listing files", "starting": "starting"}


def _short_advice(notes) -> str:
    """The speed advice, in a few words for a title bar."""
    words = []
    for note in notes or []:
        if "same hard drive" in note:
            words.append("case on the evidence drive")
        elif "spinning" in note:
            words.append("evidence on a spinning drive")
    return ", ".join(dict.fromkeys(words))


def status_title() -> str:
    """The window's title, from what the program is doing now (v2026.12.349).

    The status line is on the extraction view and the open progress on the
    case list; the title is on screen whatever view is open -- and in the
    task bar. One source for both the page's tab title and the window's.
    """
    base = f"Forensic Media Extractor {media_core.RELEASE}"
    with JOBS_LOCK:
        running = [(jid, dict(job)) for jid, job in JOBS.items()
                   if job.get("status") == "running"]
    parts = []
    for jid, job in running[:1]:
        phase = job.get("phase") or "running"
        bit = _PHASE_WORDS.get(phase, phase)
        if job.get("total"):
            bit += f" {_half_up(100 * min(job.get('done') or 0, job['total']) / job['total'])}%"
        speed = _pace_of(jid, job)
        if speed.get("eta") is not None:
            bit += f", about {_rough_duration(speed['eta'])} left"
        parts.append(bit)
        advice = _short_advice(job.get("notes"))
        if advice:
            parts.append("\u26a0 " + advice)
    if len(running) > 1:
        parts.append(f"{len(running)} runs")
    with SCREENING_LOCK:
        scans = [dict(s) for s in SCREENING.values() if s.get("running")]
    for scan in scans[:1]:
        bit = "screening"
        if scan.get("total"):
            bit += f" {_half_up(100 * scan['done'] / scan['total'])}%"
        eta = scan["_pace"].snapshot().get("eta") if scan.get("_pace") else None
        if eta is not None:
            bit += f", about {_rough_duration(eta)} left"
        parts.append(bit)
    with OPENING_LOCK:
        opening = [dict(v) for v in OPENING.values() if not v.get("ready")]
    for state in opening[:1]:
        step = state.get("detail") or state.get("stage") or "starting"
        waited = time.time() - (state.get("started") or time.time())
        parts.append(f"opening a case: {step.lower()}"
                     + (f" ({waited:.0f} s)" if waited > 20 else ""))
    return " \u00b7 ".join(parts + [base]) if parts else base


def _half_up(x: float) -> int:
    """Math.round, as the page rounds: Python's round() takes a half to the
    even number, so the title said "2 min" where the page said "3 min"."""
    return int(x + 0.5)


def _rough_duration(seconds: float) -> str:
    """As the page says it (app.js durationText)."""
    if seconds < 90:
        return "a minute"
    minutes = _half_up(seconds / 60)
    if minutes < 60:
        return f"{minutes} min"
    hours, rest = divmod(minutes, 60)
    if hours >= 48:
        return f"{_half_up(hours / 24)} days"
    if hours >= 10:
        return f"{_half_up(minutes / 60)} h"
    tens = _half_up(rest / 10) * 10
    if tens == 60:
        return f"{hours + 1} h"
    return f"{hours} h {tens} min" if tens else f"{hours} h"


def _lines_asked(value) -> int:
    try:
        return max(1, min(2000, int(value or 200)))
    except (TypeError, ValueError):
        return 200


SLOW_QUERY_LOG = os.path.join(STATE_DIR, "logs", "slow_queries.log")


def _start_sqlwatch() -> None:
    """The slow-statement threshold this machine remembers, and its log file."""
    from fme import sqlwatch
    kept = settings.load().get("slow_query_ms")
    if kept and not os.environ.get("FME_SLOW_QUERY_MS"):
        try:
            sqlwatch.set_threshold(kept)
        except (TypeError, ValueError):
            pass                         # a hand-edited setting: the default
    try:
        os.makedirs(os.path.dirname(SLOW_QUERY_LOG), exist_ok=True)
        sqlwatch.set_log(SLOW_QUERY_LOG)
    except OSError:
        pass                             # the console still has them


@app.route("/api/dbwatch")
def api_dbwatch():
    """Help → Database activity: every statement run against a SQLite file
    since the program started, how often, how long, and which were slow."""
    from fme import sqlwatch
    return jsonify({"ok": True, **sqlwatch.snapshot()})


@app.route("/api/dbwatch/reset", methods=["POST"])
def api_dbwatch_reset():
    from fme import sqlwatch
    sqlwatch.reset()
    return jsonify({"ok": True, **sqlwatch.snapshot()})


@app.route("/api/dbwatch/threshold", methods=["POST"])
def api_dbwatch_threshold():
    from fme import sqlwatch
    data = request.get_json(force=True) or {}
    try:
        sqlwatch.set_threshold(data.get("ms"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "The threshold is a number of "
                        "milliseconds between 1 and 600,000."}), 400
    settings.save({"slow_query_ms": str(int(round(sqlwatch.threshold() * 1000)))})
    return jsonify({"ok": True, **sqlwatch.snapshot()})


@app.route("/api/title")
def api_title():
    return jsonify({"ok": True, "title": status_title()})


@app.route("/api/diagnostics")
def api_diagnostics():
    """Help → Copy diagnostics: what the program is doing and the console's
    last lines, for the examiner to paste to whoever maintains it."""
    from fme.web import diagnostics
    jobs, opening = [], []
    with JOBS_LOCK:
        for jid, job in JOBS.items():
            if job.get("status") in ("running", "starting") or job.get("error"):
                jobs.append({"id": jid[:8], "status": job.get("status"),
                             "phase": job.get("phase"), "done": job.get("done"),
                             "total": job.get("total"), "path": job.get("path"),
                             "error": job.get("error") or ""})
    with OPENING_LOCK:
        for jid, state in OPENING.items():
            if not state.get("ready"):
                opening.append({"id": jid[:8], "stage": state.get("stage"),
                                "detail": state.get("detail", ""),
                                "for_s": round(time.time() - (state.get("started") or time.time())),
                                "case": state.get("out_dir", "")})
    text = diagnostics.report({"release": media_core.RELEASE,
                               "state_dir": STATE_DIR, "output_root": OUT_ROOT,
                               "window": WINDOW_STATE.get("mode", "browser"),
                               "jobs": jobs, "opening": opening},
                              count=_lines_asked(request.args.get("lines")))
    return jsonify({"ok": True, "text": text})


# Screening scans, one per case at a time, run on a thread of their own
# (v2026.12.350): {job_id: state}. It ran inside the request, so a scan of
# a few hundred thousand pictures showed "Scoring…" for an hour with no
# progress, nothing in the console, and its result only at the very end.
SCREENING: dict = {}            # by case folder: a reopened case is a new job
SCREENING_LOCK = threading.Lock()


def _screening_key(out_dir: str) -> str:
    return os.path.normcase(os.path.abspath(out_dir or ""))
SCREENING_LOG_EVERY = 60.0      # seconds between progress lines in the console


class _Tally(dict):
    """The NudeNet tally a scan keeps as it goes, safe to copy while the
    scan adds to it."""

    def __init__(self):
        super().__init__()
        self._lock = threading.Lock()

    def __setitem__(self, key, value):
        with self._lock:
            super().__setitem__(key, value)

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self)


SCREENING_KEEP = 3600           # seconds a finished scan's state is kept


def start_screening(job_id: str, out_dir: str, faces: bool, model: str = "",
                    digest: str = "") -> dict:
    """Start scoring a case's pictures in the background; the state to poll.

    A scan already running on the case is not started again. Asked with
    NudeNet when the running one is without (or the other way round), that
    is said rather than the old scan followed as if it were the new one.
    """
    key = _screening_key(out_dir)
    stop = threading.Event()
    with SCREENING_LOCK:
        now = time.time()
        for old in [k for k, v in SCREENING.items() if not v.get("running")
                    and now - (v.get("finished") or now) > SCREENING_KEEP]:
            SCREENING.pop(old, None)
        state = SCREENING.get(key)
        if state and state.get("running"):
            if state.get("nudenet") != bool(model):
                return {**_screening_view_locked(state), "refused": True,
                        "error": (
                    "A scan " + ("with" if state.get("nudenet") else "without")
                    + " NudeNet is already running on this case. Stop it, "
                    "then score again " + ("with" if model else "without")
                    + " NudeNet.")}
            return {"already": True, **_screening_view_locked(state)}
        state = {"running": True, "done": 0, "total": 0, "started": now,
                 "finished": None, "stopped": False,
                 "nudenet": bool(model), "tally": _Tally(), "result": None,
                 "error": None, "_pace": Pace(), "_stop": stop}
        SCREENING[key] = state
        # Registered before the thread starts, so a window closed at once
        # still stops it.
        with LONG_REQUESTS_LOCK:
            LONG_REQUESTS[f"screening-{key}"] = (stop, "screening")
    name = os.path.basename(out_dir.rstrip("\\/")) or out_dir
    logged = {"at": time.time()}

    def update(**changes):
        with SCREENING_LOCK:
            state.update(changes)

    def progress(done, total):
        state["_pace"].feed(done, total, "screening")
        update(done=done, total=total)
        now = time.time()
        if now - logged["at"] >= SCREENING_LOG_EVERY:
            logged["at"] = now
            eta = state["_pace"].snapshot().get("eta")
            print(f"[screening] {name}: {done:,} of {total:,} pictures"
                  + (f", about {_rough_duration(eta)} left" if eta else "")
                  + (f"; NudeNet so far: {_tally_text(state['tally'].snapshot())}"
                     if state["nudenet"] else ""), flush=True)

    def work():
        print(f"[screening] {name}: scoring pictures"
              + (f" with NudeNet (model {digest[:12]}…)" if model else "")
              + " -- in the background; the case can be worked meanwhile",
              flush=True)
        try:
            result = screening.run(out_dir, faces=faces, progress=progress,
                                   explicit_model=model, explicit_sha256=digest,
                                   cancel=stop, tally=state["tally"])
            case = _case_for(job_id)
            scores = case.derived("screening") if case is not None else {}
            # Onto every open copy of the case: it may have been reopened --
            # a new job -- while the scan ran.
            with JOBS_LOCK:
                for jid, job in JOBS.items():
                    if job.get("released") or not _same_dir(job.get("out_dir") or "", out_dir):
                        continue
                    for entry in job.get("files") or []:
                        found = scores.get(entry.get("sha256"))
                        if found:
                            apply_screening(entry, found)
                    _entries_changed(jid)
            update(result=result, error=result.get("save_error") or None)
            print(f"[screening] {name}: {result['scored']:,} of {result['images']:,} "
                  f"pictures scored ({result['unreadable']:,} could not be read)"
                  + (f"; NudeNet: {_tally_text(result.get('explicit_bands') or {})}"
                     if model else "")
                  + (f". {result['save_error']}" if result.get("save_error") else ""),
                  flush=True)
        except Exception as exc:  # noqa: BLE001 - said to the page and the console
            stopped = stop.is_set()
            update(error=("Screening was stopped; nothing was saved." if stopped
                          else str(exc)), stopped=stopped)
            print(f"[screening] {name}: "
                  + ("stopped; nothing was saved" if stopped else f"stopped -- {exc}"),
                  flush=True)
        finally:
            update(running=False, finished=time.time())
            with LONG_REQUESTS_LOCK:
                LONG_REQUESTS.pop(f"screening-{key}", None)

    try:
        threading.Thread(target=work, name="screening", daemon=True).start()
    except Exception as exc:  # noqa: BLE001 - no thread: never "running" forever
        update(running=False, finished=time.time(), error=f"could not start: {exc}")
        with LONG_REQUESTS_LOCK:
            LONG_REQUESTS.pop(f"screening-{key}", None)
    with SCREENING_LOCK:
        return _screening_view_locked(state)


def stop_screening(job_id: str) -> dict:
    """Ask a case's running scan to stop at the next picture."""
    with JOBS_LOCK:
        out_dir = (JOBS.get(job_id) or {}).get("out_dir") or ""
    with SCREENING_LOCK:
        state = SCREENING.get(_screening_key(out_dir)) if out_dir else None
        if not state or not state.get("running"):
            return {"stopping": False}
        state["_stop"].set()
        return {"stopping": True}


def _tally_text(tally: dict) -> str:
    order = ["Exposed region detected", "Possible exposed region",
             "None above 35%", "Could not be read"]
    parts = [f"{tally[k]:,} {k.lower()}" for k in order if tally.get(k)]
    return ", ".join(parts) or "nothing scored yet"


def _screening_view_locked(state: dict) -> dict:
    """A scan's state for the page, taken with SCREENING_LOCK held: no
    private keys, with the time left. The worker changes the state only
    under the same lock, so the copy is of one moment."""
    view = {k: v for k, v in state.items() if not k.startswith("_")}
    tally = state.get("tally")
    view["tally"] = tally.snapshot() if hasattr(tally, "snapshot") else dict(tally or {})
    speed = state["_pace"].snapshot() if state.get("_pace") else {}
    view["eta"] = speed.get("eta") if state.get("running") else None
    return view


def screening_state(job_id: str) -> dict:
    with JOBS_LOCK:
        out_dir = (JOBS.get(job_id) or {}).get("out_dir") or ""
    with SCREENING_LOCK:
        state = SCREENING.get(_screening_key(out_dir)) if out_dir else None
        return _screening_view_locked(state) if state else {"running": False, "result": None}


def apply_screening(entry: dict, found: dict) -> None:
    """A screening result onto a gallery entry: the skin-tone measurement,
    the face count, and the NudeNet add-on's finding when it ran."""
    entry["skin"] = found.get("skin")
    entry["skin_band"] = found.get("band") or ""
    entry["faces"] = found.get("faces", -1)
    if "explicit_band" in found:
        entry["explicit"] = found.get("explicit")
        entry["explicit_band"] = found.get("explicit_band") or ""
        entry["explicit_labels"] = list(found.get("explicit_labels") or [])
    else:
        for key in ("explicit", "explicit_band", "explicit_labels"):
            entry.pop(key, None)


@app.route("/api/status")
def api_status():
    job_id = request.args.get("job_id", "")
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        job = {k: v for k, v in job.items() if not k.startswith("_")} if job else None
    if job is None:
        return error_response(KeyError("Unknown job_id"), status=404)
    answer = {"ok": True, **job}
    answer.update(_pace_of(job_id, job))
    held = job.get("files") or []
    answer["files_known"] = len(held)
    if _paged(len(held)):
        # The page asks for what it shows instead (see PAGED_THRESHOLD).
        answer["files"] = []
        answer["paged"] = True
        return jsonify(answer)

    # While a run is going, send a window of the files rather than all
    # of them.
    #
    # This endpoint is polled every few hundred milliseconds and used
    # to return the entire list each time. On a case of two hundred
    # thousand files that is a ninety-nine megabyte response, several
    # times a second: the browser stops drawing while the console
    # keeps counting, which is what an examiner sees as a gallery that
    # stays empty while the recovered count climbs.
    #
    # Finished jobs are untouched -- opening a case hands the page the
    # whole list once, which is what the gallery browses -- so this
    # changes only the live view, where a window is all anyone can
    # look at anyway.
    #
    # A page that says how many it already holds (files_from) is sent the
    # files after those instead, in batches, so it builds the whole list
    # while the run goes on. The window alone meant a page that only ever
    # had the newest 500: every page size past 500 showed the same 500,
    # the pager said "of 500" and the All count never moved, however many
    # thousands had been recovered.
    if job.get("status") in ("running", "starting"):
        start = request.args.get("files_from")
        if start is not None and start.isdigit():
            start = int(start)
            if start > len(held):
                # The list was rebuilt under the page: start it again.
                start = 0
                answer["files_reset"] = True
            answer["files"] = held[start:start + LIVE_BATCH]
            answer["files_from"] = start
        else:
            answer["files"] = held[-LIVE_WINDOW:]
            answer["files_windowed"] = len(held) > LIVE_WINDOW
    return jsonify(answer)


@app.route("/api/cancel", methods=["POST"])
def api_cancel():
    data = request.get_json(force=True) or {}
    with JOBS_LOCK:
        job = JOBS.get(data.get("job_id", ""))
    if job is None:
        return error_response(KeyError("Unknown job_id"), status=404)
    # Said as it is. Every job answered "ok", so the page reported a cancel
    # for a run that had already finished or that never reads the flag.
    if job.get("status") != "running":
        return jsonify({"ok": False, "status": job.get("status"),
                        "error": "This run is not running, so there is "
                                 "nothing to cancel."}), 409
    if job.get("_uncancelable"):
        return jsonify({"ok": False, "status": "running",
                        "error": "This import cannot be stopped part way; "
                                 "it is still running and will finish."}), 409
    job["_cancel"].set()
    return jsonify({"ok": True})


def _job_file(job_id: str, rel: str):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if job is None:
        return None, error_response(KeyError("Unknown job_id"), status=404)
    base = os.path.abspath(job["out_dir"])
    full = os.path.abspath(os.path.join(base, rel))
    if not request_guard.contained(base, full):
        return None, error_response(ValueError("Invalid path"))
    if not os.path.isfile(full):
        return None, error_response(FileNotFoundError("File not found"), status=404)
    return full, None




def _desktop_open(path: str, reveal: bool = False) -> None:
    """Hand a file to the desktop: open it, or show it in the file manager."""
    if sys.platform == "win32":
        if reveal:
            explorer = shutil.which("explorer.exe") or "explorer.exe"
            # /select, needs the path as one argument, quoted by Windows itself
            subprocess.Popen([explorer, "/select,", os.path.normpath(path)])
        else:
            os.startfile(path)      # noqa: S606 - the point of the feature
        return

    if sys.platform == "darwin":
        opener = shutil.which("open")
        if not opener:
            raise RuntimeError("The 'open' command is not available")
        subprocess.Popen([opener, "-R", path] if reveal else [opener, path])
        return

    opener = shutil.which("xdg-open")
    if not opener:
        raise RuntimeError(
            "xdg-open is not installed, so this machine has no way to say "
            "which application should handle the file")
    subprocess.Popen([opener, os.path.dirname(path) if reveal else path])




@app.errorhandler(hashstore.StoreMissing)
def _store_missing(exc):
    return jsonify({"ok": False, "error": str(exc)}), 404


@app.errorhandler(hashstore.StoreUnreachable)
def _store_unreachable(exc):
    """A store that cannot be opened, said in terms of what to do about it."""
    return jsonify({"ok": False, "error": str(exc)}), 400


@app.errorhandler(remotestore.RemoteStoreError)
def _remote_store_error(exc):
    """A shared store that cannot be reached is not a fault in this program.

    Reported as its own thing, with the server's own words, so an examiner
    sees "could not reach the hash store" rather than an internal error --
    and so a failed check is never mistaken for a clean one.
    """
    return jsonify({"ok": False, "error": str(exc),
                    "remote_store": True}), 502


@app.errorhandler(Exception)
def _any_error(exc):
    """Answer an API call with JSON even when something unforeseen breaks.

    Flask's own error page is HTML, so a route that threw reached the page as
    "Unexpected token '<'" -- a message about JSON parsing that says nothing
    about the actual fault. The traceback still goes to the console; this
    makes sure the interface shows the real reason instead of a riddle.
    """
    from werkzeug.exceptions import HTTPException

    status = exc.code if isinstance(exc, HTTPException) else 500
    if not request.path.startswith("/api/"):
        # Re-raising from inside an error handler is what turned a browser's
        # routine request for /favicon.ico into a 500 and a pair of
        # tracebacks in the console. An HTTP error already carries its own
        # response; anything else is ours and worth printing once.
        if isinstance(exc, HTTPException):
            return exc
        traceback.print_exc()
        return Response(f"{type(exc).__name__}: {exc}", status=500,
                        mimetype="text/plain")

    if not isinstance(exc, HTTPException):
        traceback.print_exc()
    return jsonify({
        "ok": False,
        "error": (f"{type(exc).__name__}: {exc}" if not isinstance(exc, HTTPException)
                  else f"{status} {exc.name}: {exc.description}"),
        "where": request.path,
        "hint": ("The console window this program was started from has the "
                 "full traceback." if status >= 500 else ""),
    }), status


@app.route("/favicon.ico")
def route_favicon():
    """A tab icon, so the browser stops asking for one that is not there."""
    icon = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
        '<rect width="32" height="32" rx="6" fill="#11151c"/>'
        '<circle cx="14" cy="14" r="7" fill="none" stroke="#4a9eff" '
        'stroke-width="3"/>'
        '<path d="M19 19 L26 26" stroke="#4a9eff" stroke-width="3" '
        'stroke-linecap="round"/></svg>')
    return Response(icon, mimetype="image/svg+xml")


@app.route("/api/health")
def api_health():
    """Enough to tell a running program from a confused one."""
    import platform
    return jsonify({
        "ok": True, "release": media_core.RELEASE,
        "engine": media_core.__version__,
        "python": platform.python_version(),
        "module": os.path.abspath(__file__),
        "mixed_install": media_core.mixed_install(),
    })


# The comparison used to be a page in the program, reachable from Help.
# It is a working document about another tool, written for the people
# building this one -- not something an examiner should meet while working
# a case, and not something that belongs in a program a defence expert may
# be shown. It ships as docs/AUDIT.md in the release instead.


@app.route("/server-setup")
def route_server_setup():
    """The step-by-step guide to running a shared store."""
    try:
        return Response(manual.render(media_core.RELEASE, "SERVER_SETUP.md"),
                        mimetype="text/html")
    except OSError as exc:
        return error_response(exc)


# Every document that ships with the program, readable from inside it.
#
# They were in the folder and nowhere an examiner would look. A
# limitations statement nobody opens is not a limitations statement,
# and an examiner asked in a hearing what the tool does not do should
# be able to find the answer in the tool.
#
# docs/AUDIT.md is deliberately not here: it names another tool, it is
# a working document for whoever builds this, and it has no business in
# front of an examiner working a case or a defence expert reading over
# their shoulder.
SHIPPED_DOCUMENTS = {
    "validation": ("docs/VALIDATION.md", "What this does, and does not, do"),
    "tasks": ("docs/EXAMINER_TASKS.md", "Checks only this machine can run"),
    "deployment": ("docs/DEPLOYMENT.md", "Installing and keeping in step"),
    "changes": ("CHANGELOG.md", "What changed, and when"),
    "building": ("BUILDING.md", "Building the standalone program"),
    "handbook": ("CLAUDE.md", "How this program is put together"),
    "licenses": ("THIRD_PARTY_NOTICES.md", "Licenses, notices and warranty"),
}


@app.route("/doc/<name>")
def route_document(name: str):
    """One of the shipped documents, as a page."""
    found = SHIPPED_DOCUMENTS.get(name)
    if not found:
        return error_response(
            KeyError(f"No document called {name}. There is "
                     f"{', '.join(sorted(SHIPPED_DOCUMENTS))}."), status=404)
    try:
        return Response(manual.render(media_core.RELEASE, found[0]),
                        mimetype="text/html")
    except OSError as exc:
        return error_response(exc)


@app.route("/manual")
def route_manual():
    """The manual, rendered from MANUAL.md beside the program."""
    try:
        return Response(manual.render(media_core.RELEASE), mimetype="text/html")
    except OSError as exc:
        return error_response(exc)












def _match_region(match: dict):
    """The region a hash-set match's bare code is in, or None if unknown.

    The store says (a server from before regions is a US store, and so is a
    set loaded for the session, whose lists predate regions); the stash
    says from v2026.11.318. A stash row from before then does not, and a
    code nobody can place in a scheme is never applied.
    """
    region = match.get("region")
    if region:
        return regions.normalize(region)
    if match.get("via") == "stash" or match.get("kind") == "stash":
        return None
    return "US"


def _apply_hash_categories(job_id: str, lookup: dict, hold=()) -> dict:
    """Let hash sets categorize files nobody has looked at yet.

    The rules matter more than the code:

    * **Only a file that is still uncategorized.** A set never overrides an
      examiner. If somebody has graded a file, that stands.
    * **A set that asserts a category wins over one that does not**, and
      where several assert, the most severe is taken. A file in both a
      Project VIC set and a local list is not made less serious by the
      second.
    * **A known-good hit (the NSRL) moves a file to Non-Pertinent only when
      nothing notable flags it too.** Software is in the NSRL; so is a
      picture somebody shipped in an installer, and if a Project VIC set
      names it, that is the finding.
    * **Every decision made this way is recorded as made by the set**, not
      by the examiner, and is visible as such in the gallery, the details
      pane and the exports. A machine saying "this hash is in a list" is not
      a person saying "I looked at this".
    """
    case = _case_for(job_id)
    if case is None:
        return {"categorized": 0}

    decisions = case.decisions()
    scheme = case.scheme
    known = {c["code"] for c in case.categories()}
    changed = 0
    counts: dict = {}
    other_scheme = 0
    held = {d for d in hold if d}
    writes: dict = {}
    for digest, matches in lookup.items():
        decided = decisions.get(digest)
        if decided and decided.get("category") != case.uncategorized:
            continue            # somebody has already looked at this one
        if digest in held:
            # Sources the examiner was told disagree: reported, and left for
            # them to decide, as the scan's answer says.
            continue

        asserted, source = None, ""
        known_good = False
        for match in matches:
            kind = match.get("kind", "")
            record = match.get("record") or {}
            # Through vic_category: a set that wrote Category as "1" was
            # read as no category, and its CAM matches stayed Uncategorized.
            category = hashsets.vic_category(record.get("Category"))
            if category is None:
                category = hashsets.vic_category(match.get("category"))
            if kind == "nsrl":
                known_good = True
                continue
            if isinstance(category, int):
                if kind == "projectvic":
                    # VICS's categories, mapped onto the case's own scheme;
                    # outside the US only Non-Pertinent carries over.
                    local = scheme.vic_in.get(category)
                elif _match_region(match) != case.region:
                    # A bare code graded under another region's scheme, or
                    # one whose scheme is not known: the same number means
                    # something else here, so it is shown, never applied.
                    other_scheme += 1
                    continue
                else:
                    local = category
                if local is None or local not in known:
                    continue
                if kind != "projectvic" and local not in scheme.codes:
                    # An examiner's own category (10 and up) means something
                    # only in the case that made it: "Series X" there is
                    # "Vacation photos" here (v2026.11.319).
                    other_scheme += 1
                    continue
                # The most severe in the case's scheme; Non-Pertinent the
                # least (regions.Scheme.severity_rank).
                if asserted is None or case.severity_rank(local) < \
                        case.severity_rank(asserted):
                    asserted, source = local, match.get("set", kind)

        if asserted is not None:
            writes.setdefault((asserted, f"hash set: {source}"), []).append(digest)
        elif known_good and case.non_pertinent is not None:
            writes.setdefault((case.non_pertinent, "hash set: NSRL (known software)"),
                              []).append(digest)

    # One write -- and one undo batch -- per category and set, not per file
    # (v2026.11.337): a pass over a phone made thousands of one-file batches,
    # which pushed every grading of the examiner's out of what Undo keeps.
    # Each is written only where the file is still undecided when the write
    # is made, under the case's own lock (CaseDB.set_category): the examiner
    # may have graded it since `decisions` was read.
    for (code, by), digests in writes.items():
        wrote = case.set_category(digests, code, by=by, only_if_undecided=True)
        if wrote:
            changed += wrote
            counts[code] = counts.get(code, 0) + wrote

    if changed:
        with JOBS_LOCK:
            job = JOBS.get(job_id)
            out_dir = job["out_dir"] if job else None
        if out_dir:
            try:
                _registry().refresh(out_dir)
            except (OSError, sqlite3.Error):
                pass
    answer = {"categorized": changed, "by_category": counts}
    if other_scheme:
        answer["other_scheme"] = other_scheme
    return answer




@app.route("/api/editmatch", methods=["POST"])
def api_edit_match():
    """Find this picture again, however it was edited.

    A perceptual hash finds a re-saved copy. This finds one that was
    cropped, rotated, mirrored, captioned or pasted into a screenshot, by
    matching what is inside the picture rather than describing the frame.
    """
    data = request.get_json(force=True) or {}
    job_id = data.get("job", "")
    rel_path = (data.get("file") or "").strip()
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if job is None:
        return error_response(KeyError("Unknown job_id"), status=404)

    target = os.path.join(job["out_dir"], rel_path)
    if not os.path.isfile(target):
        return error_response(FileNotFoundError(rel_path), status=404)

    ready, why = edit_match.available()
    if not ready:
        return jsonify({"ok": False, "error": why}), 400

    # The fingerprints of the case, worked out once and kept with it: the
    # second search costs the comparisons, not the whole case again.
    case = _case_for(job_id)
    library = (case.derived("edit_fingerprints") or {}) if case else {}
    images = [f for f in job["files"] if f.get("category") == "image"]
    fresh = 0
    for entry in images:
        digest = entry.get("sha256", "")
        if not digest or digest in library:
            continue
        found = edit_match.fingerprints(
            os.path.join(job["out_dir"], entry.get("rel_path", "")))
        if found:
            found["signature"] = list(found["signature"])
            library[digest] = found
            fresh += 1
    if case is not None and fresh:
        # Merged into what is saved now, not saved over it: two searches at
        # once each saved their own library and the second dropped the first's.
        case.merge_derived("edit_fingerprints", lambda saved: {**saved, **library})

    for entry in library.values():
        entry["signature"] = tuple(entry["signature"])
    paths = {f.get("sha256"): os.path.join(job["out_dir"], f.get("rel_path", ""))
             for f in images}

    result = edit_match.find_copies(target, library, paths,
                                    limit=int(data.get("limit") or 40))
    if not result.get("ok"):
        return jsonify(result), 400

    by_digest = {f.get("sha256"): f for f in job["files"]}
    for match in result["matches"]:
        file = by_digest.get(match["sha256"]) or {}
        match["rel_path"] = file.get("rel_path", "")
        match["name"] = os.path.basename(file.get("rel_path", ""))
    return jsonify({"ok": True, "fingerprinted": len(library),
                    "considered": result["considered"],
                    "matches": result["matches"]})







# When each case folder last had its upkeep. One clock for every case let
# grading in one case hold off the next case's snapshot, and the check and
# the set were not under a lock, so two gradings could both start upkeep.
HOUSEKEEPING: dict = {}
HOUSEKEEPING_LOCK = threading.Lock()
HOUSEKEEPING_EVERY = 90.0


def _housekeeping(out_dir, case) -> None:
    """Occasional upkeep, off the path a keystroke takes.

    The case list's counts and the periodic snapshot are both worth having
    and neither is worth a wait: they run at most every minute and a half,
    on a thread, so grading never queues behind them.
    """
    now = time.time()
    with HOUSEKEEPING_LOCK:
        if now - HOUSEKEEPING.get(out_dir, 0.0) < HOUSEKEEPING_EVERY:
            return
        HOUSEKEEPING[out_dir] = now

    def run():
        if out_dir:
            try:
                _registry().refresh(out_dir)
            except (OSError, sqlite3.Error):
                pass
        try:
            case.autosnapshot()
        except (OSError, sqlite3.Error):
            pass

    threading.Thread(target=run, daemon=True).start()







# How many of a running job's files go to the page on each poll. The
# gallery can only show a screenful; the rest arrive when the case is
# opened.
# Past this many files the page is not sent the case; it asks the server
# for the page it is showing (/api/gallery/query). Below it the page holds
# the list as it always has, which every older behavior was built and
# tested on. FME_PAGED_THRESHOLD=0 pages every case: the browser tests run
# that way too, so the paged path is not the untested one.
try:
    PAGED_THRESHOLD = int(os.environ.get("FME_PAGED_THRESHOLD", "20000"))
except ValueError:
    PAGED_THRESHOLD = 20000


def _paged(count: int) -> bool:
    return count > PAGED_THRESHOLD


# Points the case map is sent at once. MapLibre clusters them, so this is a
# bound on the answer's size rather than on what a map can show; the map
# says when a filter matched more.
MAP_POINT_LIMIT = 100_000


LIVE_WINDOW = 500

# How many files a page that is catching up is sent per poll: small enough
# that no single response is large, and at a poll every 600 ms a case of
# fifty thousand files is caught up in under a minute.
LIVE_BATCH = 2000

REPORTS: dict = {}
REPORTS_LOCK = threading.Lock()






def _build_report(data, job, dest, progress, cancel):
    """The report itself, run on a thread so the browser can watch it."""
    try:
        result = report.build(
            job["out_dir"], dest,
            header={**{k: (data.get(k) or "").strip() for k in
                       ("title", "agency", "case_number", "evidence",
                        "examiner", "notes")},
                    # The unit's logo unless this case gave its own.
                    "logo": ((data.get("logo") or "").strip()
                             or settings.load().get("agency_logo", ""))},
            scope={"categories": data.get("categories") or None,
                   "flags": data.get("flags") or None,
                   "sha256": data.get("sha256") or None,
                   "include_uncategorized": bool(
                       data.get("include_uncategorized", True))},
            formats=data.get("formats") or ["html"],
            thumbnails=bool(data.get("thumbnails", True)),
            blur=bool(data.get("blur")),
            full_copies=bool(data.get("full_copies")),
            fields=data.get("fields") or None,
            group_by_flag=bool(data.get("group_by_flag")),
            timezone=(data.get("timezone") or "").strip(),
            progress=progress, cancel=cancel)
    except report.Canceled:
        raise
    return result




def _thumb_path(out_dir: str, rel_path: str) -> str:
    digest = hashlib.sha256(rel_path.encode("utf-8", "replace")).hexdigest()
    return os.path.join(out_dir, "thumbs", digest[:2], digest + ".jpg")


def save_jpeg_atomically(picture, cached: str, **options) -> None:
    """Write a JPEG beside its name, then rename it into place.

    Saved straight to its name, a tile existed half-written for as long as
    the encoder ran, and /api/thumb serves whatever exists: the gallery
    showed a broken tile and the browser kept it for a day (max_age). A
    save that failed part way left that file to be served for good.
    """
    tmp = f"{cached}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        picture.save(tmp, "JPEG", **options)
        try:
            os.replace(tmp, cached)
        except PermissionError:
            # Windows: another thread is sending the finished copy of this
            # same picture; that one stands.
            if not os.path.isfile(cached):
                raise
    finally:
        try:
            os.remove(tmp)
        except FileNotFoundError:
            pass


def send_cached_jpeg(path: str, max_age=None):
    """A JPEG this program made (tile, preview, frame), read whole and sent.

    send_file opened the file and streamed it, and on Windows that failed
    with PermissionError -- a 500, a broken tile and a traceback in the
    console -- whenever the tile maker was renaming a fresh copy of the same
    tile over it at that moment: an open during the rename is refused, and
    the open file in turn held up the rename. Read in one go, with a few
    short retries, the file is held for milliseconds; a tile that still
    cannot be read answers 503, which the page treats as "not yet", never a
    traceback (v2026.11.344, seen on an examiner's case drive).
    Returns None when the file is not there.
    """
    data = stat = None
    for attempt in range(6):
        try:
            with open(path, "rb") as fh:
                data = fh.read()
                stat = os.fstat(fh.fileno())
            break
        except FileNotFoundError:
            return None
        except PermissionError:
            time.sleep(0.03 * (attempt + 1))
    if data is None:
        response = jsonify({"ok": False, "pending": True,
                            "error": "the picture is being written; asked again"})
        response.status_code = 503
        response.headers["Retry-After"] = "1"
        return response
    return send_file(io.BytesIO(data), mimetype="image/jpeg", max_age=max_age,
                     conditional=True, etag=f"{stat.st_size:x}-{stat.st_mtime_ns:x}",
                     last_modified=stat.st_mtime)


def _make_thumb(out_dir: str, full: str, rel_path: str) -> bool:
    """One tile-sized copy, or False where the file will not decode."""
    cached = _thumb_path(out_dir, rel_path)
    if os.path.isfile(cached):
        return True
    try:
        from fme.engines import imaging

        with imaging.open_image(full) as picture:
            # A JPEG is decoded straight at a fraction of its size (1/2 to
            # 1/8) when asked before load(); loading first decoded every
            # pixel of a 12- or 48-megapixel photograph to keep 360 of them,
            # three to six times the work (v2026.11.328). The tile is a
            # display copy, never evidence. Other formats ignore draft().
            try:
                picture.draft(None, (THUMB_EDGE * 2, THUMB_EDGE * 2))
            except (AttributeError, ValueError, OSError):
                pass
            picture.load()
            picture = picture.convert("RGB")
            picture.thumbnail((THUMB_EDGE, THUMB_EDGE))
            os.makedirs(os.path.dirname(cached), exist_ok=True)
            save_jpeg_atomically(picture, cached, quality=78, optimize=True)
        return True
    except Exception:  # noqa: BLE001 - a file that will not decode
        return False


def _prefill_thumbs(job_id: str) -> None:
    """Make the tiles before anybody scrolls to them -- now on several
    workers, with the page after the one on screen first (_Prefill)."""
    _start_prefill(job_id)


# Making a case's tiles ahead of the examiner (v2026.11.326).
#
# One thread walked a case's files in order, and only after a run: a case
# opened from the list got none made ahead at all, and a case of 221,592
# files made each page's 500 tiles while the examiner waited for that page.
# Now: several workers -- decoding and shrinking a picture is done in C,
# outside the interpreter lock, so they do run side by side -- and a queue
# ahead of the in-order sweep, which the gallery fills with the page after
# the one on screen (`ahead`), so the next page is usually made before it is
# asked for. A case opened from the list starts the same way as a run's.
_PREFILLS: dict = {}
_PREFILLS_LOCK = threading.Lock()
# Videos whose frames could not be made, by job. Kept here, not on the maker:
# a maker is dropped when its sweep ends, and the next asked for the same
# clip again. Their posters were requested over and over -- 30 times a tile,
# minutes of requests for a page of carved clips no decoder reads;
# /api/poster now answers these with "no preview" and the page stops
# (v2026.11.346).
_NO_FRAMES: dict = {}
PREFILL_AHEAD_MAX = 1500


def _prefill_workers() -> int:
    # Half the cores, from two to sixteen: a forensic workstation has thirty-two
    # and the tiles were made on at most six (v2026.11.331).
    return max(2, min(16, (os.cpu_count() or 4) // 2))


def _video_workers() -> int:
    """Posters and scrub frames made ahead at once. Each holds a decode slot
    (video_frames), so this is what the machine can decode, less one kept
    for the clip the examiner is waiting for."""
    from fme.engines import gpu_video
    # And no more than the machine's budget for background decoding
    # (gpu_video.process_budget): without a card that was seven OpenCV
    # children at once on 32 cores, more than the budget FFmpeg keeps to.
    return max(1, min(gpu_video.slots() - 1, gpu_video.process_budget()))


def _lower_this_thread() -> None:
    """The tile maker's threads below the examiner's. On Linux nice() lowers
    the calling thread only; Windows needs SetThreadPriority, and the tile
    maker ran there at full priority on up to sixteen threads (v2026.11.332).
    macOS has no per-thread call Python can reach; its threads stay as they
    are."""
    if sys.platform.startswith("linux"):
        try:
            os.nice(10)
        except OSError:
            pass
    elif os.name == "nt":
        try:
            import ctypes
            kernel = ctypes.windll.kernel32
            kernel.SetThreadPriority(kernel.GetCurrentThread(), -1)  # BELOW_NORMAL
        except (AttributeError, OSError):
            pass


def _tile_missing(out_dir: str, rel: str, video_sha: str = "") -> bool:
    if video_sha:
        return not video_frames.existing(out_dir, video_sha)
    return not os.path.isfile(_thumb_path(out_dir, rel))


class _Prefill:
    """The tiles of one case, made ahead: a picture's 360-pixel copy, and a
    video's poster and scrub frames (the dozen frames /api/frames serves,
    the first of which is its poster). Pictures and videos have workers of
    their own, so a 4K clip decoding does not hold up a page of pictures."""

    def __init__(self, job_id: str, out_dir: str, rels: list, videos: dict):
        self.job_id, self.out_dir = job_id, out_dir
        self.videos = videos                  # rel_path -> sha256, for videos
        self.queues = {
            kind: {"rels": [r for r in rels if (r in videos) == (kind == "video")],
                   "index": 0, "ahead": collections.deque()}
            for kind in ("image", "video")}
        self.queued = set()     # taken by a worker this sweep -- not "made"
        self.making = set()     # being made now
        self.lock = threading.Lock()
        self.made = 0
        self.running = 0
        self.kind_running = {"image": 0, "video": 0}

    def next_path(self, kind: str = "image", leaving: bool = False):
        """The next file to make a tile for, or None. With leaving=True, a
        worker that finds nothing is counted out in the same hold of the
        lock: counted out later, a clip asked for in between was added
        while the worker still counted as running, so nobody started
        another, and the worker left without it -- a video tile with no
        poster until something asked again (v2026.11.336)."""
        queue = self.queues[kind]
        with self.lock:
            while queue["ahead"]:
                rel = queue["ahead"].popleft()
                if rel not in self.queued:
                    self.queued.add(rel)
                    self.making.add(rel)
                    return rel
            while queue["index"] < len(queue["rels"]):
                rel = queue["rels"][queue["index"]]
                queue["index"] += 1
                if rel not in self.queued:
                    self.queued.add(rel)
                    self.making.add(rel)
                    return rel
            if leaving:
                self.running -= 1
                self.kind_running[kind] -= 1
        return None

    def want(self, rels, videos=None, replace: bool = True) -> int:
        """Put these first. With replace, what was ahead before goes: the
        examiner has moved to another page, and the in-order sweep still
        reaches it. Without, these go in front of it -- a tile asking for its
        own poster must not drop the rest of the page it is on."""
        added = 0
        with self.lock:
            if videos:
                self.videos.update(videos)
            if replace:
                for queue in self.queues.values():
                    queue["ahead"].clear()
            for rel in reversed(rels[:PREFILL_AHEAD_MAX]):
                # Asked for because its tile is missing now (the caller
                # looked): taken once already this sweep is no reason to
                # refuse it. Refused, a tile that failed once, or whose files
                # were removed, stayed blank as long as the sweep ran -- hours
                # on a large case. Only one being made this moment is left
                # to its worker.
                if rel and rel not in self.making:
                    self.queued.discard(rel)
                    kind = "video" if rel in self.videos else "image"
                    ahead = self.queues[kind]["ahead"]
                    if not replace and rel in ahead:
                        ahead.remove(rel)
                    ahead.appendleft(rel)
                    added += 1
        return added

    def pending(self, kind: str) -> bool:
        queue = self.queues[kind]
        with self.lock:
            return bool(queue["ahead"]) or queue["index"] < len(queue["rels"])

    def _make(self, kind: str, rel: str) -> bool:
        """This file's tile, if it is missing. True when one was made."""
        full = os.path.join(self.out_dir, rel)
        if kind == "video":
            sha = self.videos.get(rel) or ""
            if not sha or not _tile_missing(self.out_dir, rel, sha):
                return False
            made = bool(os.path.isfile(full) and video_frames.extract(
                full, self.out_dir, sha, background=True).get("ok"))
            if not made:
                with _PREFILLS_LOCK:
                    _NO_FRAMES.setdefault(self.job_id, set()).add(rel)
            return made
        if os.path.isfile(_thumb_path(self.out_dir, rel)):
            return False
        return bool(os.path.isfile(full) and _make_thumb(self.out_dir, full, rel))

    def work(self, kind: str = "image") -> None:
        _lower_this_thread()
        counted = True
        try:
            while True:
                with JOBS_LOCK:
                    if self.job_id not in JOBS:      # the case was closed
                        return
                rel = self.next_path(kind, leaving=True)
                if rel is None:
                    counted = False                  # counted out with the lock held
                    return
                try:
                    if self._make(kind, rel):
                        with self.lock:
                            self.made += 1
                finally:
                    with self.lock:
                        self.making.discard(rel)
        finally:
            with self.lock:
                if counted:
                    self.running -= 1
                    self.kind_running[kind] -= 1
                last = self.running == 0
            if last:
                if self.made:
                    LOG.info("tiles ready for %d picture(s) and video(s)", self.made)
                with _PREFILLS_LOCK:
                    if _PREFILLS.get(self.job_id) is self:
                        _PREFILLS.pop(self.job_id, None)

    def start(self, workers: int, video_workers: int = 0) -> None:
        plan = [("image", workers)]
        if video_workers and self.pending("video"):
            plan.append(("video", video_workers))
        with self.lock:
            self.running += sum(n for _kind, n in plan)
            for kind, count in plan:
                self.kind_running[kind] += count
        for kind, count in plan:
            for n in range(count):
                threading.Thread(target=self.work, args=(kind,), daemon=True,
                                 name=f"{'thumbs' if kind == 'image' else 'frames'}-{n}").start()


def _no_frames(job_id: str, rel: str) -> bool:
    """Whether a tile maker tried this video and made nothing."""
    with _PREFILLS_LOCK:
        return rel in _NO_FRAMES.get(job_id, ())


NO_PREVIEW_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="320" height="200" viewBox="0 0 320 200">'
    '<rect width="320" height="200" fill="#0b0d11"/>'
    '<text x="160" y="96" fill="#8b95a5" font-family="sans-serif" font-size="16" '
    'text-anchor="middle">no preview</text>'
    '<text x="160" y="120" fill="#5c6675" font-family="sans-serif" font-size="12" '
    'text-anchor="middle">the clip would not decode; open it to try</text></svg>')


def _start_prefill(job_id: str, force: bool = False, sweep: bool = True,
                   ahead=None):
    """The job's tile maker, started if it is not already running. With
    sweep, every picture and video in the case, in order, after whatever is
    asked for ahead; without, only what is asked for."""
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return None
        rows = job.get("files", [])
        out_dir = job.get("out_dir", "")
    videos = {e.get("rel_path"): e.get("sha256") for e in rows
              if e.get("category") == "video" and e.get("rel_path") and e.get("sha256")}
    rels = [e.get("rel_path") or "" for e in rows
            if e.get("category") in ("image", "video") and e.get("rel_path")] \
        if sweep else []
    with _PREFILLS_LOCK:
        held = _PREFILLS.get(job_id)
        if held is not None and not force:
            return held
        prefill = _Prefill(job_id, out_dir, rels, videos)
        if ahead:
            prefill.want(ahead)
        _PREFILLS[job_id] = prefill
    prefill.start(_prefill_workers(),
                  _video_workers() if video_frames.decodable() else 0)
    return prefill


def _prefill_ahead(job_id: str, rels, replace: bool = True) -> None:
    """The gallery's next page, made first. Starts the maker if it was not
    running (a case opened before this release, or one whose sweep ended).
    replace=False puts these in front of what is already asked for, for one
    tile asking for itself."""
    rels = [r for r in rels if r]
    if not rels:
        return
    with JOBS_LOCK:
        out_dir = (JOBS.get(job_id) or {}).get("out_dir", "")
    index = _job_index(job_id, "rel_path")
    videos = {r: (index.get(r) or {}).get("sha256") or "" for r in rels
              if (index.get(r) or {}).get("category") == "video"}
    missing = [r for r in rels if _tile_missing(out_dir, r, videos.get(r, ""))
               and (r not in videos or videos[r])]
    if not missing:
        return
    with _PREFILLS_LOCK:
        prefill = _PREFILLS.get(job_id)
    if prefill is None or prefill.running == 0:
        # Its sweep has finished (or never ran): this page's tiles only,
        # rather than stat every picture in the case again.
        _start_prefill(job_id, force=True, sweep=False, ahead=missing)
        return
    prefill.want(missing, videos, replace=replace)
    with prefill.lock:
        idle = prefill.running == 0
        no_video_workers = prefill.kind_running["video"] == 0
        no_image_workers = prefill.kind_running["image"] == 0
    if idle:                    # its workers ended while this was added
        prefill.start(_prefill_workers(),
                      _video_workers() if video_frames.decodable() else 0)
        return
    # One kind's workers can finish while the other's run: a page of
    # pictures made, the case's videos still going, and the reverse.
    if videos and no_video_workers and video_frames.decodable():
        prefill.start(0, _video_workers())
    if no_image_workers and any(r not in videos for r in missing):
        prefill.start(_prefill_workers(), 0)


def _frame_matches_for(job_id: str, digest: str) -> list:
    """Videos holding a frame that looks like this still."""
    with JOBS_LOCK:
        job = JOBS.get(job_id) or {}
    found = job.get("frame_matches")
    if found is None:
        case = _case_for(job_id)
        found = case.derived("frame_matches") if case is not None else {}
        with JOBS_LOCK:
            if job_id in JOBS:
                JOBS[job_id]["frame_matches"] = found
    return found.get(digest, []) if digest else []


def _stills_from_video(job_id: str, digest: str) -> list:
    """Stills that match a frame of this video -- the same link, reversed."""
    if not digest:
        return []
    with JOBS_LOCK:
        job = JOBS.get(job_id) or {}
    found = job.get("frame_matches")
    if found is None:
        found = _frame_matches_for(job_id, "") or {}
        with JOBS_LOCK:
            job = JOBS.get(job_id) or {}
            found = job.get("frame_matches") or {}
    names = {}
    with JOBS_LOCK:
        for entry in (JOBS.get(job_id) or {}).get("files", []):
            names[entry.get("sha256")] = entry
    out = []
    for still, hits in (found or {}).items():
        for hit in hits:
            if hit.get("sha256") == digest:
                entry = names.get(still) or {}
                out.append({"sha256": still, "name": entry.get("name", ""),
                            "rel_path": entry.get("rel_path", ""),
                            "frame": hit.get("frame"),
                            "distance": hit.get("distance"),
                            "confidence": hit.get("confidence", "")})
    return sorted(out, key=lambda item: item.get("distance", 99))




@app.route("/")
def index():
    # The release number is substituted here rather than baked into PAGE, so
    # editing VERSION is enough to change what the page reports.
    nonce = request_guard.new_nonce()
    page = PAGE.replace("__RELEASE__", media_core.RELEASE).replace(
        "<script>", f'<script nonce="{nonce}">', 1)
    response = Response(page, mimetype="text/html")
    response.headers["Content-Security-Policy"] = request_guard.page_policy(nonce)
    return response


# --------------------------------------------------------------------------
# The page (kept inline so this file runs on its own, no templates dir)
# --------------------------------------------------------------------------
def _ui_part(name: str) -> str:
    """One piece of the interface, read from beside this module.

    The page used to be a 307,000-character string in the middle of this
    file, which put the markup, the stylesheet, the script and eighty-five
    routes in one place where an edit to any of them could break the rest.
    They are three files now; this reads them back.
    """
    import fme.resources as _resources

    for candidate in (_resources.find(os.path.join("fme", "web", "ui", name)),
                      os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   "ui", name)):
        if candidate and os.path.isfile(candidate):
            with open(candidate, encoding="utf-8") as fh:
                return fh.read()
    raise FileNotFoundError(
        f"{name} is missing: the interface ships as three files beside "
        f"media_gui.py and one of them did not come with this copy.")


def _ui_page() -> str:
    """The interface, assembled."""
    return _ui_part("page.html").replace(
        "{styles}", _ui_part("styles.css")).replace(
        "{script}", _ui_part("app.js"))


PAGE = _ui_page()


def doctor() -> None:
    """Diagnose a split installation.

    Python imports media_core from the first directory on sys.path that has
    one -- usually the folder media_gui.py was launched from, which is not
    necessarily where you unpacked the latest release. When the two files
    come from different releases the symptom is an error about an argument
    one of them does not know about, so print exactly which files are in
    play and where every other copy on disk is.
    """
    print("media_gui.py")
    print(f"  version : {__version__}")
    print(f"  path    : {os.path.abspath(__file__)}")
    print("media_core.py (the one actually imported)")
    print(f"  version : {CORE_VERSION}")
    print(f"  path    : {getattr(media_core, '__file__', '?')}")
    print(f"  features: {', '.join(sorted(CORE_FEATURES)) or 'none advertised'}")
    print("  run_extraction accepts: "
          + ", ".join(n for n in _RUN_PARAMS if n != "options"))
    print(f"fat32_core: {'importable' if fat32_core else 'not importable'}")
    print(f"working directory: {os.getcwd()}")

    if CORE_WARNING:
        print(f"\n  ** {CORE_WARNING}")
    else:
        print("\n  Both files are from the same release.")

    others = []
    roots = {os.getcwd(), BASE_DIR, os.path.expanduser("~")}
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames
                           if not d.startswith((".", "__")) and d != "node_modules"]
            if dirpath.count(os.sep) - root.count(os.sep) > 3:
                dirnames[:] = []
                continue
            if "media_core.py" in filenames:
                others.append(os.path.join(dirpath, "media_core.py"))
    others = sorted(set(others))
    imported = os.path.abspath(getattr(media_core, "__file__", ""))
    if len(others) > 1:
        print("\n  ** More than one media_core.py exists. Delete or rename the "
              "ones you are not using:")
        for path in others:
            mark = "  <-- imported" if os.path.abspath(path) == imported else ""
            try:
                ver = "?"
                with open(path, "r", encoding="utf-8", errors="ignore") as fh:
                    for line in fh:
                        if line.startswith("__version__"):
                            ver = line.split("=", 1)[1].strip().strip('"\'')
                            break
            except OSError:
                ver = "unreadable"
            print(f"     {ver:<8} {path}{mark}")
    caches = []
    for root in roots:
        cache = os.path.join(root, "__pycache__")
        if os.path.isdir(cache):
            caches.append(cache)
    if caches:
        print("\n  Stale bytecode can also shadow an update. Safe to delete:")
        for cache in caches:
            print(f"     {cache}")


# Where Chrome and Edge usually are, by platform. Both are Chromium, and
# either will do.
APP_BROWSERS = {
    "nt": [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ],
    "posix": [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/usr/bin/google-chrome", "/usr/bin/chromium",
        "/usr/bin/chromium-browser", "/usr/bin/microsoft-edge",
    ],
}


def find_app_browser() -> str:
    """A Chromium to open the interface in a window of its own."""
    import shutil as _shutil

    for candidate in APP_BROWSERS.get(os.name, APP_BROWSERS["posix"]):
        if os.path.isfile(candidate):
            return candidate
    for name in ("google-chrome", "chromium", "chromium-browser",
                 "microsoft-edge", "chrome", "msedge"):
        found = _shutil.which(name)
        if found:
            return found
    return ""


def open_as_app(url: str, profile_dir: str = "") -> dict:
    """Open the interface in its own window, separate from the examiner's browser.

    Not a different rendering engine -- it is the same Chromium. What it
    changes is everything around it:

    **No extensions.** A profile of its own means ad blockers, password
    managers and corporate policy extensions are not in the page. An
    extension injecting script into a gallery of five thousand tiles is a
    common cause of a renderer being killed, and it is not something this
    program can defend against from the inside.

    **Nothing else competing.** The examiner's ordinary browser has other
    tabs, and they share the memory and the cores. This window has neither.

    **A crash costs this window only**, not the dozen tabs somebody had open.

    The run and every decision are on disk either way, so a window dying has
    never cost work -- but it costs time, and this removes most of the
    reasons for it.
    """
    import subprocess
    import tempfile

    browser = find_app_browser()
    if not browser:
        return {"ok": False, "error": "No Chrome or Edge was found to open "
                                      "a window with."}
    profile = profile_dir or os.path.join(tempfile.gettempdir(),
                                          "fme_review_profile")
    os.makedirs(profile, exist_ok=True)
    command = [
        browser,
        f"--app={url}",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        # The gallery decodes a lot of images; give it room before the
        # renderer starts discarding and re-decoding them.
        "--js-flags=--max-old-space-size=2048",
    ]
    try:
        subprocess.Popen(command, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    except OSError as exc:
        return {"ok": False, "error": f"Could not start {os.path.basename(browser)}: {exc}"}
    return {"ok": True, "browser": browser, "profile": profile}


# Work done inside a request that can run for hours -- a screening scan --
# and so must be stoppable when the window closes: {key: (Event, label)}.
LONG_REQUESTS: dict = {}
LONG_REQUESTS_LOCK = threading.Lock()


WINDOW_STATE: dict = {"mode": "browser"}


def running_jobs() -> list:
    """The runs still going, as (job id, what it is reading), and any long
    piece of work running inside a request (a screening scan)."""
    with JOBS_LOCK:
        going = [(jid, os.path.basename(str(job.get("path") or "")) or jid)
                 for jid, job in JOBS.items() if job.get("status") == "running"]
    with LONG_REQUESTS_LOCK:
        going += [(key, label) for key, (_event, label) in LONG_REQUESTS.items()]
    return going


def stop_running_jobs(wait: float = 20.0) -> list:
    """Ask every running run to stop, and wait a little for them to.

    A run asked to stop writes its progress note on the way out, so the
    case can be resumed; a process that simply ended would leave the note
    as much as five seconds behind. Returns the runs still going when the
    wait ran out.
    """
    with JOBS_LOCK:
        for job in JOBS.values():
            if job.get("status") == "running" and job.get("_cancel") is not None \
                    and not job.get("_uncancelable"):
                job["_cancel"].set()
    with LONG_REQUESTS_LOCK:
        for event, _label in LONG_REQUESTS.values():
            event.set()
    deadline = time.time() + wait
    while time.time() < deadline and running_jobs():
        time.sleep(0.25)
    return running_jobs()


def _closing_guard(window, webview_module=None):
    """Asked before the window closes: closing it ends the program, and a
    run going would end with it. Returns False to keep the window open.

    The handler runs on the window's own thread, which is blocked until it
    returns -- so it neither asks nor waits there. With a run going it
    keeps the window open and hands the question to a thread of its own,
    which, on "yes", stops the runs cleanly and then closes the window. A
    second click on the close box while that is going does nothing.
    """
    state = {"may_close": False, "busy": False}

    def finish():
        try:
            going = running_jobs()
            names = ", ".join(name for _jid, name in going[:3])
            question = (f"Work is still going ({names}). Closing stops it; a "
                        f"run keeps what it found and can be resumed.\n\n"
                        f"Stop it and close?")
            if not _ask_yes_no("Forensic Media Extractor", question, window):
                return
            print("Stopping what is running before closing…", flush=True)
            left = stop_running_jobs()
            if left:
                print(f"  still stopping: {', '.join(n for _j, n in left)}; "
                      f"closing anyway. Resume the case to carry on.", flush=True)
            state["may_close"] = True
            window.destroy()
        finally:
            state["busy"] = False

    def closing():
        if state["may_close"] or not running_jobs():
            return True
        if not state["busy"]:
            state["busy"] = True
            threading.Thread(target=finish, name="close-window", daemon=True).start()
        return False
    return closing


def _keep_title(window, every: float = 2.0) -> None:
    """The window's title kept to what the program is doing (status_title),
    so a run's progress and the speed advice are in the title bar -- and the
    task bar -- whatever view is open (v2026.12.349)."""
    shown = None
    while not WINDOW_STATE.get("closed"):
        try:
            title = status_title()
            if title != shown and hasattr(window, "set_title"):
                window.set_title(title)
                shown = title
        except Exception:  # noqa: BLE001 - a window going away
            pass
        time.sleep(every)


def _ask_yes_no(title: str, question: str, window=None) -> bool:
    """A yes-or-no question, asked from a thread other than the window's.

    On Windows, the system's own message box, which any thread may show;
    elsewhere, pywebview's dialog. With neither, yes -- the run is still
    stopped cleanly.
    """
    if sys.platform == "win32":
        try:
            import ctypes
            MB_YESNO, MB_ICONWARNING, MB_TOPMOST, IDYES = 0x4, 0x30, 0x40000, 6
            return ctypes.windll.user32.MessageBoxW(
                None, question, title, MB_YESNO | MB_ICONWARNING | MB_TOPMOST) == IDYES
        except Exception:  # noqa: BLE001
            return True
    ask = getattr(window, "create_confirmation_dialog", None)
    try:
        return bool(ask(title, question)) if ask else True
    except Exception:  # noqa: BLE001
        return True


def serve_in_window(flask_app, host: str, port: int, title: str,
                    webview_module=None, url: str = "") -> bool:
    """Run the interface in a window of its own rather than a browser tab.

    The default since v2026.12.348, as DFX and EaveLuxOS open: no address
    bar, no risk of the tab being closed with a run going, and it appears in
    the task bar as a program. The console stays, with the log in it. The
    server runs the same way; only the thing showing it changes.

    Closing the window ends the program; with a run going it asks first,
    and stops the run cleanly so the case can be resumed.

    Returns False when pywebview is not installed, so the caller falls back
    to a browser. When pywebview is there but the window will not open (no
    WebView2 runtime on an old Windows 10), the page opens in the browser
    and the server keeps running, as it would have without a window.
    """
    webview = webview_module
    if webview is None:
        try:
            import webview  # noqa: PLC0415
        except Exception:  # noqa: BLE001 - absent, or no GUI toolkit for it
            return False

    server = threading.Thread(
        target=lambda: serve(flask_app, host, port, quiet=True), daemon=True)
    server.start()
    # Give the server a moment to bind before the window asks for a page.
    # Asked on the address a browser here would use: a server bound to
    # every address (0.0.0.0, ::) is not reached by that name. Any answer
    # means it is up -- with an access key, /api/health answers 403.
    import urllib.error
    import urllib.request
    probe = "127.0.0.1" if host.strip() in request_guard.WILDCARD else host
    if ":" in probe and not probe.startswith("["):
        probe = f"[{probe}]"
    for _ in range(80):
        if not server.is_alive():
            break
        try:
            urllib.request.urlopen(f"http://{probe}:{port}/api/health", timeout=1)
            break
        except urllib.error.HTTPError:
            break
        except Exception:  # noqa: BLE001
            time.sleep(0.25)
    if not server.is_alive():
        # Most often the port is taken -- an older copy still running. A
        # window now would show that copy's page and guard this one's runs.
        print(f"The server could not start on port {port} (is another copy "
              f"of the program already running?). Close it, or start this "
              f"one with --port.", flush=True)
        return True
    address = url or f"http://{probe}:{port}/"
    settings_ = getattr(webview, "settings", None)
    if isinstance(settings_, dict):
        # Reports and exports are saved as downloads; links to anything
        # outside the program open in the examiner's own browser.
        settings_["ALLOW_DOWNLOADS"] = True
        settings_["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    try:
        window = webview.create_window(title, address, width=1500, height=950,
                                       resizable=True, min_size=(1024, 640),
                                       text_select=True)
        events = getattr(window, "events", None)
        if events is not None and hasattr(events, "closing"):
            events.closing += _closing_guard(window, webview)
        print("Opening in its own window. Closing it -- or this console -- "
              "ends the program.", flush=True)
        WINDOW_STATE.update(mode="window", closed=False)
        threading.Thread(target=_keep_title, args=(window,), daemon=True,
                         name="window-title").start()
        try:
            webview.start(private_mode=False)
        finally:
            WINDOW_STATE["closed"] = True
    except Exception as exc:  # noqa: BLE001 - no WebView2, no toolkit
        WINDOW_STATE["mode"] = "browser (the window would not open)"
        print(f"The window would not open ({str(exc)[:160]}). Opening the "
              f"browser instead; this console keeps the program running.",
              flush=True)
        webbrowser.open(address)
        try:
            while server.is_alive():
                server.join(1.0)
        except KeyboardInterrupt:
            pass
        return True
    # The window is closed: anything still running is stopped by the guard.
    stop_running_jobs(wait=5.0)
    return True


def serve(flask_app, host: str, port: int, quiet: bool = False) -> None:
    """Run the web server, preferring waitress over Flask's own.

    Flask's built-in server prints "This is a development server. Do not use
    it in a production deployment." That warning is about exposing it to the
    internet: it is single-threaded by default, has no request limits, and
    was never hardened for hostile traffic. Bound to 127.0.0.1 on an
    examiner's own machine that is not a security problem -- but it does
    stall when several thumbnails are requested at once, which a gallery does
    constantly.

    Waitress is a small pure-Python WSGI server with neither limitation. When
    it is installed it is used, the warning disappears and galleries load
    faster. When it is not, Flask's server still works.
    """
    try:
        from waitress import serve as waitress_serve
    except ImportError:
        print("Serving with Flask's built-in server, which prints a warning")
        print("about production use. Bound to this machine that is not a")
        print("concern; 'pip install waitress' removes it and loads galleries")
        print("faster.\n")
        # Its own name, as waitress is given below: which server and which
        # Python this is, is nobody's business but the console's.
        from werkzeug.serving import WSGIRequestHandler
        WSGIRequestHandler.server_version = "Forensic Media Extractor"
        WSGIRequestHandler.sys_version = ""
        flask_app.run(host=host, port=port, debug=False)
        return
    # A gallery asks for a few hundred thumbnails at once, and some of those
    # requests are slow on purpose -- converting a HEIC, decoding video
    # frames, reading a file off an evidence drive. Eight threads is enough
    # for the browser's own six-connection limit and not enough for the
    # background work that overlaps it, which is what "Task queue depth"
    # reports: requests waiting for a free thread. It is a queue, not an
    # error, but there is no reason to make people watch it.
    threads = max(16, min(48, (os.cpu_count() or 4) * 4))
    waitress_serve(flask_app, host=host, port=port, threads=threads,
                   channel_timeout=120, ident="Forensic Media Extractor")


def main() -> None:
    global DEFAULT_IMAGE_PATH
    ap = argparse.ArgumentParser(description="GUI for the forensic media extractor")
    ap.add_argument("-i", "--image", default="", help="pre-fill the image path")
    ap.add_argument("-o", "--output", default="",
                    help="folder to write results into (default: media_out/ "
                         "beside this script). Each run gets its own "
                         "subfolder inside it")
    ap.add_argument("--port", type=int, default=5001)
    ap.add_argument("--host", default="127.0.0.1",
                    help="bind address (leave as localhost unless you know why)")
    ap.add_argument("--window", action="store_true",
                    help="open in a window of its own (the default when "
                         "pywebview is installed, as it is in the Windows "
                         "build)")
    ap.add_argument("--browser", action="store_true",
                    help="open in a browser tab instead of a window of its own")
    ap.add_argument("--app", dest="app_window", action="store_true",
                    help="open the interface in a window of its own: Chrome "
                         "or Edge with a separate profile, no extensions and "
                         "nothing else competing for memory. The same engine, "
                         "but nothing in the page except this program")
    ap.add_argument("--no-browser", action="store_true",
                    help="do not open a browser window automatically")
    ap.add_argument("--doctor", action="store_true",
                    help="report which media_core.py is actually being loaded, "
                         "list any other copies on disk, and exit")
    args = ap.parse_args()

    if args.doctor:
        try:
            doctor()
        except BrokenPipeError:  # piping into head/less closes stdout early
            os._exit(0)
        return

    # The console's lines kept from here on -- the banner below included --
    # for Help → Copy diagnostics (v2026.12.349).
    from fme.web import diagnostics
    diagnostics.install()
    _start_sqlwatch()

    DEFAULT_IMAGE_PATH = os.path.abspath(args.image) if args.image else ""
    request_guard.allow(app, args.host)
    access_key = ""
    if request_guard._hostname(args.host) not in request_guard.LOOPBACK:
        access_key = request_guard.require_key(app)
        print(f"Listening on {args.host}, so other machines can reach this "
              f"program. It answers only requests carrying this run's access "
              f"key -- open the address below, which carries it -- and only "
              f"for localhost, the address given to --host and the names in "
              f"FME_ALLOWED_HOSTS "
              f"({os.environ.get('FME_ALLOWED_HOSTS') or 'none set'}).",
              file=sys.stderr)
    if args.output:
        try:
            set_output_root(args.output)
        except (OSError, PermissionError) as exc:
            print(f"Cannot use {args.output} for output: {exc}", file=sys.stderr)
            return
    # Bound to every address, the browser on this machine still reaches it
    # as localhost; "0.0.0.0" is not a name it is asked by.
    shown_host = "127.0.0.1" if args.host.strip() in request_guard.WILDCARD else args.host
    url = f"http://{shown_host}:{args.port}" + (f"/?key={access_key}" if access_key else "")
    print(f"Forensic Media Extractor {media_core.RELEASE} — {url}")
    mixed = media_core.mixed_install()
    if mixed:
        print(f"\n  WARNING: {mixed}\n")
    print(f"media_gui {__version__} | media_core {CORE_VERSION} "
          f"({getattr(media_core, '__file__', '?')})")
    print(f"Engine: {media_core._engine_description()}")
    space = output_space(OUT_ROOT)
    print(f"Output: {OUT_ROOT} ({space.get('free_human', '?')} free)")
    if CORE_WARNING:
        print(f"\n  ** {CORE_WARNING}\n     Run: python3 media_gui.py --doctor\n")
    print("Press Ctrl-C to quit.")
    mode = launch_mode(args, _webview_importable())
    if mode == "window":
        if serve_in_window(app, args.host, args.port,
                           f"Forensic Media Extractor {media_core.RELEASE}",
                           url=url):
            return
        print("A window needs pywebview: pip install pywebview. "
              "Opening a browser instead.\n")
        mode = "browser"
    if mode in ("browser", "app"):
        if mode == "app":
            def open_window():
                result = open_as_app(url)
                if result["ok"]:
                    print(f"  opened in its own window: "
                          f"{os.path.basename(result['browser'])}")
                    print(f"  (a separate profile, no extensions: {result['profile']})")
                else:
                    print(f"  {result['error']} Opening the usual browser instead.")
                    webbrowser.open(url)
            threading.Timer(1.0, open_window).start()
        else:
            threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    serve(app, args.host, args.port)


def _webview_importable() -> bool:
    try:
        import importlib.util
        return importlib.util.find_spec("webview") is not None
    except (ImportError, ValueError):
        return False


def launch_mode(args, webview_available: bool) -> str:
    """How the interface is shown: "window", "browser", "app" or "none".

    A window of its own is the default when pywebview is there (v2026.12.348);
    --browser or --app asks for a browser, --no-browser for nothing (a
    server for another machine, or a test). --window asks for the window
    even where it is not the default.
    """
    if args.no_browser:
        return "none"
    if getattr(args, "app_window", False):
        return "app"
    if getattr(args, "browser", False):
        return "browser"
    if args.window or webview_available:
        return "window"
    return "browser"


if __name__ == "__main__":
    main()


CONVERTIBLE = {"heic", "heif", "hif", "tif", "tiff", "psd", "dng", "cr2",
               "cr3", "nef", "arw", "orf", "rw2", "raf", "srw", "pef", "jp2",
               "jxr", "jxl", "pcx", "tga", "dds", "icns", "webp", "avif",
               "ktx"}
THUMB_EDGE = 360          # what a gallery tile actually needs


# The routes that live in their own files now. Imported last, so every
# name they bind from this module already exists.
# The FFmpeg named in Settings, and what it can do asked once now, in the
# background: asking means opening each NVIDIA card, which should not be the
# first page's wait (fme/engines/gpu_video.py).
try:
    from fme.engines import gpu_video as _gpu_video
    _gpu_video.configure(settings.load().get("ffmpeg_path", ""))
    threading.Thread(target=_gpu_video.info, daemon=True, name="ffmpeg-probe").start()
except Exception:  # noqa: BLE001 - video then decodes as it did, on OpenCV
    pass

from fme.web import routes_case  # noqa: E402,F401
from fme.web import routes_media  # noqa: E402,F401
from fme.web import routes_setup  # noqa: E402,F401
from fme.web import routes_store      # noqa: E402,F401  (registers routes)
from fme.web import routes_apps  # noqa: E402,F401
from fme.web import routes_report  # noqa: E402,F401
