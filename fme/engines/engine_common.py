"""
engine_common.py -- Shared by every part of the engine: constants, the optional third-party
modules, the progress-note and cancel helpers.

Split out of media_core.py in v2026.11.314, statement for statement: the
code below is what media_core held, unchanged. media_core re-exports every
name, so ``media_core.X`` still works for callers. **A test that patches a
name must patch it in the module that looks it up** -- patching media_core.X
does not reach code here (tests/test_patch_targets.py checks).
"""

from __future__ import annotations

import logging
import re
import os


try:
    from fme.engines import db_extract
except ImportError:  # pragma: no cover
    db_extract = None

try:
    from fme.engines import fat32_core
except ImportError:  # pragma: no cover - standalone use outside the package
    fat32_core = None

try:
    import pytsk3
except ImportError:  # pragma: no cover
    pytsk3 = None

try:
    import pyewf
except ImportError:  # pragma: no cover
    pyewf = None

try:
    import pyvmdk
except ImportError:  # pragma: no cover
    pyvmdk = None

try:
    import pyvhdi
except ImportError:  # pragma: no cover
    pyvhdi = None

try:
    import pyqcow
except ImportError:  # pragma: no cover
    pyqcow = None


LOG = logging.getLogger("fme")

KIB = 1024
MIB = 1024 * KIB
GIB = 1024 * MIB

# How deep a folder walk goes, for every reader. TSK's walk stopped at 64
# and the FAT fallback at 32, both without a word, so files 33 to 64 levels
# down were named by one reader and not the other and the cross-check
# between them showed a difference that came from the limits. One limit
# now, and a folder past it is counted (fs_dirs_too_deep) and logged.
WALK_DEPTH_LIMIT = 64


def _too_deep(stats, path: str) -> None:
    """Count, and say once per run, a folder the walk did not go into."""
    if stats is None:
        return
    stats["fs_dirs_too_deep"] = stats.get("fs_dirs_too_deep", 0) + 1
    if stats["fs_dirs_too_deep"] == 1:
        LOG.warning("Folders more than %d levels deep were not walked "
                    "(first: %s); a carve still reaches their files' "
                    "content, without names.", WALK_DEPTH_LIMIT, path)

# Caps applied per category when a parser cannot determine a real length.
MAX_IMAGE_DEFAULT = 128 * MIB
MAX_VIDEO_DEFAULT = 4 * GIB


# ==========================================================================
# SECTION 6 -- Carving engine
# ==========================================================================
class Canceled(Exception):
    """Raised when a caller's cancel_cb asks for the run to stop."""


class SourceUnavailable(Canceled):
    """The evidence stopped answering part way through a run -- a USB or
    network drive that dropped or slept ("The device is not ready").

    A Canceled, so every phase's `except Canceled: raise` lets it through
    and the run ends as an interrupted one: what was recovered is kept, and
    nothing after it runs against a drive that is not there (v2026.11.344).
    """


# The names a multi-file acquisition's other files take beside its first,
# by family: E01/E02../EAA.., Ex01, L01, Lx01, S01; split raw .001; and .aa.
# A sibling counts only if it is of the evidence's own family -- "disk.dd"
# has none, so a "disk.db" beside it, held open by another program, is not
# the evidence and must not stop a run that can read it.
_SEGMENT_FAMILIES = (
    re.compile(r"^(?P<stem>.+)\.(?P<fam>[ELS]x?)(?:\d{2}|[A-Z]{2})$", re.IGNORECASE),
    re.compile(r"^(?P<stem>.+)\.(?P<fam>)\d{3}$"),
    re.compile(r"^(?P<stem>.+)\.(?P<fam>)[a-z]{2}$"),
)


def _segment_family(name: str):
    """(pattern, stem, family letters) of a segment name, or None."""
    for pattern in _SEGMENT_FAMILIES:
        found = pattern.match(name)
        if found:
            return pattern, found.group("stem"), found.group("fam").lower()
    return None


def unreachable_source(image_path: str) -> str:
    """Why the evidence cannot be read now, or "" when it can.

    Every file of the acquisition -- each segment beside an E01 or a .001 --
    is opened and its first byte read: a drive that has dropped fails on the
    first that is not cached, and a sleeping one is woken, which is the
    point. A folder given as the source is listed instead.
    """
    if not image_path:
        return ""
    # A physical drive reads only whole sectors -- a 1-byte read of
    # \\.\PhysicalDrive1 fails on Windows however healthy it is -- so it
    # is asked for a whole 4 KiB at its start, which any sector size divides.
    raw_device = image_path.startswith(("\\\\.\\", "//./", "/dev/"))
    try:
        if raw_device:
            with open(image_path, "rb", buffering=0) as fh:
                fh.read(4096)
            return ""
        if os.path.isdir(image_path):
            os.listdir(image_path)
            return ""
        folder = os.path.dirname(os.path.abspath(image_path))
        name = os.path.basename(image_path)
        paths = [image_path]
        family = _segment_family(name)
        lettered = family is not None and family[0] is _SEGMENT_FAMILIES[2]
        # Two letters is a split set only when it starts at .aa; otherwise
        # it is an ordinary extension (.dd, .db) and the file stands alone.
        if family and (not lettered or os.path.isfile(
                os.path.join(folder, family[1] + ".aa"))):
            pattern, stem, fam = family
            for other in os.listdir(folder):
                found = pattern.match(other) if other != name else None
                if found and found.group("stem") == stem \
                        and found.group("fam").lower() == fam:
                    paths.append(os.path.join(folder, other))
        for path in paths:
            with open(path, "rb") as fh:
                fh.read(1)
    except OSError as exc:
        where = getattr(exc, "filename", None) or image_path
        return f"{where}: {exc.strerror or exc}"
    return ""


def _check_cancel(cancel_cb) -> None:
    if cancel_cb is not None and cancel_cb():
        raise Canceled()
