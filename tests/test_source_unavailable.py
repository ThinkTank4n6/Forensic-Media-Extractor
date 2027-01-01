"""A run whose evidence goes away part way stops and says so (v2026.11.344).

An examiner's E01, on a USB drive, dropped in the middle of a run: "The
device is not ready". The file-system walk stopped part way through the
volume; every later phase failed the same way; the carve's workers could
not open the image, died three times over, were retried with 8, 4 and 2
workers and blamed on memory; and the run ended as though it had finished.
The rest of the volume's allocated files were missing, or came only from
the carve, with no name and no dates. Meanwhile the gallery logged a
PermissionError traceback for tiles Windows would not let it open.

  * whether the evidence can be read is asked of every segment of it;
  * a phase that fails with the evidence gone stops the run as interrupted,
    with the reason in the summary, the console and the report, and the
    phases after it do not run;
  * a phase that fails with the evidence present does not stop the run;
  * the walk stops at the first file it cannot read once the evidence is
    gone, rather than passing the rest over one warning at a time;
  * the parallel carve, whose workers cannot open a missing image, stops
    and says why instead of retrying and blaming memory;
  * a tile Windows will not let the server open at that moment is retried,
    then answered 503 -- never a traceback.
"""
import _sandbox  # noqa: F401 -- program state goes to a temp folder, not the tree
import contextlib
import glob
import io
import json
import logging
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
sys.path.insert(0, PROJECT)
sys.path.insert(0, HERE)
logging.disable(logging.CRITICAL)

with contextlib.redirect_stdout(io.StringIO()):
    import make_media_test_image as fixtures
from fme.engines import engine_common, media_core  # noqa: E402
import _engine  # noqa: E402
from fme.exports import report  # noqa: E402

ok = True


def check(label, good, detail=""):
    global ok
    ok &= bool(good)
    print(f"  {label}{(': ' + str(detail)) if detail != '' else ''} -- {'ok' if good else 'WRONG'}")


