"""Screening runs on its own thread with progress; the NudeNet add-on can be
tried on one picture; a case's earlier results are read back in file order
(v2026.12.350).

An examiner scored a case of a few hundred thousand pictures with the
NudeNet add-on. The request ran for the whole scan: "Scoring…" for an hour,
nothing in the console, no way to tell it was working. And reopening older
cases took minutes reading back hash-set matches one seek at a time.

  * a scan starts and answers at once; its progress, time left and NudeNet
    tally can be asked for while it runs, and the title bar says it is
    going; its result lands on the gallery's files when it ends;
  * a second Score while one runs is not a second scan;
  * a case reopened during a scan (a new job) still gets the result;
  * the console says what the scan is doing;
  * Test on a picture runs the installed model and says what it found;
  * derived results read back the same in row order, and dropping a prefix
    kind drops exactly those rows.
"""
import _sandbox  # noqa: F401 -- program state goes to a temp folder
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from fme.engines import media_core, screening  # noqa: E402
from fme.review import casedb  # noqa: E402
from fme.web import media_gui  # noqa: E402

ok = True
H = {"X-FME-Request": "1"}


def check(label, good, detail=""):
    global ok
    ok &= bool(good)
    print(f"  {label}{(': ' + str(detail)) if detail != '' else ''} -- "
          f"{'ok' if good else 'WRONG'}")


