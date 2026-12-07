"""
screening.py -- a triage signal, deliberately not a nudity classifier.

Griffeye's nudity levels come from a trained classifier. This is not that,
and calling it that would be the dangerous kind of wrong: an examiner who
believes a machine has judged nudity will look less carefully at what it
scored low.

What this measures is **the proportion of a picture in a broad skin-tone
band**, plus **how many faces a detector finds**. Both are arithmetic over
pixels. Neither knows what it is looking at.

That proportion is useful anyway, for one job: ordering a backlog. In a
hundred and sixty thousand recovered files, looking at the ones with a high
skin-tone proportion first surfaces relevant material sooner than looking at
them in the order they were carved. That is its whole value.

What it is not, stated plainly because a number in a column invites being
read as a verdict:

* **A low score is not "cleared."** A clothed child, a dark or blown-out
  photograph, a small subject in a large frame and a picture of a face all
  score low. So does anything the decoder could not read.
* **A high score is not "nudity."** Sand, wood, brick, a close-up of a face,
  a dog, a sunset and a hand all sit in the skin-tone band.
* **It is biased by lighting, and less than it was by skin tone.** Until
  v2026.12.348 the rule (a YCbCr band and "red above 95") left out the
  darkest and the lightest skin entirely: of the ten tones of the Monk Skin
  Tone scale it took in five, MST 4 to 8. The rule now works on hue,
  saturation and brightness, which stay in the same place for every tone,
  and takes in all ten (tests/test_screening_rule.py). It is still a color
  rule: a beige wall and pale skin are one color.
* **It categorizes nothing.** No file is ever graded by this. It sorts and
  filters; an examiner grades.

Faces are counted with YuNet, the face detector that ships with the program
(fme/models), and with OpenCV's old cascade only when YuNet cannot be used.
The cascade, which this used until v2026.12.348, misses turned, small and
partly hidden faces that YuNet finds. A count of zero means the detector
found none, which is not the same as there being none.

**The NudeNet add-on** (fme/engines/explicit.py), when the examiner has
installed it, adds a trained detector's finding of exposed body regions.
It is a model, not a color rule, and it is still a lead: see that module.

    python -m fme screen -o <run folder>
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import threading

if __package__ in (None, ""):  # pragma: no cover - only when run as a script
    import os as _os
    import sys as _sys
    _sys.path.insert(0, _os.path.dirname(_os.path.dirname(
        _os.path.dirname(_os.path.abspath(__file__)))))

from fme.engines import imaging

__version__ = "2.0.0"

# Which rule made a score, kept with every score: a case scored before
# v2026.12.348 has numbers from the old rule, and the two are not the same
# measurement.
RULE = "hsv-monk-2"

# Named for what they measure. The ranges are arbitrary divisions of a
# continuous number, chosen to spread a typical run across them rather than
# to mean anything in themselves.
BANDS = [
    (0.00, 0.08, "Very little skin tone"),
    (0.08, 0.20, "Low"),
    (0.20, 0.35, "Low–medium"),
    (0.35, 0.50, "Medium"),
    (0.50, 0.70, "Medium–high"),
    (0.70, 1.01, "High"),
]

SAMPLE = 160          # the longest side a picture is reduced to before counting
UNAVAILABLE = ("Screening needs Pillow: pip install pillow")


def available() -> bool:
    return imaging.PILLOW


def band_of(score: float) -> str:
    for low, high, name in BANDS:
        if low <= score < high:
            return name
    return BANDS[-1][2]


def skin_in_array(image) -> float:
    """skin_proportion for a picture already decoded (BGR or gray)."""
    import cv2
    import numpy as np
    if image.ndim == 2:
        image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    height, width = image.shape[:2]
    longest = max(height, width)
    if longest > SAMPLE:
        scale = SAMPLE / longest
        image = cv2.resize(image, (max(1, int(width * scale)), max(1, int(height * scale))),
                           interpolation=cv2.INTER_AREA)
    rgb = image[:, :, 2::-1].reshape(-1, 3).astype(np.float32)
    if rgb.size == 0:
        return 0.0
    return float(np.count_nonzero(skin_mask(rgb))) / len(rgb)


def skin_proportion(path: str) -> float:
    """The fraction of a picture inside a broad skin-tone band.

    The picture is reduced first: this is a proportion, and a thumbnail
    gives the same proportion as the original for a fraction of the work.
    """
    if not imaging.PILLOW:
        raise RuntimeError(UNAVAILABLE)
    from PIL import Image

    with imaging.open_image(path) as opened:
        image = opened.convert("RGB")
        image.thumbnail((SAMPLE, SAMPLE), Image.BILINEAR)
        try:
            import numpy as np
        except ImportError:  # pragma: no cover - numpy is a requirement
            flat = getattr(image, "get_flattened_data", None)
            pixels = list(flat() if flat else image.getdata())
            if not pixels:
                return 0.0
            return sum(map(_is_skin, pixels)) / len(pixels)
        rgb = np.asarray(image, dtype=np.float32).reshape(-1, 3)
    if rgb.size == 0:
        return 0.0
    return float(np.count_nonzero(skin_mask(rgb))) / len(rgb)


# The band, in hue, saturation and brightness. Skin's hue sits in one narrow
# range for every tone -- what changes from the lightest to the darkest is
# brightness, and a little saturation -- so a rule on hue holds across the
# Monk scale where a rule on chroma (YCbCr) or on "red above 95" left out
# the darkest and the lightest (tests/test_screening_rule.py).
HUE = (8.0, 50.0)          # degrees: orange-red to yellow-orange
SATURATION = (0.06, 0.75)  # not gray, and not a saturated paint or fruit
BRIGHTNESS = 0.12          # below this, hue is noise
SPREAD = 8.0               # max - min: JPEG noise on a gray is not a hue


def skin_mask(rgb):
    """Which rows of an N x 3 float array of RGB (0-255) are in the band."""
    import numpy as np
    r, g, b = rgb[:, 0], rgb[:, 1], rgb[:, 2]
    high = np.maximum(np.maximum(r, g), b)
    low = np.minimum(np.minimum(r, g), b)
    spread = high - low
    with np.errstate(divide="ignore", invalid="ignore"):
        # Hue for the ordering skin has (red highest, blue lowest); anything
        # ordered otherwise is out of the band before its hue matters.
        hue = 60.0 * (g - b) / np.where(spread > 0, spread, 1.0)
        saturation = np.where(high > 0, spread / np.where(high > 0, high, 1.0), 0.0)
    return ((r >= g) & (g >= b) & (spread >= SPREAD)
            & (hue >= HUE[0]) & (hue <= HUE[1])
            & (saturation >= SATURATION[0]) & (saturation <= SATURATION[1])
            & (high >= BRIGHTNESS * 255.0))


def _is_skin(pixel) -> bool:
    """skin_mask for one pixel, without NumPy."""
    r, g, b = (float(v) for v in pixel[:3])
    high, low = max(r, g, b), min(r, g, b)
    spread = high - low
    if not (r >= g >= b and spread >= SPREAD and high >= BRIGHTNESS * 255.0):
        return False
    hue = 60.0 * (g - b) / spread
    saturation = spread / high
    return (HUE[0] <= hue <= HUE[1]
            and SATURATION[0] <= saturation <= SATURATION[1])


_local = threading.local()


def _yunet():
    """This thread's YuNet detector, from the bundled model, or None."""
    detector = getattr(_local, "yunet", False)
    if detector is not False:
        return detector
    detector = None
    try:
        import cv2
        from fme.engines import models
        path, _why = models.check("face_detector")
        if path and hasattr(cv2, "FaceDetectorYN_create"):
            detector = cv2.FaceDetectorYN_create(path, "", (320, 320),
                                                 score_threshold=0.7)
    except Exception:  # noqa: BLE001 - the cascade is the fallback
        detector = None
    _local.yunet = detector
    return detector


