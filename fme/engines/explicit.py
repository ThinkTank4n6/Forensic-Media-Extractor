"""
explicit.py -- the NudeNet add-on: a trained detector of exposed body
regions, downloaded by the examiner, never shipped with the program.

Screening's skin-tone proportion is arithmetic over colors and knows
nothing about what a picture shows (screening.py). NudeNet is a trained
object detector -- YOLOv8n at 320 x 320, from notAI-tech's NudeNet 3 --
that finds and labels regions such as an exposed breast or exposed
genitalia, each with a confidence. That is a far better signal for
ordering a backlog. It is still a model:

* **A lead, never a finding.** It misses things -- small, partial, unusual
  angles, poor light, drawings -- and it labels things wrongly. It
  categorizes nothing: an examiner grades. Every result carries
  models.LEAD.
* **Not trained for this work.** Its training data were adult images. How
  it performs on the material an examiner is looking for is not known, and
  must not be assumed.

**Why it is an add-on.** The package says MIT. Its v3 models were trained
with Ultralytics YOLOv8, which is AGPL-3.0, and whether that reaches the
weights is disputed. FME is MIT-licensed, so it does not carry the model:
the examiner installs it, either from the nudenet wheel on PyPI (the
program can fetch it, checked against PyPI's published SHA-256) or from a
.whl or .onnx file they copied in. What is installed is recorded -- the
file's SHA-256, where it came from, when -- and every scored picture is
kept with the SHA-256 of the model that scored it, so a result can be
traced to the exact model.

The model is checked by what it is, not by name: one 3-channel square
input, one output of 4 box values and 18 class scores per candidate. A file
that is not that is refused.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import io
import json
import os
import shutil
import threading
import zipfile
from typing import Optional

from fme.engines.engine_common import LOG

# NudeNet 3's classes, in the order of the model's outputs.
LABELS = [
    "FEMALE_GENITALIA_COVERED", "FACE_FEMALE", "BUTTOCKS_EXPOSED",
    "FEMALE_BREAST_EXPOSED", "FEMALE_GENITALIA_EXPOSED", "MALE_BREAST_EXPOSED",
    "ANUS_EXPOSED", "FEET_EXPOSED", "BELLY_COVERED", "FEET_COVERED",
    "ARMPITS_COVERED", "ARMPITS_EXPOSED", "FACE_MALE", "BELLY_EXPOSED",
    "MALE_GENITALIA_EXPOSED", "ANUS_COVERED", "FEMALE_BREAST_COVERED",
    "BUTTOCKS_COVERED",
]
# The regions that put a picture at the front of a backlog.
EXPOSED = frozenset({"FEMALE_GENITALIA_EXPOSED", "MALE_GENITALIA_EXPOSED",
                     "FEMALE_BREAST_EXPOSED", "BUTTOCKS_EXPOSED", "ANUS_EXPOSED"})

CANDIDATE = 0.20     # a candidate box is kept at this confidence or above
NMS_OVERLAP = 0.45
# Bands of the highest exposed-region confidence, for the gallery's filter.
# "None above 35%", not "None detected": a weaker candidate may well have
# been there, and the band must not read as the picture being clear.
BANDS = [
    (0.60, "Exposed region detected"),
    (0.35, "Possible exposed region"),
    (0.0, "None above 35%"),
]

# The PyPI release the program fetches, when asked to.
PYPI_PACKAGE, PYPI_VERSION = "nudenet", "3.4.2"
PYPI_JSON = f"https://pypi.org/pypi/{PYPI_PACKAGE}/{PYPI_VERSION}/json"
MODEL_IN_WHEEL = "nudenet/320n.onnx"
ADDON = "nudenet"
MODEL_FILE = "320n.onnx"
RECORD_FILE = "addon.json"
MAX_DOWNLOAD = 64 << 20


class AddonError(Exception):
    """The add-on could not be installed; the message says why."""


def band_of(score: Optional[float]) -> str:
    if score is None:
        return "Could not be read"
    for floor, name in BANDS:
        if score >= floor:
            return name
    return BANDS[-1][1]


# ---------------------------------------------------------------------------
# Where it lives, and what is there
# ---------------------------------------------------------------------------
def addon_dir(state_dir: str) -> str:
    return os.path.join(state_dir, "addons", ADDON)


def status(state_dir: str) -> dict:
    """What is installed: {"installed", "path", "sha256", "source", ...}."""
    folder = addon_dir(state_dir)
    path = os.path.join(folder, MODEL_FILE)
    record = {}
    try:
        with open(os.path.join(folder, RECORD_FILE), encoding="utf-8") as fh:
            record = json.load(fh)
    except (OSError, ValueError):
        record = {}
    if not os.path.isfile(path):
        return {"installed": False, "path": "", "why": "not installed",
                "pypi": f"{PYPI_PACKAGE} {PYPI_VERSION}"}
    digest = _sha256_file(path)
    if record.get("sha256") and record["sha256"] != digest:
        return {"installed": False, "path": path,
                "why": "the installed model is not the file that was installed "
                       "(its SHA-256 changed); install it again",
                "pypi": f"{PYPI_PACKAGE} {PYPI_VERSION}"}
    return {"installed": True, "path": path, "sha256": digest,
            "bytes": os.path.getsize(path), "source": record.get("source", ""),
            "installed_at": record.get("installed_at", ""),
            "input_size": record.get("input_size", 320), "why": "",
            "pypi": f"{PYPI_PACKAGE} {PYPI_VERSION}"}


def _sha256_file(path: str) -> str:
    found = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            found.update(block)
    return found.hexdigest()


# ---------------------------------------------------------------------------
# Installing
# ---------------------------------------------------------------------------
def _model_bytes_from(path: str) -> bytes:
    """The ONNX model in a .onnx file, or inside a nudenet .whl."""
    if not os.path.isfile(path):
        raise AddonError(f"There is no file at {path}.")
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as wheel:
            names = [n for n in wheel.namelist() if n.endswith(".onnx")]
            name = MODEL_IN_WHEEL if MODEL_IN_WHEEL in names else (names[0] if len(names) == 1 else "")
            if not name:
                raise AddonError("That archive does not hold NudeNet's 320n.onnx "
                                 f"(it holds {len(names)} .onnx file(s)).")
            info = wheel.getinfo(name)
            if info.file_size > MAX_DOWNLOAD:
                raise AddonError("The model in that archive is far larger than NudeNet's.")
            return wheel.read(name)
    if os.path.getsize(path) > MAX_DOWNLOAD:
        raise AddonError("That file is far larger than NudeNet's model.")
    with open(path, "rb") as fh:
        return fh.read()


def _shape_check(model: bytes) -> int:
    """The model's input size, if it is the shape NudeNet's is; else raises."""
    try:
        import onnxruntime as ort
        import numpy as np
    except ImportError as exc:
        raise AddonError("The add-on needs ONNX Runtime and NumPy, which this "
                         f"installation does not have ({exc}).") from exc
    try:
        session = ort.InferenceSession(model, providers=["CPUExecutionProvider"])
    except Exception as exc:  # noqa: BLE001 - not a model ONNX Runtime will load
        raise AddonError(f"That is not a model ONNX Runtime will load: {str(exc)[:160]}") from exc
    inputs, outputs = session.get_inputs(), session.get_outputs()
    if len(inputs) != 1 or len(outputs) < 1:
        raise AddonError("That model does not have NudeNet's one input and output.")
    shape = list(inputs[0].shape)
    size = next((d for d in shape[2:] if isinstance(d, int) and d > 0), 320)
    if len(shape) != 4 or shape[1] not in (3, "3"):
        raise AddonError(f"That model's input is {shape}, not a 3-channel picture.")
    try:
        result = session.run(None, {inputs[0].name: np.zeros((1, 3, size, size), np.float32)})
    except Exception as exc:  # noqa: BLE001
        raise AddonError(f"That model would not run on a blank picture: {str(exc)[:160]}") from exc
    out = result[0]
    if out.ndim != 3 or out.shape[1] != 4 + len(LABELS):
        raise AddonError(f"That model's output is {list(out.shape)}, not NudeNet's "
                         f"4 box values and {len(LABELS)} classes per candidate.")
    return int(size)


def install_file(state_dir: str, path: str, source: str = "") -> dict:
    """Install the model from a .onnx file or a nudenet .whl the examiner has."""
    model = _model_bytes_from(path)
    return _install(state_dir, model, source or f"the file {os.path.abspath(path)}")


_install_lock = threading.Lock()


def _write_atomically(folder: str, name: str, data: bytes) -> None:
    import tempfile
    handle, part = tempfile.mkstemp(dir=folder, prefix=name + ".", suffix=".part")
    try:
        with os.fdopen(handle, "wb") as fh:
            fh.write(data)
        os.replace(part, os.path.join(folder, name))
    except BaseException:
        try:
            os.unlink(part)
        except OSError:
            pass
        raise


def _install(state_dir: str, model: bytes, source: str) -> dict:
    size = _shape_check(model)
    folder = addon_dir(state_dir)
    os.makedirs(folder, exist_ok=True)
    record = {"sha256": hashlib.sha256(model).hexdigest(), "bytes": len(model),
              "source": source, "input_size": size,
              "installed_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")}
    # One install at a time: two at once could leave one's model beside the
    # other's record, and status() would then refuse both.
    with _install_lock:
        _write_atomically(folder, MODEL_FILE, model)
        _write_atomically(folder, RECORD_FILE,
                          json.dumps(record, indent=1).encode("utf-8"))
    LOG.info("NudeNet add-on installed: %s (SHA-256 %s) from %s",
             os.path.join(folder, MODEL_FILE), record["sha256"], source)
    return status(state_dir)


def download(state_dir: str, opener=None) -> dict:
    """Fetch the nudenet wheel from PyPI, check it against PyPI's SHA-256,
    and install the model inside it. `opener` stands in for urlopen in tests."""
    import urllib.request
    opener = opener or (lambda url: urllib.request.urlopen(url, timeout=60))
    try:
        with opener(PYPI_JSON) as answer:
            release = json.loads(answer.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - offline is the common case
        raise AddonError(
            f"PyPI could not be reached ({str(exc)[:120]}). On a machine with no "
            f"internet, download {PYPI_PACKAGE}-{PYPI_VERSION}-py3-none-any.whl from "
            f"pypi.org elsewhere and install it from the file.") from exc
    wheel = next((u for u in release.get("urls", [])
                  if u.get("packagetype") == "bdist_wheel"
                  and u.get("filename", "").endswith(".whl")), None)
    if not wheel or not (wheel.get("digests") or {}).get("sha256"):
        raise AddonError("PyPI did not list a wheel with a SHA-256 for "
                         f"{PYPI_PACKAGE} {PYPI_VERSION}.")
    if int(wheel.get("size") or 0) > MAX_DOWNLOAD:
        raise AddonError("PyPI lists a wheel far larger than NudeNet's.")
    with opener(wheel["url"]) as answer:
        data = answer.read(MAX_DOWNLOAD + 1)
    if len(data) > MAX_DOWNLOAD:
        raise AddonError("The download is far larger than NudeNet's wheel.")
    digest = hashlib.sha256(data).hexdigest()
    if digest != wheel["digests"]["sha256"]:
        raise AddonError("The downloaded wheel does not match the SHA-256 PyPI "
                         "publishes for it, so nothing was installed.")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            model = archive.read(MODEL_IN_WHEEL)
    except (zipfile.BadZipFile, KeyError) as exc:
        raise AddonError(f"The wheel does not hold {MODEL_IN_WHEEL}.") from exc
    return _install(state_dir, model,
                    f"PyPI {wheel.get('filename')} (SHA-256 {digest})")


def remove(state_dir: str) -> dict:
    shutil.rmtree(addon_dir(state_dir), ignore_errors=True)
    return status(state_dir)


# ---------------------------------------------------------------------------
# Running it
# ---------------------------------------------------------------------------
class Model:
    """The installed model, read once: its bytes' SHA-256, and a session
    made from those same bytes, so the hash kept with a score is the hash of
    the model that made it, whatever happens to the file meanwhile."""

    def __init__(self, data: bytes):
        import onnxruntime as ort
        self.sha256 = hashlib.sha256(data).hexdigest()
        options = None
        try:
            options = ort.SessionOptions()
            # Screening runs several pictures at once; each session run
            # taking every core as well oversubscribes the processor.
            options.intra_op_num_threads = 2
        except Exception:  # noqa: BLE001 - a stand-in without options
            options = None
        try:
            self.session = (ort.InferenceSession(data, options, providers=["CPUExecutionProvider"])
                            if options is not None else
                            ort.InferenceSession(data, providers=["CPUExecutionProvider"]))
        except TypeError:
            self.session = ort.InferenceSession(data, providers=["CPUExecutionProvider"])
        feed = self.session.get_inputs()[0]
        self.input_name = feed.name
        self.size = next((d for d in list(feed.shape)[2:]
                          if isinstance(d, int) and d > 0), 320)


def load(path: str) -> Model:
    """Read the model file once (explicit.Model). Run on the processor:
    YOLOv8n at 320 x 320 is a few milliseconds a picture there, and a card
    would be busy with the content model."""
    with open(path, "rb") as fh:
        return Model(fh.read())


def _letterbox(picture, size: int):
    """RGB picture -> (1, 3, size, size) float input, scale, left, top."""
    import cv2
    import numpy as np
    height, width = picture.shape[:2]
    scale = size / max(height, width)
    new_w, new_h = max(1, round(width * scale)), max(1, round(height * scale))
    resized = cv2.resize(picture, (new_w, new_h), interpolation=cv2.INTER_AREA)
    canvas = np.zeros((size, size, 3), dtype=np.uint8)
    left, top = (size - new_w) // 2, (size - new_h) // 2
    canvas[top:top + new_h, left:left + new_w] = resized
    blob = canvas.astype(np.float32).transpose(2, 0, 1)[None] / 255.0
    return blob, scale, left, top


def detect(path: str, model) -> Optional[list]:
    """Every region found in one picture -- [{"label", "score", "box"}] --
    or None when the picture could not be read. `model`, a Model or a path."""
    from fme.engines import imaging
    return detect_array(imaging.read_array(path), model)   # HEIC and textures too


def detect_array(picture, model) -> Optional[list]:
    """detect() for a picture already decoded (BGR, as OpenCV reads it)."""
    import cv2
    import numpy as np

    if picture is None or not getattr(picture, "size", 0):
        return None
    if isinstance(model, str):
        model = load(model)
    if picture.ndim == 2:
        picture = cv2.cvtColor(picture, cv2.COLOR_GRAY2BGR)
    picture = cv2.cvtColor(np.ascontiguousarray(picture[:, :, :3]), cv2.COLOR_BGR2RGB)
    blob, scale, left, top = _letterbox(picture, model.size)
    rows = np.squeeze(model.session.run(None, {model.input_name: blob})[0]).T   # (N, 22)
    if rows.ndim != 2 or rows.shape[1] != 4 + len(LABELS):
        return None
    scores = rows[:, 4:]
    best = scores.argmax(axis=1)
    confidence = scores[np.arange(len(rows)), best]
    keep = confidence >= CANDIDATE
    if not keep.any():
        return []
    rows, best, confidence = rows[keep], best[keep], confidence[keep]
    boxes = []
    for cx, cy, w, h in rows[:, :4]:
        x = (cx - w / 2 - left) / scale
        y = (cy - h / 2 - top) / scale
        boxes.append([int(round(x)), int(round(y)),
                      int(round(w / scale)), int(round(h / scale))])
    picked = cv2.dnn.NMSBoxes(boxes, confidence.astype(float).tolist(),
                              CANDIDATE, NMS_OVERLAP)
    picked = np.array(picked).reshape(-1) if len(picked) else []
    return [{"label": LABELS[int(best[i])], "score": round(float(confidence[i]), 4),
             "box": boxes[int(i)]} for i in picked]


def summarize(found: Optional[list]) -> dict:
    """One picture's result for the case: the highest exposed-region
    confidence, its band, and the labels found at 0.35 or above."""
    if found is None:
        return {"explicit": None, "explicit_band": band_of(None), "explicit_labels": []}
    exposed = [f["score"] for f in found if f["label"] in EXPOSED]
    top = max(exposed) if exposed else 0.0
    labels = sorted({f["label"] for f in found if f["score"] >= 0.35})
    return {"explicit": round(top, 4), "explicit_band": band_of(top),
            "explicit_labels": labels}