def main():
    with contextlib.redirect_stdout(io.StringIO()):
        import make_media_test_image as fixtures
    root = tempfile.mkdtemp(prefix="fme_screen350-")
    client = media_gui.app.test_client()
    try:
        image = os.path.join(root, "card.img")
        with contextlib.redirect_stdout(io.StringIO()):
            fixtures.main(image)
        case = os.path.join(root, "case")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            media_core.run_extraction(image, case, workers=1, progress=False)
        job = client.post("/api/cases/open", json={"out_dir": case}, headers=H).get_json()["job_id"]

        print("A scan in the background:")
        real_run = screening.run
        gate = threading.Event()

        def slow_run(run_dir, progress=None, tally=None, **kw):
            # The real scan, held part way so its progress can be looked at.
            progress(1, 4)
            if tally is not None:
                tally["Possible exposed region"] = 1
            gate.wait(10)
            return real_run(run_dir, progress=progress, tally=tally, **kw)
        screening.run = slow_run
        saved_every = media_gui.SCREENING_LOG_EVERY
        media_gui.SCREENING_LOG_EVERY = 0
        said = io.StringIO()
        try:
            with contextlib.redirect_stdout(said):
                began = time.time()
                first = client.post("/api/screening/scan", json={"job": job}, headers=H).get_json()
                answered = time.time() - began
                time.sleep(0.3)
                state = client.get(f"/api/screening/status?job={job}", headers=H).get_json()
                again = client.post("/api/screening/scan", json={"job": job}, headers=H).get_json()
                title = media_gui.status_title()
                # Reopened while it runs: a new job for the same case.
                job2 = client.post("/api/cases/open", json={"out_dir": case},
                                   headers=H).get_json()["job_id"]
                state2 = client.get(f"/api/screening/status?job={job2}", headers=H).get_json()
                gate.set()
                for _ in range(200):
                    final = client.get(f"/api/screening/status?job={job2}", headers=H).get_json()
                    if not final.get("running"):
                        break
                    time.sleep(0.1)
        finally:
            screening.run = real_run
            media_gui.SCREENING_LOG_EVERY = saved_every
        check("the request answers at once", answered < 3 and first.get("running"), round(answered, 2))
        check("progress can be asked for while it runs",
              state.get("running") and state.get("done") == 1 and state.get("total") == 4, state)
        check("with the NudeNet tally so far", state.get("tally") == {"Possible exposed region": 1})
        check("a second Score is not a second scan", again.get("already"), again.get("already"))
        check("the title bar says it is screening", "screening 25%" in title, title)
        check("the case reopened during the scan finds it", state2.get("running"), state2.get("running"))
        result = final.get("result") or {}
        check("it finishes with a result", not final.get("running") and result.get("images"), result.get("images"))
        st = client.get(f"/api/status?job_id={job2}", headers=H).get_json()
        scored = [f for f in st.get("files") or [] if f.get("skin_band")]
        check("and the reopened case's files carry the scores", scored, len(scored))
        text = said.getvalue()
        check("the console says what it is doing",
              "[screening]" in text and "pictures" in text, text.strip().splitlines()[:2])

        print("Stop, again, other settings, and a failure:")
        gate2 = threading.Event()

        def held_run(run_dir, progress=None, cancel=None, **kw):
            progress(1, 10)
            gate2.wait(10)
            if cancel is not None and cancel.is_set():
                raise RuntimeError("Screening was stopped; nothing was saved.")
            return real_run(run_dir, progress=progress, cancel=cancel, **kw)
        screening.run = held_run
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                again = client.post("/api/screening/scan", json={"job": job2}, headers=H).get_json()
                check("a finished case can be scored again", again.get("running"), again.get("running"))
                with media_gui.SCREENING_LOCK:
                    state = media_gui.SCREENING[media_gui._screening_key(case)]
                    state["nudenet"] = True       # as if this scan had NudeNet
                other = client.post("/api/screening/scan", json={"job": job2}, headers=H)
                check("asked without NudeNet while a NudeNet scan runs: said, not followed",
                      other.status_code == 409 and "already running" in (other.get_json() or {}).get("error", ""),
                      (other.get_json() or {}).get("error"))
                stopping = client.post("/api/screening/stop", json={"job": job2}, headers=H).get_json()
                gate2.set()
                for _ in range(100):
                    final = client.get(f"/api/screening/status?job={job2}", headers=H).get_json()
                    if not final.get("running"):
                        break
                    time.sleep(0.1)
            check("Stop stops it, saying nothing was saved", stopping.get("stopping")
                  and final.get("stopped") and "nothing was saved" in (final.get("error") or ""), final.get("error"))

            def broken(*_a, **_k):
                raise OSError("the case folder could not be read")
            screening.run = broken
            with contextlib.redirect_stdout(io.StringIO()):
                client.post("/api/screening/scan", json={"job": job2}, headers=H)
                for _ in range(100):
                    final = client.get(f"/api/screening/status?job={job2}", headers=H).get_json()
                    if not final.get("running"):
                        break
                    time.sleep(0.05)
            check("a scan that fails says why", "could not be read" in (final.get("error") or ""),
                  final.get("error"))
            check("and is not left running", not final.get("running")
                  and not any(k.startswith("screening-") for k in media_gui.LONG_REQUESTS))
        finally:
            screening.run = real_run

        print("Test on a picture:")
        sys.path.insert(0, HERE)
        import test_nudenet_addon as fake
        with fake.fake_runtime():
            from fme.engines import explicit
            onnx = os.path.join(root, "320n.onnx")
            with open(onnx, "wb") as fh:
                fh.write(fake.GOOD)
            explicit.install_file(media_gui.STATE_DIR, onnx)
            import numpy as np
            out = np.zeros((1, 22, 2100), np.float32)
            out[0, 0:4, 0] = (160, 160, 80, 80)
            out[0, 4 + explicit.LABELS.index("MALE_GENITALIA_EXPOSED"), 0] = 0.77
            fake.FakeSession.planted = out
            from PIL import Image
            picture = os.path.join(root, "known.png")
            Image.fromarray(np.full((320, 320, 3), 90, np.uint8)).save(picture)
            with contextlib.redirect_stdout(io.StringIO()) as said:
                d = client.post("/api/addons/nudenet/test", json={"path": picture},
                                headers=H).get_json()
            fake.FakeSession.planted = None
            explicit.remove(media_gui.STATE_DIR)
        check("the model's finding on the picture", d.get("ok") and d.get("explicit_band")
              == "Exposed region detected" and d["found"][0]["label"] == "MALE_GENITALIA_EXPOSED", d)
        check("and the console says it", "[nudenet] test on known.png" in said.getvalue())
        d = client.post("/api/addons/nudenet/test", json={"path": picture}, headers=H).get_json()
        check("not installed: said", d.get("ok") is False and "not installed" in d.get("error", ""))

        print("Reading back:")
        db = casedb.CaseDB(os.path.join(root, "derived.db"))
        db.save_derived("faces_a", {f"{i:064x}": {"v": "x" * 500} for i in range(300)})
        db.save_derived("hash_matches", {f"{i:064x}": [f"set{i}"] for i in range(0, 3000, 3)})
        db.save_derived("faces_b", {f"{i:064x}": {"v": "y"} for i in range(50)})
        back = db.derived("hash_matches")
        check("every row read back, in any order", len(back) == 1000
              and back[f"{3:064x}"] == ["set3"], len(back))
        dropped = db.drop_derived([f"{i:064x}" for i in range(10)], ["faces_*"])
        check("a prefix kind drops exactly its rows", dropped == 20
              and len(db.derived("faces_a")) == 290 and len(db.derived("faces_b")) == 40
              and len(db.derived("hash_matches")) == 1000, dropped)
        db.close()
    finally:
        shutil.rmtree(root, ignore_errors=True)
    print("\nALL OK" if ok else "\nSOMETHING WRONG")
    return 0 if ok else 1


def test_screening_background():
    assert main() == 0


if __name__ == "__main__":
    sys.exit(main())
