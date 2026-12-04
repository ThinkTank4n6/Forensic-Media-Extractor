"""
diagnostics.py -- the console's last lines, kept in memory, for "Copy
diagnostics" (v2026.12.349).

When something went wrong, the examiner was asked to copy lines out of the
console window: scroll back, select, hope the line that mattered was still
there. The console's output is now also kept here, the last couple of
thousand lines, and the page's Help → Copy diagnostics puts the last 200 of
them on the clipboard with what the program is doing right now.

Nothing is written anywhere and nothing is sent: the text goes to the
clipboard of the examiner who asked, who decides where it goes. It can hold
case paths and evidence names -- the console does -- and the page says so.
"""

from __future__ import annotations

import collections
import io
import logging
import os
import platform
import re
import sys
import threading
import time

KEEP = 2000
_lines: collections.deque = collections.deque(maxlen=KEEP)
_lock = threading.Lock()
_installed = False


class _Tee(io.TextIOBase):
    """A console stream that also keeps what passes through it, by line."""

    def __init__(self, inner, name: str):
        self._inner = inner
        self._name = name
        self._partial = ""

    def write(self, text) -> int:
        if not isinstance(text, str):
            text = str(text)
        try:
            written = self._inner.write(text) if self._inner is not None else len(text)
        except Exception:  # noqa: BLE001 - a closed console must not stop the program
            written = len(text)
        with _lock:
            text = self._partial + text
            *whole, self._partial = text.split("\n")
            stamp = time.strftime("%H:%M:%S")
            for line in whole:
                _lines.append(f"{stamp} {_as_shown(line)}")
            # A progress line redrawn with "\r" and never ended: only what
            # the console shows now is kept.
            # Not stripped first: "x\r" leaves nothing, so the next write
            # starts the line again as the console does.
            self._partial = self._partial.rsplit("\r", 1)[-1]
            if len(self._partial) > 4000:
                _lines.append(f"{stamp} {self._partial[-4000:]}")
                self._partial = ""
        return written

    def writable(self) -> bool:
        return True

    def flush(self) -> None:
        try:
            if self._inner is not None:
                self._inner.flush()
        except Exception:  # noqa: BLE001
            pass

    def isatty(self) -> bool:
        try:
            return bool(self._inner is not None and self._inner.isatty())
        except Exception:  # noqa: BLE001
            return False

    def fileno(self) -> int:
        if self._inner is None:
            raise OSError("no console")
        return self._inner.fileno()

    @property
    def encoding(self):
        return getattr(self._inner, "encoding", "utf-8")

    def __getattr__(self, name):
        return getattr(self._inner, name)


def _as_shown(line: str) -> str:
    """A line as the console shows it: what follows the last carriage
    return, which redraws the line in place."""
    line = line.rstrip("\r")
    return line.rsplit("\r", 1)[-1]


# An access key in an address -- the program prints one when it listens
# beyond this machine -- is never put on the clipboard (v2026.12.349 review).
_SECRETS = re.compile(r"(?i)\b(key|token|password)=([^&\s]+)")


def redact(text: str) -> str:
    return _SECRETS.sub(lambda m: f"{m.group(1)}=[removed]", text)


def install() -> None:
    """Keep what the console shows from now on. Once per process."""
    global _installed
    if _installed:
        return
    _installed = True
    out, err = sys.stdout, sys.stderr
    sys.stdout = _Tee(out, "out")
    sys.stderr = _Tee(err, "err")
    originals = {id(out): sys.stdout, id(err): sys.stderr}
    # A log handler made before this holds the old stream; point it here.
    for logger in [logging.getLogger()] + [
            logging.getLogger(n) for n in list(logging.root.manager.loggerDict)]:
        for handler in getattr(logger, "handlers", []):
            stream = getattr(handler, "stream", None)
            if stream is not None and id(stream) in originals:
                try:
                    handler.setStream(originals[id(stream)])
                except Exception:  # noqa: BLE001
                    pass


def last(count: int = 200) -> list:
    with _lock:
        lines = list(_lines)
    return lines[-count:]


def report(state: dict, count: int = 200) -> str:
    """The text Copy diagnostics puts on the clipboard."""
    head = [
        "Forensic Media Extractor diagnostics",
        f"taken     : {time.strftime('%Y-%m-%d %H:%M:%S %Z')}",
        f"release   : {state.get('release', '?')}",
        f"python    : {platform.python_version()} ({sys.executable})",
        f"system    : {platform.platform()}",
        f"frozen    : {bool(getattr(sys, 'frozen', False))}",
        f"cpus      : {os.cpu_count()}",
    ]
    for key in ("state_dir", "output_root", "window"):
        if key in state:
            head.append(f"{key:<10}: {state[key]}")
    body = []
    for job in state.get("jobs") or []:
        body.append("job       : " + ", ".join(f"{k}={v}" for k, v in job.items()))
    for opening in state.get("opening") or []:
        body.append("opening   : " + ", ".join(f"{k}={v}" for k, v in opening.items()))
    lines = last(count)
    tail = [f"--- the console's last {len(lines)} line(s) ---"] + (
        lines or ["(nothing yet -- the console has printed nothing since the "
                  "program started, or this copy was not started from the "
                  "console)"])
    return redact("\n".join(head + body + [""] + tail) + "\n")
