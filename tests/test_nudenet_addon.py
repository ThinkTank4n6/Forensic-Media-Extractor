"""The NudeNet add-on: installed by the examiner, checked, recorded, and run
as a lead (v2026.12.348).

ONNX Runtime is stood in for (the real model is not shipped, and this
machine may have no internet), so what is checked is the program's side:

  * a model of NudeNet's shape is installed from a .onnx or from inside the
    nudenet wheel, and recorded with its SHA-256 and where it came from;
  * a file of any other shape is refused, and nothing is installed;
  * a download is refused when the wheel does not match PyPI's SHA-256, and
    an offline machine is told to install from a file;
  * a model changed after installing is not used;
  * the detector's output is read the way NudeNet's is: boxes mapped back
    through the letterbox, overlapping boxes merged, exposed regions
    banded, covered ones not counted toward the band;
  * screening asked for NudeNet keeps the model's SHA-256 with every score,
    in the CSV and the case;
  * the route says when it is asked for and not installed.
"""
import _sandbox  # noqa: F401 -- program state goes to a temp folder
import contextlib
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import types
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import numpy as np  # noqa: E402

from fme.engines import explicit, screening  # noqa: E402

ok = True
GOOD = b"FAKE-ONNX nudenet shape"
BAD = b"FAKE-ONNX some other model"


def check(label, good, detail=""):
    global ok
    ok &= bool(good)
    print(f"  {label}{(': ' + str(detail)) if detail != '' else ''} -- "
          f"{'ok' if good else 'WRONG'}")


class Feed:
    def __init__(self, shape):
        self.name, self.shape = "images", shape


class FakeSession:
    """Answers like NudeNet's 320n for GOOD bytes, like something else for BAD."""
    planted = None

    def __init__(self, model, providers=None):
        if isinstance(model, str):
            with open(model, "rb") as fh:
                model = fh.read()
        if not model.startswith(b"FAKE-ONNX"):
            raise RuntimeError("not a model")
        self.good = model == GOOD

    def get_inputs(self):
        return [Feed([1, 3, 320, 320])]

    def get_outputs(self):
        return [Feed([1, 22, 2100])]

    def run(self, _names, feeds):
        if not self.good:
            return [np.zeros((1, 10, 2100), np.float32)]
        if FakeSession.planted is not None:
            return [FakeSession.planted]
        return [np.zeros((1, 22, 2100), np.float32)]


@contextlib.contextmanager
def fake_runtime():
    saved = sys.modules.get("onnxruntime")
    sys.modules["onnxruntime"] = types.SimpleNamespace(InferenceSession=FakeSession)
    try:
        yield
    finally:
        if saved is None:
            sys.modules.pop("onnxruntime", None)
        else:
            sys.modules["onnxruntime"] = saved