def face_count(path: str) -> int:
    """How many faces a detector finds, or -1 when there is no detector.

    -1 rather than 0, because "no detector ran" and "the detector found
    none" are different statements and a column of zeros would hide the
    difference.
    """
    try:
        import cv2
    except ImportError:
        return -1
    try:
        detector = _yunet()
        if detector is not None:
            # imaging.read_array: cv2.imread reads no HEIC and no texture.
            return faces_in_array(imaging.read_array(path))
        cascade_path = os.path.join(cv2.data.haarcascades,
                                    "haarcascade_frontalface_default.xml")
        if not os.path.isfile(cascade_path):
            return -1
        cascade = cv2.CascadeClassifier(cascade_path)
        image = imaging.read_array(path, gray=True)
        if image is None:
            return -1
        found = cascade.detectMultiScale(image, 1.2, 5, minSize=(24, 24))
        return len(found)
    except Exception:  # noqa: BLE001 - a damaged file is not a failure here
        return -1


def faces_in_array(image) -> int:
    """face_count for a picture already decoded (BGR), with YuNet; -1 when
    there is no picture or no YuNet."""
    import cv2
    detector = _yunet()
    if detector is None or image is None or not getattr(image, "size", 0):
        return -1
    try:
        if image.ndim == 2:
            image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
        image = image[:, :, :3]
        height, width = image.shape[:2]
        longest = max(height, width)
        if longest > 1280:          # faces are found as well, far sooner
            scale = 1280 / longest
            image = cv2.resize(image, (max(1, int(width * scale)),
                                       max(1, int(height * scale))))
            height, width = image.shape[:2]
        detector.setInputSize((width, height))
        _, found = detector.detect(image)
        return 0 if found is None else len(found)
    except Exception:  # noqa: BLE001 - a picture the detector will not take
        return -1


