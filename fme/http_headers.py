# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Christopher A. Tankelewicz (ThinkTank4n6)
"""The headers every reply from an FME web server carries.

One list for the interface (fme/web) and the hash server (fme/review),
which may not import each other.
"""
from __future__ import annotations

# Sent with every reply (v2026.12.351). Each closes one way a page on
# another site, or a file recovered from evidence, could make use of this
# server through the examiner's browser:
#   nosniff            a reply is only ever what its Content-Type says
#   X-Frame-Options    no page can show this one inside itself
#   Referrer-Policy    an address here (a case folder, a hash) is never
#                      sent to another site as the page a click came from
#   Cross-Origin-*     another site cannot load a picture from here into
#                      its own page, or keep a handle on this window
#   Permissions-Policy the page never asks for a camera, microphone or place
HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": ("camera=(), microphone=(), geolocation=(), "
                           "payment=(), usb=(), serial=(), bluetooth=(), "
                           "display-capture=()"),
}

# What a browser may keep. A reply made from a case -- a picture, a frame,
# a list of file names -- is not written to the browser's own cache, which
# is a folder in the examiner's Windows account that outlives the case and
# is cleared by nobody: a graded picture's thumbnail stayed there after the
# case was archived. The case folder already keeps every rendering
# (_previews), and reading one back is a local file read.
NO_STORE = "no-store"


def harden(response, evidence: bool = False):
    """Add the headers every reply carries; returns the reply."""
    for name, value in HEADERS.items():
        response.headers.setdefault(name, value)
    if evidence or "Cache-Control" not in response.headers:
        response.headers["Cache-Control"] = NO_STORE
        response.headers.pop("Expires", None)
    return response