def wheel_with(model: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("nudenet/__init__.py", "")
        z.writestr(explicit.MODEL_IN_WHEEL, model)
    return buf.getvalue()


def main():
    root = tempfile.mkdtemp(prefix="fme_nudenet-")
    state = os.path.join(root, "state")
    try:
        with fake_runtime():
            print("Installing:")
            check("nothing installed at first", not explicit.status(state)["installed"])
            onnx = os.path.join(root, "320n.onnx")
            with open(onnx, "wb") as fh:
                fh.write(GOOD)
            got = explicit.install_file(state, onnx)
            check("installed from a .onnx", got["installed"]
                  and got["sha256"] == hashlib.sha256(GOOD).hexdigest(), got)
            check("recorded where it came from", "320n.onnx" in got["source"], got["source"])
            explicit.remove(state)
            check("removed", not explicit.status(state)["installed"])
            whl = os.path.join(root, "nudenet-3.4.2-py3-none-any.whl")
            with open(whl, "wb") as fh:
                fh.write(wheel_with(GOOD))
            got = explicit.install_file(state, whl)
            check("installed from inside the wheel", got["installed"], got)
            bad = os.path.join(root, "other.onnx")
            with open(bad, "wb") as fh:
                fh.write(BAD)
            try:
                explicit.install_file(state, bad)
                refused = False
            except explicit.AddonError as exc:
                refused = "4 box values" in str(exc)
            check("a model of another shape is refused", refused)
            check("and the installed one is untouched",
                  explicit.status(state)["sha256"] == hashlib.sha256(GOOD).hexdigest())
            junk = os.path.join(root, "notes.txt")
            with open(junk, "wb") as fh:
                fh.write(b"hello")
            try:
                explicit.install_file(state, junk)
                refused = False
            except explicit.AddonError:
                refused = True
            check("a file that is not a model is refused", refused)
            with open(explicit.status(state)["path"], "ab") as fh:
                fh.write(b"x")
            st = explicit.status(state)
            check("a model changed after installing is not used",
                  not st["installed"] and "changed" in st["why"], st)

            print("Downloading:")
            body = wheel_with(GOOD)
            listing = {"urls": [{"packagetype": "bdist_wheel",
                                 "filename": "nudenet-3.4.2-py3-none-any.whl",
                                 "url": "https://files.example/nudenet.whl",
                                 "size": len(body),
                                 "digests": {"sha256": hashlib.sha256(body).hexdigest()}}]}

            def opener(answers):
                # io.BytesIO is a context manager, as urlopen's answer is.
                return lambda url: io.BytesIO(answers[url])

            answers = {explicit.PYPI_JSON: json.dumps(listing).encode(),
                       "https://files.example/nudenet.whl": body}
            got = explicit.download(state, opener=opener(answers))
            check("downloaded, checked against PyPI's SHA-256, installed",
                  got["installed"] and "PyPI" in got["source"], got["source"])
            answers["https://files.example/nudenet.whl"] = wheel_with(GOOD + b"!")
            try:
                explicit.download(state, opener=opener(answers))
                refused = False
            except explicit.AddonError as exc:
                refused = "does not match" in str(exc)
            check("a wheel that does not match PyPI's SHA-256 is refused", refused)

            def offline(url):
                raise OSError("no route to host")
            try:
                explicit.download(state, opener=offline)
                told = ""
            except explicit.AddonError as exc:
                told = str(exc)
            check("offline: told to install from a file", "install it from the file" in told, told)

            print("Reading the detector:")
            from PIL import Image
            picture = os.path.join(root, "wide.png")
            Image.fromarray(np.full((200, 400, 3), 128, np.uint8)).save(picture)
            # 400 x 200 letterboxed into 320: scale 0.8, 80 px of padding above.
            out = np.zeros((1, 22, 2100), np.float32)

            def plant(i, cx, cy, w, h, label, score):
                out[0, 0:4, i] = (cx, cy, w, h)
                out[0, 4 + explicit.LABELS.index(label), i] = score
            plant(0, 160, 160, 80, 80, "FEMALE_BREAST_EXPOSED", 0.82)
            plant(1, 162, 161, 80, 80, "FEMALE_BREAST_EXPOSED", 0.70)   # same region
            plant(2, 40, 120, 20, 20, "FACE_FEMALE", 0.9)
            plant(3, 250, 200, 30, 30, "BUTTOCKS_COVERED", 0.95)
            plant(4, 10, 10, 5, 5, "ANUS_EXPOSED", 0.1)                 # below the floor
            FakeSession.planted = out
            model = explicit.status(state)["path"]
            found = explicit.detect(picture, model)
            labels = sorted(f["label"] for f in found)
            check("overlapping boxes merged, the faint one dropped",
                  labels == ["BUTTOCKS_COVERED", "FACE_FEMALE", "FEMALE_BREAST_EXPOSED"], labels)
            breast = next(f for f in found if f["label"] == "FEMALE_BREAST_EXPOSED")
            check("its box mapped back through the letterbox",
                  breast["box"] == [150, 50, 100, 100] and breast["score"] == 0.82, breast)
            summary = explicit.summarize(found)
            check("banded by the exposed region", summary["explicit_band"]
                  == "Exposed region detected" and summary["explicit"] == 0.82, summary)
            only_covered = explicit.summarize([{"label": "BUTTOCKS_COVERED", "score": 0.95,
                                                "box": [0, 0, 1, 1]}])
            check("a covered region does not count toward the band",
                  only_covered["explicit_band"] == "None above 35%", only_covered)
            check("an unreadable picture says so",
                  explicit.summarize(None)["explicit_band"] == "Could not be read")
            check("nothing found reads as nothing found",
                  explicit.summarize([])["explicit_band"] == "None above 35%")

            print("Screening with it:")
            run_dir = os.path.join(root, "run")
            os.makedirs(run_dir)
            shutil.copy(picture, os.path.join(run_dir, "file_0001.png"))
            with open(os.path.join(run_dir, "manifest.json"), "w") as fh:
                json.dump({"files": [{"category": "image", "out_path": "file_0001.png",
                                      "sha256": "a" * 64}]}, fh)
            digest = explicit.status(state)["sha256"]
            result = screening.run(run_dir, faces=False, explicit_model=model,
                                   explicit_sha256=digest)
            check("the run's bands include NudeNet's",
                  result["explicit_bands"] == {"Exposed region detected": 1}
                  and result["explicit_model"] == digest, result)
            with open(result["csv"], encoding="utf-8") as fh:
                text = fh.read()
            check("the CSV keeps the model's SHA-256 with the score",
                  digest in text and "FEMALE_BREAST_EXPOSED" in text)
            plain = screening.run(run_dir, faces=False)
            check("without it, nothing of NudeNet's appears",
                  not plain["explicit_bands"] and not plain["explicit_model"], plain)
            # The hash kept is the hash of the bytes read, and a model that
            # changed between the check and the read is refused.
            try:
                screening.run(run_dir, faces=False, explicit_model=model,
                              explicit_sha256="0" * 64)
                refused = False
            except RuntimeError as exc:
                refused = "changed" in str(exc)
            check("a model that changed after its check is refused", refused)
            import threading
            stop = threading.Event()
            stop.set()
            try:
                screening.run(run_dir, faces=False, cancel=stop)
                stopped = False
            except RuntimeError as exc:
                stopped = "stopped" in str(exc)
            check("a canceled scan stops and saves nothing", stopped)
            FakeSession.planted = None
    finally:
        shutil.rmtree(root, ignore_errors=True)

    print("The route:")
    from fme.web import media_gui
    client = media_gui.app.test_client()
    with media_gui.JOBS_LOCK:
        media_gui.JOBS["nn348"] = {"status": "done", "out_dir": tempfile.gettempdir(),
                                   "files": []}
    try:
        headers = {"X-FME-Request": "1"}
        st = client.get("/api/addons/nudenet", headers=headers).get_json() or {}
        check("status answers", "installed" in st, st)
        r = client.post("/api/screening/scan", json={"job": "nn348", "explicit": True},
                        headers=headers).get_json() or {}
        check("asked for and not installed: said, not skipped",
              r.get("ok") is False and "not installed" in (r.get("error") or ""), r)
    finally:
        with media_gui.JOBS_LOCK:
            media_gui.JOBS.pop("nn348", None)
    print("\nALL OK" if ok else "\nSOMETHING WRONG")
    return 0 if ok else 1


def test_nudenet_addon():
    assert main() == 0


if __name__ == "__main__":
    sys.exit(main())