def score(path: str, faces: bool = True, explicit_model=None) -> dict:
    """One picture's screening. The picture is decoded once and the three
    measurements made on that: it was decoded once for each, by up to eight
    threads at a time. `explicit_model`, an explicit.Model (or a path),
    for the NudeNet add-on."""
    picture = None
    try:
        picture = imaging.read_array(path)
    except Exception:  # noqa: BLE001 - no OpenCV, or a damaged file
        picture = None
    try:
        if picture is not None and getattr(picture, "size", 0):
            proportion = skin_in_array(picture)
        else:
            proportion = skin_proportion(path)
    except Exception as exc:  # noqa: BLE001 - truncated carves are routine
        result = {"skin": None, "band": "Could not be read", "rule": RULE,
                  "faces": -1, "error": type(exc).__name__}
    else:
        if not faces:
            counted = -1
        elif picture is not None and _yunet() is not None:
            counted = faces_in_array(picture)
        else:
            counted = face_count(path)
        result = {"skin": round(proportion, 4), "band": band_of(proportion),
                  "rule": RULE, "faces": counted, "error": ""}
    if explicit_model:
        from fme.engines import explicit
        try:
            found = explicit.detect_array(picture, explicit_model) \
                if picture is not None else None
        except Exception as exc:  # noqa: BLE001 - one picture is not the run
            result["explicit_error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
            found = None
        result.update(explicit.summarize(found))
    return result


FIELDS = ["out_path", "sha256", "skin_proportion", "band", "rule", "faces",
          "explicit", "explicit_band", "explicit_labels", "explicit_model_sha256"]


def run(run_dir: str, faces: bool = True, progress=None,
        explicit_model: str = "", explicit_sha256: str = "",
        workers: int = 0, cancel=None, tally=None) -> dict:
    """Score every image in a run, and keep the result with the case.

    `explicit_model`, the NudeNet add-on's model file when the examiner has
    installed it and asked for it (explicit.py). It is read once, here, and
    the SHA-256 kept with every score is the SHA-256 of the bytes that were
    read: a model installed again during the scan cannot be stamped with
    the old one's hash. `explicit_sha256`, when given, must match.
    `cancel`, a threading.Event: set, the scan stops at the next picture
    and nothing is saved (the window's close asks it to). `tally`, a dict
    kept up to date as pictures are scored -- how many in each NudeNet band
    so far -- for a scan that is watched while it runs.
    """
    from concurrent.futures import ThreadPoolExecutor

    model = None
    if explicit_model:
        from fme.engines import explicit
        model = explicit.load(explicit_model)
        if explicit_sha256 and explicit_sha256 != model.sha256:
            raise RuntimeError("The NudeNet model changed between being checked "
                               "and being read; scan again.")
        explicit_sha256 = model.sha256

    if not available():
        raise RuntimeError(UNAVAILABLE)

    manifest_path = os.path.join(run_dir, "manifest.json")
    with open(manifest_path, "r", encoding="utf-8") as fh:
        manifest = json.load(fh)

    images = [f for f in manifest.get("files", [])
              if f.get("category") == "image"]
    results = {}
    rows = []

    def one(record):
        if cancel is not None and cancel.is_set():
            return record, None
        path = os.path.join(run_dir, record.get("out_path", ""))
        return record, score(path, faces=faces, explicit_model=model)

    # Several at once: the pixels are counted in NumPy, and the detectors
    # are OpenCV and ONNX Runtime, all of which let go of the interpreter.
    # This was one picture at a time, in pure Python.
    count = workers or max(1, min(8, (os.cpu_count() or 2) - 1))
    pool = ThreadPoolExecutor(max_workers=count, thread_name_prefix="screen")
    try:
        for index, (record, result) in enumerate(pool.map(one, images), start=1):
            if result is None:
                break           # canceled: the rest are not scored
            if model is not None:
                result["explicit_model"] = explicit_sha256
            if tally is not None and "explicit_band" in result:
                band = result["explicit_band"]
                tally[band] = tally.get(band, 0) + 1
            results[record.get("sha256", "")] = result
            rows.append({"out_path": record.get("out_path", ""),
                         "sha256": record.get("sha256", ""),
                         "skin_proportion": result["skin"],
                         "band": result["band"], "rule": RULE,
                         "faces": result["faces"],
                         "explicit": result.get("explicit", ""),
                         "explicit_band": result.get("explicit_band", ""),
                         "explicit_labels": " ".join(result.get("explicit_labels") or []),
                         "explicit_model_sha256": explicit_sha256 if model else ""})
            if progress and index % 25 == 0:
                progress(index, len(images))
    finally:
        # Queued pictures are dropped, not worked through: an interpreter
        # leaving waits for these threads, and with the queue still full a
        # closed window left the process scoring for hours.
        pool.shutdown(wait=True, cancel_futures=True)
    if cancel is not None and cancel.is_set():
        raise RuntimeError("Screening was stopped; nothing was saved.")
    if progress:
        progress(len(images), len(images))

    out_csv = os.path.join(run_dir, "screening.csv")
    with open(out_csv, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)

    saved_error = ""
    case_path = os.path.join(run_dir, "case.db")
    if os.path.isfile(case_path) and results:
        try:
            from fme.review import casedb
            case = casedb.CaseDB(case_path)
            case.save_derived("screening", results)
            case.close()
        except Exception as exc:  # noqa: BLE001 - the CSV is written either way
            # Said, not swallowed: the page would otherwise show the case's
            # older scores as this scan's (v2026.12.350 review).
            saved_error = f"the scores were written to screening.csv but not to the case: {exc}"

    unreadable = sum(1 for r in results.values() if r["skin"] is None)
    bands, explicit_bands = {}, {}
    for result in results.values():
        bands[result["band"]] = bands.get(result["band"], 0) + 1
        if "explicit_band" in result:
            name = result["explicit_band"]
            explicit_bands[name] = explicit_bands.get(name, 0) + 1
    return {"images": len(images), "scored": len(results) - unreadable,
            "unreadable": unreadable, "bands": bands, "csv": out_csv,
            "rule": RULE,
            "faces_available": any(r["faces"] >= 0 for r in results.values()),
            "explicit_bands": explicit_bands,
            "explicit_model": explicit_sha256 if explicit_model else "",
            "explicit_failed": sum(1 for r in results.values()
                                   if r.get("explicit_band") == "Could not be read"),
            "save_error": saved_error}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Score images by skin-tone proportion, to order a "
                    "backlog. Not a nudity classifier.")
    ap.add_argument("-o", "--run", required=True, help="a run's output folder")
    ap.add_argument("--no-faces", dest="faces", action="store_false")
    ap.add_argument("--nudenet", default="",
                    help="the NudeNet add-on's model (320n.onnx, or the nudenet "
                         ".whl), to find exposed body regions as well: a lead, "
                         "never a finding")
    args = ap.parse_args(argv)

    if not available():
        print(UNAVAILABLE, file=sys.stderr)
        return 2

    def progress(done, total):
        print(f"\r  {done:,}/{total:,} images", end="", flush=True)

    model, digest = "", ""
    if args.nudenet:
        from fme.engines import explicit
        import tempfile
        try:
            folder = tempfile.mkdtemp(prefix="fme_nudenet-")
            done = explicit.install_file(folder, args.nudenet)
        except explicit.AddonError as exc:
            print(f"NudeNet: {exc}", file=sys.stderr)
            return 2
        model, digest = done["path"], done["sha256"]
        print(f"NudeNet model {digest}")
        import atexit
        import shutil
        atexit.register(shutil.rmtree, folder, True)
    try:
        result = run(args.run, faces=args.faces, progress=progress,
                     explicit_model=model, explicit_sha256=digest)
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"\nFailed: {exc}", file=sys.stderr)
        return 2

    print(f"\n\nImages     : {result['images']:,}")
    print(f"Scored     : {result['scored']:,}")
    print(f"Unreadable : {result['unreadable']:,}")
    for low, high, name in BANDS:
        count = result["bands"].get(name, 0)
        if count:
            print(f"  {name:24} {count:>8,}   ({low:.0%}–{high:.0%} of the frame)")
    print(f"\nWritten    : {result['csv']}")
    print("\nThis is the proportion of each picture in a broad skin-tone band,"
          "\nnot a judgement about what is in it. A low score is not 'cleared'"
          "\nand a high score is not 'nudity'. Nothing has been categorized.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