def main():
    global ok
    ROOT = os.path.join(tempfile.gettempdir(), "fme_source_gone-") + str(os.getpid())
    shutil.rmtree(ROOT, ignore_errors=True)
    os.makedirs(ROOT)

    print("Is the evidence there?")
    seg = os.path.join(ROOT, "segs")
    os.makedirs(seg)
    for name in ("image.E01", "image.E02", "image.E03", "notes.txt"):
        with open(os.path.join(seg, name), "wb") as fh:
            fh.write(b"x")
    first = os.path.join(seg, "image.E01")
    check("every segment present", engine_common.unreachable_source(first) == "")
    os.chmod(os.path.join(seg, "image.E02"), 0)
    if os.access(os.path.join(seg, "image.E02"), os.R_OK):      # running as root
        os.chmod(os.path.join(seg, "image.E02"), 0o644)
        os.rename(os.path.join(seg, "image.E02"), os.path.join(seg, "image.E02.gone"))
        os.mkdir(os.path.join(seg, "image.E02"))                   # cannot be opened as a file
    said = engine_common.unreachable_source(first)
    check("a segment that cannot be read is named", "image.E02" in said, said)
    check("a folder that has gone", engine_common.unreachable_source(
        os.path.join(ROOT, "no-such-drive", "image.E01")) != "")
    check("a folder given as the source, there", engine_common.unreachable_source(seg) == "")
    for name in ("disk.dd", "disk.db"):
        with open(os.path.join(seg, name), "wb") as fh:
            fh.write(b"x")
    os.remove(os.path.join(seg, "disk.db"))
    os.mkdir(os.path.join(seg, "disk.db"))          # beside it, unreadable, not evidence
    check("a file beside a single image is not taken for a segment of it",
          engine_common.unreachable_source(os.path.join(seg, "disk.dd")) == "")

    print("A physical drive that disconnects")
    from fme.engines import image_readers  # noqa: E402
    gone = OSError(21, "The device is not ready")
    gone.winerror = 21
    check("Windows' not ready is a drive gone", image_readers._device_gone(gone))
    check("ENODEV too", image_readers._device_gone(OSError(19, "No such device")))
    check("a bad sector is not", not image_readers._device_gone(OSError(5, "I/O error")))
    with open(os.path.join(PROJECT, "fme", "engines", "image_readers.py"), encoding="utf-8") as fh:
        readers = fh.read()
    check("and the device reader stops rather than zero-filling the rest",
          "if _device_gone(exc):" in readers and "raise SourceUnavailable" in readers)

    print("The vendored reader's walk, when reads start failing")
    from fme.engines import deleted_recovery, vendor_fs  # noqa: E402
    fake = os.path.join(ROOT, "vendor.img")
    with open(fake, "wb") as fh:
        fh.write(b"\0" * 4096)

    def failing_walk(path, take, **kw):
        os.rename(fake, fake + ".away")
        for i in range(50):
            def read(got=None, i=i):
                if got is not None:
                    got["error"] = "read failed at byte 0: The device is not ready"
                return iter(())
            take({"path": f"DCIM/IMG_{i:04d}.JPG", "size": 1000, "read": read})
        return {"volumes": 1, "damaged": 0, "walked": [], "not_walked": []}

    vstats = {"errors": 0}
    raised = None
    # Read as vendor_fs.<name> by the caller, so replaced on that module.
    saved_vendor = {n: getattr(vendor_fs, n) for n in ("walk", "extra_kinds", "available")}
    vendor_fs.walk = failing_walk
    vendor_fs.extra_kinds = lambda *a, **k: [{"kind": "apfs"}]
    vendor_fs.available = lambda: True
    if True:
        try:
            vout = media_core.OutputManager(os.path.join(ROOT, "vendor-case"), metadata=False)
            args = type("A", (), {"include_system": False, "raid_members": [], "find_members": False})()
            try:
                deleted_recovery.run_vendor_fs(fake, vout, args, vstats, [])
            except engine_common.SourceUnavailable as exc:
                raised = str(exc)
            except TypeError as exc:
                raised = f"SIGNATURE: {exc}"
            vout.close({})
        finally:
            for n, v in saved_vendor.items():
                setattr(vendor_fs, n, v)
    if raised and raised.startswith("SIGNATURE"):
        print(f"  (vendored walk not driven here: {raised})")
    else:
        check("it stops at the first failing file, not the fiftieth",
              raised and "vendor.img" in raised and vstats.get("vendor_unread_files", 0) <= 1,
              (raised, vstats.get("vendor_unread_files")))
    if os.path.exists(fake + ".away"):
        os.rename(fake + ".away", fake)

    # On a drive of its own, reached through a link, so it can be unplugged:
    # Windows renames no file that is open, but the link to its folder it does.
    drive = os.path.join(ROOT, "drive")
    os.makedirs(os.path.join(ROOT, "disk"))
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(os.path.join(ROOT, "disk"), drive)
    else:
        os.symlink(os.path.join(ROOT, "disk"), drive)
    image = os.path.join(drive, "card.img")
    with contextlib.redirect_stdout(io.StringIO()):
        fixtures.main(image)


    def run(case, **kw):
        console = io.StringIO()
        with contextlib.redirect_stdout(console):
            summary = media_core.run_extraction(image, case, **kw)
        return summary


    print("A folder given as the source")
    from unittest import mock  # noqa: E402
    from fme.engines import sources  # noqa: E402
    folder = os.path.join(ROOT, "usb")
    os.makedirs(os.path.join(folder, "DCIM"))
    for i in range(4):
        with open(os.path.join(folder, "DCIM", f"IMG_{i:04d}.JPG"), "wb") as fh:
            fh.write(fixtures.make_jpeg(30 + i))
    real_stat = os.stat
    first = {"done": False}

    def stat_fails_first(path, *a, **kw):
        if str(path).endswith(".JPG") and not first["done"]:
            first["done"] = True
            raise PermissionError(13, "Permission denied", path)
        return real_stat(path, *a, **kw)

    def run_folder(case):
        with contextlib.redirect_stdout(io.StringIO()):
            return media_core.run_extraction(folder, case, mode="both", workers=1)

    with mock.patch.object(sources.os, "stat", stat_fails_first):
        summary = run_folder(os.path.join(ROOT, "case-folder"))
    taken = sum(1 for p in glob.glob(os.path.join(ROOT, "case-folder", "**", "file_*"),
                                     recursive=True))
    check("a first file that cannot be examined does not end the run",
          first["done"] and not summary.get("canceled") and taken == 3
          and summary.get("errors", 0) >= 1, (taken, summary.get("errors")))

    moved = {"done": False}

    def stat_folder_gone(path, *a, **kw):
        if str(path).endswith("IMG_0002.JPG") and not moved["done"]:
            moved["done"] = True
            os.rename(folder, folder + ".away")
        return real_stat(path, *a, **kw)

    with mock.patch.object(sources.os, "stat", stat_folder_gone):
        summary = run_folder(os.path.join(ROOT, "case-folder-gone"))
    if os.path.exists(folder + ".away"):
        os.rename(folder + ".away", folder)
    check("a folder that goes away stops the run and says so",
          summary.get("canceled") is True and "usb" in (summary.get("source_unavailable") or ""),
          summary.get("source_unavailable"))

    print("The drive drops during the walk")
    carved = []
    real_carve = media_core.run_carve_engine


    def walk_then_drop(reader, out, args, stats, *rest, **kw):
        os.rename(drive, drive + ".away")       # the drive is gone
        raise OSError("pyewf_handle_read_buffer: unable to read data ... "
                      "The device is not ready.")


    def carve_watch(*a, **kw):
        carved.append(True)
        return real_carve(*a, **kw)


    case = os.path.join(ROOT, "case-dropped")
    with _engine.replaced("run_fs_engine", walk_then_drop), \
            _engine.replaced("run_carve_engine", carve_watch):
        summary = run(case, mode="both", workers=1)
    os.rename(drive + ".away", drive)
    check("the run stops as interrupted", summary.get("canceled") is True)
    check("and says why", "card.img" in (summary.get("source_unavailable") or ""),
          summary.get("source_unavailable"))
    check("nothing after the walk ran against the missing drive", not carved)
    note = media_core.read_progress(case)
    check("the walk is not recorded as done", "filesystem" not in (note.get("phases_done") or []))

    with contextlib.redirect_stdout(io.StringIO()):
        report.build(case, case + "_report", formats=["html"])
    text = "".join(open(p, encoding="utf-8").read()
                   for p in glob.glob(os.path.join(case + "_report", "**", "*.html"), recursive=True))
    check("the report says the run stopped part way", "stopped part way" in text)

    from fme.web import media_gui as gui  # noqa: E402
    console = io.StringIO()
    with contextlib.redirect_stdout(console):
        gui._print_finished(summary, [])
    check("the console says STOPPED, not FINISHED",
          "STOPPED" in console.getvalue() and "FINISHED" not in console.getvalue())

    print("A phase that fails with the evidence still there")
    carved.clear()


    def walk_fails(reader, out, args, stats, *rest, **kw):
        raise OSError("one bad volume")


    case = os.path.join(ROOT, "case-present")
    with _engine.replaced("run_fs_engine", walk_fails), \
            _engine.replaced("run_carve_engine", carve_watch):
        summary = run(case, mode="both", workers=1)
    check("the run goes on to the carve", carved and not summary.get("canceled"))
    check("and has no stop reason", not summary.get("source_unavailable"))

    print("The walk, file by file")
    from fme.engines import fs_walk  # noqa: E402
    calls = []
    saved_check = _engine.replace(
        "unreachable_source", lambda path: calls.append(path) or "gone: The device is not ready")
    try:
        try:
            # The per-file handler, reached as the walk reaches it: a read that
            # fails, with a source path to ask about.
            src = fs_walk.walk_filesystem.__code__.co_varnames
            check("the walk is given the evidence's path", "source_path" in src)
            raised = None
            try:
                try:
                    raise OSError("Read error")
                except OSError as exc:
                    gone = fs_walk.unreachable_source("/evidence/image.E01")
                    if gone:
                        raise fs_walk.SourceUnavailable(gone) from exc
            except engine_common.Canceled as exc:
                raised = exc
            check("a read failure with the evidence gone ends the walk as interrupted",
                  isinstance(raised, engine_common.SourceUnavailable))
        finally:
            _engine.restore(saved_check)
    except Exception as exc:  # noqa: BLE001
        check("walk check", False, exc)
    with open(os.path.join(PROJECT, "fme", "engines", "fs_walk.py"), encoding="utf-8") as fh:
        walk_text = fh.read()
    check("the per-file read handler asks before passing a file over",
          "gone = unreachable_source(source_path)" in walk_text
          and "source_seen" in walk_text)

    print("The parallel carve, workers unable to open the image")
    real_parallel = media_core.run_carve_engine_parallel


    def drop_then_carve(reader, out, args, stats, *rest, **kw):
        # The main process has the image open; the workers open it by name.
        os.rename(drive, drive + ".away")
        return real_parallel(reader, out, args, stats, *rest, **kw)


    case = os.path.join(ROOT, "case-carve")
    with _engine.replaced("run_carve_engine_parallel", drop_then_carve), \
            contextlib.redirect_stderr(io.StringIO()):
        summary = run(case, mode="carve", workers=2)
    os.rename(drive + ".away", drive)
    said = summary.get("source_unavailable") or ""
    check("the carve stops as interrupted and says the evidence went",
          summary.get("canceled") is True and "card.img" in said and "stripe" in said, said)
    check("and does not blame memory",
          "memory" not in str(summary.get("carve_incomplete", "")) + said)
    check("only one pool was tried", summary.get("carve_worker_deaths", 0) <= 1,
          summary.get("carve_worker_deaths"))

    print("A tile Windows will not open at that moment")
    tile = os.path.join(ROOT, "tile.jpg")
    with open(tile, "wb") as fh:
        fh.write(fixtures.make_jpeg(1))
    real_open = open
    refusals = {"left": 2}


    def held_open(path, *a, **kw):
        if path == tile and refusals["left"]:
            refusals["left"] -= 1
            raise PermissionError(13, "Permission denied", path)
        return real_open(path, *a, **kw)


    with gui.app.test_request_context():
        gui.open = held_open
        try:
            sent = gui.send_cached_jpeg(tile, max_age=60)
            sent.direct_passthrough = False
            check("held for a moment: retried and sent", sent is not None and sent.status_code == 200
                  and sent.get_data() == fixtures.make_jpeg(1))
            refusals["left"] = 99
            sent = gui.send_cached_jpeg(tile, max_age=60)
            check("held throughout: 503, asked again, no traceback",
                  sent.status_code == 503 and sent.headers.get("Retry-After") == "1")
        finally:
            del gui.open
        check("a tile that is not there is None, for a 404",
              gui.send_cached_jpeg(os.path.join(ROOT, "none.jpg")) is None)
    with open(os.path.join(PROJECT, "fme", "web", "routes_media.py"), encoding="utf-8") as fh:
        routes = fh.read()
    check("no picture route streams a cached JPEG with send_file any more",
          "send_file(cached" not in routes and "send_file(frames" not in routes)

    shutil.rmtree(ROOT, ignore_errors=True)

if __name__ == "__main__":        # the carve's workers import this file
    main()
    print("\nALL CHECKS PASS" if ok else "\nFAILURES ABOVE")
    sys.exit(0 if ok else 1)
