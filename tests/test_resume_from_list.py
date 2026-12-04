"""A run that stopped before the end is resumed from the case list; the
title bar says what the program is doing; Copy diagnostics has the
console's last lines (v2026.12.349).

  * a canceled run keeps its progress note with its source and options, and
    the case list offers it for resuming, saying how far it had got;
  * Resume carries it on in the same case folder with the same options,
    finishes it, clears the note, and stores nothing twice;
  * a note from before the options were kept is still resumed, from the
    run's identity;
  * evidence no longer where it was is said plainly, and a case with
    nothing to resume is refused;
  * the title says the phase, the percentage and the speed advice, and an
    opening case's step;
  * the console's lines are kept and come back in the diagnostics.
"""
import _sandbox  # noqa: F401 -- program state goes to a temp folder
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from fme.engines import media_core  # noqa: E402
from fme.review import registry  # noqa: E402
from fme.web import media_gui  # noqa: E402

ok = True
H = {"X-FME-Request": "1"}


def check(label, good, detail=""):
    global ok
    ok &= bool(good)
    print(f"  {label}{(': ' + str(detail)) if detail != '' else ''} -- "
          f"{'ok' if good else 'WRONG'}")


def wait_done(job_id, limit=240):
    end = time.time() + limit
    while time.time() < end:
        with media_gui.JOBS_LOCK:
            job = dict(media_gui.JOBS.get(job_id) or {})
        if job.get("status") not in ("running", "starting", None):
            return job
        time.sleep(0.3)
    return job


def main():
    with contextlib.redirect_stdout(io.StringIO()):
        import make_media_test_image as fixtures
    root = tempfile.mkdtemp(prefix="fme_resume349-")
    try:
        image = os.path.join(root, "card.img")
        with contextlib.redirect_stdout(io.StringIO()):
            fixtures.main(image)
        case = os.path.join(root, "cases", "run1")

        print("A canceled run:")
        calls = {"n": 0}

        def cancel_soon():
            calls["n"] += 1
            return calls["n"] > 3
        first = media_core.run_extraction(
            image, case, mode="both", workers="auto", progress=False,
            databases=True, vic_case="DC26-0349", lava_examiner="Det. T",
            cancel_cb=cancel_soon)
        check("it was canceled", first.get("canceled") or first.get("cancelled"), first.get("canceled"))
        with open(os.path.join(case, "run_state.json"), encoding="utf-8") as fh:
            note = json.load(fh)
        check("its note keeps the source and the options it was started with",
              note.get("run", {}).get("source") == os.path.abspath(image)
              and note.get("options", {}).get("workers") == "auto"
              and note["options"].get("vic_case") == "DC26-0349", note.get("options"))
        state = registry.resume_state(case)
        check("the case list offers it for resuming", state.get("resumable")
              and state.get("resume_source") == os.path.abspath(image), state)
        media_gui._registry().register(case, case_number="DC26-0349", examiner="Det. T",
                                       source=image)

        print("Resume:")
        client = media_gui.app.test_client()
        listed = client.get("/api/cases", headers=H).get_json()
        row = next((c for c in listed.get("cases", []) if c["out_dir"] == case), {})
        check("/api/cases says it can be resumed", row.get("resumable"), row.get("resumable"))
        answer = client.post("/api/case/resume", json={"out_dir": case}, headers=H)
        body = answer.get_json() or {}
        check("resume starts a run", answer.status_code == 200 and body.get("job_id"), body)
        job = wait_done(body.get("job_id", ""))
        check("in the same case folder", job.get("out_dir") == case, job.get("out_dir"))
        check("and it finishes", job.get("status") == "done", (job.get("status"), job.get("error")))
        check("its note is cleared", not os.path.exists(os.path.join(case, "run_state.json")))
        check("so it is no longer offered", not registry.resume_state(case).get("resumable"))
        names = [r.get("rel_path") or r.get("out_path") for r in job.get("files") or []]
        digests = [r.get("sha256") for r in job.get("files") or []]
        check("nothing stored twice", len(digests) == len(set(digests)) and digests,
              len(digests))
        whole = media_core.run_extraction(image, os.path.join(root, "cases", "whole"),
                                          mode="both", workers=1, progress=False,
                                          databases=True)
        check("and it found what an uninterrupted run finds",
              len(digests) == len({r["sha256"] for r in whole.get("files", [])}),
              (len(digests), len(whole.get("files", []))))
        answer = client.post("/api/case/resume", json={"out_dir": case}, headers=H)
        check("a finished case is not resumed", answer.status_code >= 400
              and "nothing to resume" in (answer.get_json() or {}).get("error", ""))

        print("An older note, and evidence that has moved:")
        older = os.path.join(root, "cases", "older")
        calls["n"] = 0
        # Made with a setting that is not the default, as an examiner may
        # have: an older note does not say so except in the run's identity.
        media_core.run_extraction(image, older, mode="carve", workers=1, progress=False,
                                  cancel_cb=lambda: True)
        with open(os.path.join(older, "run_state.json"), encoding="utf-8") as fh:
            note = json.load(fh)
        note.pop("options", None)
        with open(os.path.join(older, "run_state.json"), "w", encoding="utf-8") as fh:
            json.dump(note, fh)
        check("a note with no options is still offered",
              registry.resume_state(older).get("resumable"))
        moved = image + ".moved"
        os.rename(image, moved)
        answer = client.post("/api/case/resume", json={"out_dir": older}, headers=H)
        said = (answer.get_json() or {}).get("error", "")
        check("evidence not where it was: said plainly",
              answer.status_code >= 400 and "Reconnect" in said, said)
        os.rename(moved, image)
        answer = client.post("/api/case/resume", json={"out_dir": older}, headers=H)
        job = wait_done((answer.get_json() or {}).get("job_id", ""))
        check("and resumed from the run's identity once it is back -- its own mode, not the default",
              job.get("status") == "done", (job.get("status"), job.get("error")))

        print("What is not resumed:")
        folder_src = os.path.join(root, "a folder")
        os.makedirs(folder_src)
        shutil.copy(image, os.path.join(folder_src, "card.img"))
        folder_case = os.path.join(root, "cases", "folder")
        media_core.run_extraction(folder_src, folder_case, workers=1, progress=False)
        check("a finished folder run leaves no note to resume",
              not os.path.exists(os.path.join(folder_case, "run_state.json"))
              and not registry.resume_state(folder_case).get("resumable"))
        with open(os.path.join(folder_case, "run_state.json"), "w") as fh:
            json.dump({"run": {"source": folder_src}}, fh)        # as an older release left it
        check("nor does an older folder run's note", not registry.resume_state(folder_case).get("resumable"))
        stopped = os.path.join(root, "cases", "sigs")
        calls["n"] = 0
        media_core.run_extraction(image, stopped, mode="both", workers=1, progress=False,
                                  cancel_cb=cancel_soon)
        with media_gui.SIG_LOCK:
            media_gui.CUSTOM_SIGNATURES.append({"ext": "zzz", "header_hex": "5a5a5a5a",
                                                "footer_hex": "", "max_size": 1024})
        try:
            answer = client.post("/api/case/resume", json={"out_dir": stopped}, headers=H)
            said = (answer.get_json() or {}).get("error", "")
            check("changed custom signatures: refused before starting, saying what to do",
                  answer.status_code == 409 and "Custom Signatures" in said, said)
        finally:
            with media_gui.SIG_LOCK:
                media_gui.CUSTOM_SIGNATURES.pop()
        with media_gui.JOBS_LOCK:
            media_gui.JOBS["busy349"] = {"status": "running", "out_dir": stopped, "path": image}
        try:
            listed = client.get("/api/cases", headers=H).get_json()
            media_gui._registry().register(stopped, source=image)
            listed = client.get("/api/cases", headers=H).get_json()
            row = next((c for c in listed.get("cases", []) if c["out_dir"] == stopped), {})
            check("a case with a run going in it is not offered", row and not row.get("resumable"), row.get("resumable"))
            answer = client.post("/api/case/resume", json={"out_dir": stopped}, headers=H)
            check("and resuming it is refused", answer.status_code == 409)
        finally:
            with media_gui.JOBS_LOCK:
                media_gui.JOBS.pop("busy349", None)

        print("The title:")
        check("durations round as the page rounds", media_gui._rough_duration(150) == "3 min"
              and media_gui._rough_duration(5100) == "1 h 30 min",
              (media_gui._rough_duration(150), media_gui._rough_duration(5100)))
        with media_gui.JOBS_LOCK:
            media_gui.JOBS["t349"] = {"status": "running", "phase": "carve", "done": 25,
                                      "total": 100, "path": image, "notes": [
                                          "The disk the evidence is on reports itself as a "
                                          "spinning hard drive, so ..."]}
        try:
            title = client.get("/api/title", headers=H).get_json()["title"]
            check("phase, percentage and the advice", "carve 25%" in title
                  and "spinning drive" in title and "Forensic Media Extractor" in title, title)
        finally:
            with media_gui.JOBS_LOCK:
                media_gui.JOBS.pop("t349", None)
        with media_gui.OPENING_LOCK:
            media_gui.OPENING["o349"] = {"stage": "Restoring earlier work on the case",
                                         "detail": "Opening the case database",
                                         "ready": False, "started": time.time() - 45}
        try:
            title = media_gui.status_title()
            check("an opening case's step, with how long", "opening the case database" in title
                  and "(45 s)" in title, title)
        finally:
            with media_gui.OPENING_LOCK:
                media_gui.OPENING.pop("o349", None)
        check("idle: the program's name", media_gui.status_title().startswith("Forensic Media Extractor"))

        print("Diagnostics:")
        from fme.web import diagnostics
        saved_out, saved_err = sys.stdout, sys.stderr
        try:
            diagnostics._installed = False
            diagnostics.install()
            print("a line the console showed 349")
            print("Forensic Media Extractor -- http://10.0.0.5:5001/?key=s3cretKEY&x=1")
            sys.stdout.write("  12/400 images\r  200/400 images\r  400/400 images\n")
            sys.stderr.write("a warning without its newline")
            sys.stderr.write(" yet\n")
        finally:
            sys.stdout, sys.stderr = saved_out, saved_err
        text = client.get("/api/diagnostics", headers=H).get_json()["text"]
        check("the console's lines come back", "a line the console showed 349" in text
              and "a warning without its newline yet" in text, text[-200:])
        check("with the release and what is running", media_core.RELEASE in text
              and "release" in text)
        check("an access key is never in it", "s3cretKEY" not in text and "key=[removed]" in text)
        check("a redrawn progress line is kept as last shown",
              "  400/400 images" in text and "12/400" not in text)
    finally:
        shutil.rmtree(root, ignore_errors=True)
    print("\nALL OK" if ok else "\nSOMETHING WRONG")
    return 0 if ok else 1


def test_resume_from_list():
    assert main() == 0


if __name__ == "__main__":
    sys.exit(main())
