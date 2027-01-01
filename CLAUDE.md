# CLAUDE.md — engineering handbook

Read this before changing anything. It is written for whoever works on
this next, which is usually a new session with no memory of the last
one.

**Dead code is not safe code.** `media_core.py` held two copies of the
parallel-carve machinery; the shadowed copy of `_parallel_carve_body`
was an improvement nobody had ever run, and promoting it recovered
nothing at all. If a function is unreachable, it is untested, and
"we already wrote that" is not a reason to trust it. The suite now
refuses duplicate definitions.

**Current focus (v2027.1.355).** v2027.1.355: two carving faults NIST's images found (CHANGELOG). **A length parser is given one byte more than the image has left (`limit` in `_carve_candidate`): a length equal to what is left is a file that ends there, a longer one means no end was found** -- so a parser that finds no end returns its `cap`, never less. `tests/test_file_at_image_end.py` tries each format at the very end of an image; **a new format measured by FME's own parser goes in its table.** Before that, v2027.1.354: the eight Windows failures explained (CHANGELOG). **A stored file's `rel_path` carries the separator of the system the run was made on: never look one up with "/" alone.** **A file another program may have open is replaced through `output.replace_file`, and failing to replace a CSV never stops manifest.json being written.** **A test closes the databases it opens (`closing(sqlite3.connect(...))` -- `with connect()` only commits) and never renames or deletes an open file.** Before that, v2026.12.353: the first full run of the tests on Windows (Windows Smoke Test, 23 of 251 failed). **Windows has no time zone database: `tzdata` is a requirement, bundled by the spec, and a build without it is refused** (`tests/test_time_zones_present.py`). **A test that stops, continues or kills a process uses `tests/_proc.py`, never `signal.SIGSTOP`/`SIGKILL`; a test that opens a file with `os.open` adds `O_BINARY`.** Before that, v2026.12.352: the first Security scans results, read and recorded in `docs/SECURITY.md` -- **an alert set aside is dismissed on GitHub with its reason and added to that file's tables; a rule is never switched off**, so a new alert in new code still shows. **Where a case's evidence is now is `meta.evidence_path` in its case.db** (`/api/case/evidence`, `media_gui.evidence_match`), which `registry.refresh` prefers over the manifest's path; the manifest is never rewritten. Before that, v2026.12.351: **every database is opened through `fme/sqlwatch.py` (`sqlwatch.named("case", path, ...)`), never `sqlite3.connect`** -- `tests/test_sqlwatch.py` refuses one; it times each statement under its text with the values taken out, and Help → Database activity (`/api/dbwatch`) shows it. **A new statement against a table that grows with the evidence gets its plan looked at** (`FME_SQL_AUDIT=<folder>` then `tools/query_audit.py`; `docs/QUERIES.md` is the list) -- an index where it reads a whole table for a few rows, and not otherwise: every index is written on every insert. A gallery sort gets its index on first use (`fileindex._SORT_INDEXES`). **A report over the hash server's whole log reads through `Accounts._report`**, a connection of its own, never under the lock every request takes. **Every reply carries `http_headers.HEADERS`, and nothing under `/api/` but the base map may be cached by a browser** (`request_guard.from_a_case`): a route that hands back case material needs nothing more, and must not be moved outside `/api/`. The security scans are `.github/workflows/security.yml` (pip-audit, CodeQL, ZAP), described in `docs/SECURITY.md`; a ZAP alert set aside goes in `.github/zap-rules.tsv` with its reason. Before that, v2026.12.350: **screening runs on a thread (`start_screening`, state in `SCREENING` by case folder) -- long work never inside a request**; read derived results through `_read_derived` (row-id order) and drop them through `drop_derived` (kinds expanded first) -- a query on `derived` by kind alone, or with `LIKE`, is a scan of the biggest table in the case. Before that, v2026.12.349: **a run keeps its options in its progress note (`resume_options`) and the case list resumes it through `_start_run(data, path, resume_dir=...)`** -- a new Start option the GUI sends must be added to `RESUME_OPTIONS` and to the fields `api_case_resume` rebuilds, or a resume silently drops it; **the window title is `status_title()`**, the one place progress is put into words for the title bar; **the console is kept by `diagnostics.install()`** -- print, never write to a saved stream handle, or Copy diagnostics will not have it. Before that, v2026.12.348: **the window is the default** (`launch_mode`, `serve_in_window`); closing with a run going asks through `_ask_yes_no` (MessageBoxW on Windows -- never a pywebview dialog inside the closing handler) and `stop_running_jobs()`; **tests start the GUI with `--no-browser`**, or they would open a window. Screening's skin rule is `screening.skin_mask` (hue/saturation/brightness, all ten Monk tones, `RULE` kept with each score) and faces are YuNet; **the NudeNet add-on lives in `STATE_DIR/addons/nudenet` and is never bundled** (`explicit.py`), checked by shape, recorded by SHA-256, and every score keeps the model's SHA-256; a screening result reaches a gallery entry only through `apply_screening`. And **how fast and how long** -- a running job's `_pace` (`fme/engines/pace.py`) is fed by the progress callback and read by `/api/status` through `_pace_of`, so the estimate is worked out when asked; only `BYTE_PHASES` get a speed, and only with a total. **A phase that reports bytes must report against a total** or it gets no estimate. The TSK walk lists first (`_count_walk`, `walk_filesystem(count=...)`) and reports bytes weighted by `_walk_weight` -- **change what the walk reads and change the weight with it**, or the walk ends short of or past its total; the listing must never stop the walk (any exception there means no total). Auto workers come from `disk_kind.plan` (spinning: `SPINNING_WORKERS`), decided in `run_extraction`, so the GUI passes `"auto"` through. An error counted in `stats["errors"]` is a warning in the log naming the file -- never a debug line. Before that, v2026.11.347: v2026.11.346's GitHub failures, all in tests. **A test that means the vendored reader sets `FME_NO_TSK=1`** -- GitHub's runners have pytsk3; **`wait_for_function` is given a function (`"() => ..."`), never a bare expression**, which the page's CSP refuses at once and a try around it hides. Before that, v2026.11.346: **the program's own state (case list, default hash store) is `STATE_DIR`** -- per account when frozen, carried over once from a sibling release folder (`_carry_over`); never write program state beside the .exe again, and never default evidence under Documents (OneDrive). The page: panels are sized from `--chrome-top` (`fitPanels`), Start lives in `#start-bar`, a hint toast is `toast(msg, false, {hint: true})` and goes with `clearHint()`, a tile's name is `shownName(f)`, and `tests/test_browser_flow_346.py` holds the review's layout to two rows of tiles at 1280 x 720. Before that, v2026.11.345: **a stored name begins with how the file was found** (`file_`, `deleted_`, `carved_`, `embedded_`, `database_`, `cache_`, `vic_`) -- a new engine picks one, and **a new prefix goes into `output._NAME_INDEX`** or a resume restarts the count; the vendored walk passes all four dates (`_vendor_dates`: `times()`, NTFS `stamps()`, FAT/exFAT readings); a physical drive that is gone stops the run (`_device_gone`), as do the vendored walk and a folder source. Before that, v2026.11.344: **a phase that fails asks `_stop_if_source_gone(image_path, exc)` first** -- if `engine_common.unreachable_source` finds the evidence unreadable (a drive that dropped), the run stops as `SourceUnavailable` (a `Canceled`, so `except Canceled: raise` passes it), with `source_unavailable` in the summary; the walk asks at the first unreadable file and the carve before retrying workers -- **a new phase's `except Exception` must call it too**. **A cached JPEG goes out through `send_cached_jpeg`, never `send_file(path)`**: on Windows an open during the tile maker's rename is refused. A carved record merged with a directory entry takes its times (`_merge_into`). Before that, v2026.11.343: the other tool's 2026.5.9 audited (docs/AUDIT.md). **AAPL ASTC 4x4 textures are un-tiled when HEAD word 12 is 1 (`textures.aapl_astc44_raster`); a length fitting neither layout is refused, never drawn short.** **The stored name is no guide to a file's evidence name** (the walk turns `@` into `_`): the texture renderer asks `textures.evidence_name` (set to `media_gui._evidence_name`) -- an `@2x` name swaps the bit order. **Any change to how a picture decodes bumps `textures.DECODE_VERSION`**: a case records the one that made it (meta `texture_decode`) and `_refresh_texture_renders` drops older renders and every pixel-derived result (`_DECODED_KINDS`) on open -- a new pixel-derived kind must be added there. A zip member's time is UTC only from its 0x5455 field (`sources._zip_utc_mtime`); a DOS date stays a reading. Before that, v2026.11.342: `.gitattributes` is `* -text` -- **no line-ending conversion anywhere**, or the Windows build carries CRLF copies of the vendored readers and fingerprints them (`fme version` then differs between the .exe and the same release from source); `tests/test_vendor.py` checks the rule. Before that, v2026.11.341: **a picture feature reads pictures through `imaging.read_array` (OpenCV first, then `imaging.open_image`), never `cv2.imdecode`/`cv2.imread` directly** -- OpenCV reads no HEIC, no GPU texture, and a CgBI PNG as black, so edit matching, content and face search and screening failed on pictures the gallery showed; `tests/test_decode_like_gallery.py` refuses a direct call. Before that, v2026.11.340: an opening case's state keeps `stages`, every stage passed (`_opening`) -- **a test asks the server what happened, never what a polling loop happened to catch**. Before that, v2026.11.339: the page draws a running job's held-but-undrawn files every 3 s (`liveDrawn`), not only when a poll brings some; how often the server reads a run's new files is `LIVE_REFRESH_SECONDS` (`FME_LIVE_REFRESH`) -- **a browser test that watches a run must shorten it, or a fast runner shows nothing until the end**. Before that, v2026.11.338: the other tool's 2026.5.8 audited (docs/AUDIT.md); qnxprobe 1.88 and ewfprobe 0.17.3 re-vendored; **a deleted FAT32 entry whose first cluster's high half reads zero is refused on a volume of 0x10000 clusters or more (`fs_walk._fat_first_cluster_ambiguous`, in both FAT paths)**; every deleted file read from released clusters carries `fs_walk.CONTENT_UNVERIFIED` in its note; **a read through an E01 chunk failing its checksum is logged by `VendorImageReader._note_damage` (`damage_log`) and the file's note says DAMAGED SOURCE through `_zero_mark`/`_zero_after_read`** -- the mark is now a 4-tuple, read it only through `_zero_filled_since`/`_damaged_since`. Before that, v2026.11.337: **a machine's grading (`set_category(..., only_if_undecided=True)`) is undo batch `casedb.AUTO_ACTION`, written one batch per category and set (`_apply_hash_categories` collects `writes`), and never what Ctrl-Z (`undo()` with no batch, `undoable()`) takes back; files the examiner's undo returns to ungraded go in `kept_ungraded` and no machine pass grades them** -- an undo followed by a store pass looked like the undo grading the page 0. Before that, v2026.11.336: **a run is checked against the hash store while it runs (`_LiveStoreCheck`, batches through `_apply_store_result(..., csv=False, only=...)`) and again by the server when it ends** -- never rely on the page to ask; a Project VIC export (Physical Analyzer's) is a Start source (`_vic_source_info`, `_import_vic_case`, `_categorize_from_vic` -- its categories go through `_apply_hash_categories` as kind "projectvic"); a case note travels with a contribution as the hash's `{"Description": ...}` record (`hashstore.described`, `_redescribe`) and fills an empty note on match (`_describe_from_store`, `set_note_if_empty`); the hash server returns a Description only for kind "case". Wellbeing: `body.blur-pixel` (SVG `#fme-pixelate`), `hideIfAsked()`, the break reminder (`breakEvery`, `workSince`, `BREAK_GAP`). Also rotate, brightness and contrast in the full-size viewer -- **the turn is on `.maskwrap` inside `.rotbox` (sized to the turned picture), and zoom moves `.rotbox`, placed at the frame's corner while zoomed; brightness is a filter on `.maskwrap`, never on the picture, where the blur and hidden screen put theirs**; the scale of a fitted picture is `fittedScale()` (its laid-out width), never its width on screen. Before that, v2026.11.335: **which files are not for grading is decided once, in `fme/review/setaside.py`**, for the gallery and the reports; **an awaited answer is applied only while `pageTicket` is the one it started with** (the store check put case A's result on case B); **opening a case again releases its earlier copies** (`_release_older_copies`, `RELEASED_JOBS`, 410 for a request naming one). Recovered SQLite databases and plists are not graded -- set aside as containers (`media_gui._not_graded`, `NOT_GRADED`), so the gallery's `container` flag now means "not for grading", not only "media came out of it". Before that, v2026.11.334: **a picture, video or audio file is never a container** (`embedded._is_media_itself`): a photo whose EXIF thumbnail came out of it was hidden from the gallery and left Uncategorized; old cases are corrected on open (`media_gui._media_holding_a_find`, so build entries through `_file_entries(rows)`, never one `_job_file_entry` at a time), and **the category bar counts what the gallery shows** -- a hidden container is not on it (`galleryquery.counted` returns None). The floor is **Python 3.11** (`fme.MIN_PYTHON`, checked at import). Before that, v2026.11.333: **no backslash, and no quote of the same kind, inside an f-string's braces** -- 3.12 allows both, the 3.11 floor neither, and GitHub's 3.11 job is the only check. Before that, v2026.11.332: the content model runs through ONNX Runtime on the cards (`fme/engines/accel.py`: CUDA, then DirectML, then ONNX Runtime on the processor, then OpenCV) -- **ask a session where it runs (`get_providers()[0]`) and time it (`_keep_real_cards`) before calling it a card**: ONNX Runtime falls back silently and DirectML lists the software renderer. `bench` measures it on the examiner's files. **Background work starts below normal and draws on one budget** (`gpu_video._run(background=True)`, `_lower_this_thread`); a decode the page waits for does not. **The gallery's counts and filtered list are adjusted for the decisions that changed** (`galleryquery.counted`, `Cache.visible`) -- so **anything that edits a job's entries in place must call `_entries_changed(job_id)`**, which replaces the list every cache is kept against; `tests/test_gallery_after_inplace.py` fails without it. Long work is never inside a request: display copies are made on a thread (`_playable_state`). Without a card, frames come from OpenCV (FFmpeg on the processor measured slower). Before that, v2026.11.331: v2026.11.331: a large case opens in the background (`_open_case_in_background`, polled at `/api/cases/opening`) and keeps its prepared entries in `.fme_files_cache.json`, keyed to the manifest and the release; `registry._manifest_facts` keeps the counts a refresh read from the whole manifest twice. **A request never decodes video for a tile**: posters (`/api/poster`) and cached-only frames (`/api/frames?cached=1`) answer at once and put the clip in front of the tile maker (`_prefill_ahead(..., replace=False)`), which now makes video frames too, on workers of their own; the page sends every frame request through one queue of two (`framesFor`), because six slow decodes held all six of the browser's connections and a grading saved 9.4 s late. FFmpeg, on the NVIDIA cards when it can, decodes before OpenCV does (`fme/engines/gpu_video.py`) -- **nothing on a card has been run here**; `tests/test_video_tiles.py` proves the commands with a stand-in, `docs/EXAMINER_TASKS.md` Session H is the real check. Display copies (`/api/playable`, `_playable/`) are renderings like `_previews/`. Phone extractions as zip or tar now have their caches joined (`sources._CacheSpill`); Chrome's Simple Cache video is rebuilt by the vendored chromiumcacheprobe (`fme/engines/chromecache.py`). Before that, v2026.11.322: v2026.11.322: the GitHub run (pytsk3, libewf, pycryptodome installed) found that a volume inside LVM or unlocked LUKS was read by nothing when TSK was present -- **a volume the vendored reader finds inside a container (`vendor_fs.inside_container`) is read by it whatever its kind**; run the suite with pytsk3 and pycryptodome before calling a reader change done. v2026.11.321 released FME under the MIT License. **Anything new that is bundled or vendored gets a line in `THIRD_PARTY_NOTICES.md`, and its license text in `packaging/licenses/` if the notices cite one**; the spec copies those and every bundled package's own license files (`packaging/notices.py`), and `tests/test_licenses.py` checks it. pillow-heif's wheels carry GPL-2.0 x265: a reason to look again before adding another binary codec. The project the vendored readers came from is named only in the README's Acknowledgments and in THIRD_PARTY_NOTICES.md; every other document still refers to it as "the other tool" (`tests/test_manual.py`). v2026.11.320 fixed what a review of .319 found (CHANGELOG, docs/AUDIT.md): the worst was a race -- opening case A then B before A answered graded A's files into B. Rules from it: **anything the page awaits and then applies takes `claimPage()` and drops the answer if `ticket !== pageTicket`**; **every route that writes by hash calls `_refuse_foreign(job, digests)` first**; machine gradings (hash sets, store, stash, C4All) call `set_category(..., only_if_undecided=True)`; grading and undo keep the stash in step through `_sync_stash`; a reader that can fail part way stores what it read through `_read_marked` (bounded "short", counted `read_short`); a progress note carries `run` (`_run_identity`) and a resume of a different run is refused; `_case_for` checks the case.db is still the same file. The page: `body.reviewing` (enterReview/leaveReview) hides the form and panels once a case is open; Display controls are homed in the stash at load (`homeDisplayControls`) -- still one copy each; `rememberAction` feeds Undo for flags and notes; `toast()` keeps a history. `tests/test_review_layout.py` checks the layout in Chromium at 1280 x 720. v2026.11.319 retired the old FAT32 browser (its `app.py`): its runs never became cases. There is one interface, `media_gui.py`; anything that starts a run must go through it, so the run is registered, gets a case.db and is checked against the hash store. `fat32_core` stays as the engine's FAT32 fallback. v2026.11.318 v2026.11.318 fixed 28 of 29 defects an outside review of .317 found (CHANGELOG, AUDIT.md). Three rules came out of it. **A grade is a number in one scheme: anything that carries a category from one place to another -- the stash (`region` column), a store match (`region`), a C4All index (`index_region`) -- carries the scheme too, and `media_gui._match_region` returning None means it is shown and never applied.** **Test the route, not the function under it**: the scheme leak passed a test that called `_apply_hash_categories` directly. **Every `CaseDB` method runs under `self._guard()`**, which rolls back a write that failed part way; never `with self._lock:` there. Also: a GET naming a path (`?path=`) needs the page's header like a write (`request_guard`); content and face descriptions are kept per model (`content_search.cache_name`, `faces_<pair>`); a non-US case's locked categories are `locked=2` and it records `min_reader_build`; storyboards are decoded into `.part` folders and renamed into place; LUKS opens through `unlock.open_vendored`. v2026.11.317 v2026.11.317 carves each assembled RAID array (`carving.run_raid_carve`, finds marked `partition="raid:<label>"` and kept out of the image's resume state) and hashes every member with Hash the source; adds regional category schemes (`fme/review/regions.py`) -- **a case's codes mean something only under its scheme: ask the case (`case.uncategorized`, `case.non_pertinent`, `case.severity_rank`, `case.scheme.vic_in/vic_out`), never `casedb.UNCATEGORIZED`, about an open case**, and a hash store's codes are in `store.region`; grayscale, masks (`case.set_masks`, viewing only) and storyboards (`video_frames` board, `/api/storyboard`); and ships the three image models in `fme/models/`, resolved through `fme/engines/models.py` (Settings path first, then the bundled file if its SHA-256 matches) -- every result carries `models.LEAD`. Open: multi-device Btrfs; face search untested on real faces. v2026.11.316 v2026.11.316 fixed four more defects real fixtures found: a file the vendored reader refuses (LZBITMAP) was dropped silently -- `vendor_unread_files` now; the run's credentials never reached `VendorImageReader` -- `open_image(path, credentials)` everywhere an image is opened, carve workers included; logical evidence is read entry by entry (`sources.run_logical_entries`); RAID and multi-disk LVM sets are assembled from their members (`vendor_fs.raid_members`, `walk_raid`; `--member`, `--find-members`). A stand-in for open_image or VendorImageReader in a test must take `credentials`. v2026.11.315 v2026.11.315 added thirteen real-evidence fixtures (`tests/test_real_evidence_fixtures.py`, provenance in `tests/fixtures/FIXTURES-PROVENANCE.md`) and fixed the five defects they found: an AFF4 (a ZIP) was read as a phone package -- test `image_readers.is_aff4` before treating any ZIP as a package; LVM read by the vendored reader was reported "not opened" (`_reconcile_containers`); "could not be read" was said of volumes that were read; the vendored reader's reasons were dropped (`vendor_fs.walk` now returns `walked`/`not_walked` with notes). Open: a run takes one image, so a RAID or multi-device volume is read from one member only. v2026.11.314 v2026.11.314 split media_core.py (8,829 lines) into eleven layered modules -- engine_common, image_readers, signatures, length_parsers, carve_judging, embedded, fs_walk, deleted_recovery, carving, volume_survey, sources -- each importing only the ones before it; media_core keeps the options, run_extraction and the CLI (about 1,700 lines) and re-exports every name. The split moved statements without changing them. **Two rules come with it:** a new function goes in the lowest module whose names it uses, never back into media_core by habit; and a test replaces an engine name with `tests/_engine.py`, never `media_core.X = ...`, which does not reach the module that calls X (`tests/test_patch_targets.py` refuses it -- it found sixteen such replacements when the split was made). v2026.11.313 v2026.11.313 fixed what a third outside review found (CHANGELOG): the hash server returns only `hashsets.VIC_SHAREABLE_FIELDS` of a record, refuses plain HTTP off loopback without `--insecure`, and logs unrecognized tokens; every stored name goes through `OutputManager._dest`, which now cleans it and refuses a path outside the case -- **keep every new stem going through store()**; a run records the acquisition's own hashes and, with `hash_source`, verifies the source (`fme/engines/evidence_hash.py`), and `manifest.json.sha256` sits beside every manifest; read-only SQLite opens go through `fme.sqlite_uri.ro_uri`, never `f"file:{path}"` (`tests/test_sqlite_uri.py` refuses one); one folder-walk depth limit (`WALK_DEPTH_LIMIT`). New: View → Case map (MapLibre, assets in `fme/web/ui/maps/`). v2026.11.312 v2026.11.312 gave the hash server's page an NSRL and a Project VIC section with counts by category, and fixed three ways a Project VIC set lost its categories on import -- read a VICS Category through `hashsets.vic_category`, never `isinstance(int)`. v2026.11.311 closed the two items v2026.11.310 left open (reprocess buttons; C4All stale disc folders). v2026.11.310 fixed what a second outside review found (CHANGELOG); a file read short or across zero-filled sectors is now bounded "short" wherever it is stored -- keep that true of any new reader. Before that (v2026.11.309): The gallery pages from the server for a
case past 20,000 files; AUDIT.md "Open" 3 is what a very large case still
costs. Before that: BitLocker, LUKS and ReFS are done — each turned out
to be "the volume reports nothing and an examiner cannot tell that
from an empty disk" rather than a missing fixture. The
duplicate-definition sweep is done: an AST check of every module
outside `fme/vendor/` finds no name defined twice. v2026.11.272
fixed what an outside review found (CHANGELOG); the parallel carve now
shares one judge of a header (`_carve_candidate`) and one scan
(`_detect_range`) with the serial carve -- **keep it that way**, since
the copies drifting apart is how the parallel carve came to lose files,
and `tests/test_parallel_merge.py` is the check. Next: the open question
of whether to wire up the vendored BitLocker unlocker. The
six examiner sessions in `docs/EXAMINER_TASKS.md` are waiting on
hardware this environment does not have; until they are run, NTFS,
exFAT, APFS, HFS+ and E01-through-libewf are untested by the people
who wrote them.

**The carve has one judge of length, and it is mediacarve** (v2026.11.274,
`fme/engines/carve_judge.py`), reached only through `_carve_candidate`.
Since v2026.11.275 the embedded scan calls `_carve_candidate` too, over a
`BytesReader`, rather than its own copy of the logic -- so there is no
second judgment anywhere a length is decided; keep it that way. Every
carved and embedded record carries `bounded` (header / parsed / capped).
**A volume TSK refuses goes to `fat32_core`** (v2026.11.276): TSK follows the FAT specification's cluster-count rule and refuses FAT32 volumes under 65,525 clusters, which includes both committed FAT fixtures -- so on a machine with pytsk3 those fixtures test `fat32_core`, not TSK. `make_media_test_image.py --spec-fat32` builds one that is FAT32 by the specification (v2026.11.277); `tools/verify.py` uses it to compare TSK and `fat32_core` file by file. Checks that count files are how three FAT checks passed while TSK read nothing: name the files and the reader.
**There is one PyInstaller spec, `packaging/fme.spec`**, built by
`build_exe.py` (the documented command) and `packaging/build.py`. A second
spec at the root drifted until its builds had no interface page, no
vendored readers and no OpenCV; `tests/test_packaging.py` now refuses a
second spec and checks that every by-name import resolves on the spec's
pathex, not merely that its name is written there. Test fixtures must be
media that decodes: `make_jpeg` was header stubs, and the carve passed every
check on them while being wrong about real JPEGs.

**What this program is for.** A digital forensic examiner recovers
media from seized devices and grades it, and the output goes into
criminal proceedings. A silent wrong answer here is worse than a loud
failure, and "the tests pass" is not the same as "it works". Several
features in this repository were once shipped complete, tested, and
unreachable from the program.

---

## 1. Architecture

A Python package with one engine and several faces. `fme/engines/`
reads evidence — file systems, carving, phone extractions, containers,
databases — and writes a manifest; `fme/review/` holds what an examiner
decides about it, in a per-case SQLite file, plus the shared hash store
and its server; `fme/exports/` turns a finished case into reports and
into the formats other tools read; `fme/web/` is a Flask application
serving a single-page interface that drives the engine over HTTP.

Nothing in `engines/` knows about the web, and nothing in `exports/`
changes a case. The dependency arrow points one way: web → exports →
review → engines.

## 2. Entry points and what flows where

| you run | what happens |
| --- | --- |
| `python -m fme gui` | the Flask app; everything an examiner does |
| `python -m fme extract -i <source> -o <dir>` | one run, no interface |
| `python -m fme version` | version and a fingerprint of the code present |
| `python -m fme doctor` | what is installed on this machine |
| `python -m fme hashserver --store <db>` | the shared hash store |
| `python tools/verify.py` | what this machine can actually read |
| `python tools/validate.py` | the validation protocol, writes a record |

**The flow of a case.** A source is opened by a reader
(`ImageReader`, the vendored acquisition readers, or a folder) →
`run_extraction` walks file systems, recovers deleted entries, carves
unallocated space and looks inside containers → every recovered file
goes through `OutputManager.store` (`fme/engines/output.py`, re-exported
by `media_core`), which hashes it as it writes and commits its record to
`manifest.db` (one transaction per file, or per duplicate together with
what it taught the kept file) and then appends the same row to
`manifest.csv` → `manifest.json` is written at the end
→ the examiner's decisions live in `case.db` beside it, never in the
manifest → reports and exports read both.

**The files that matter most.** `manifest.db` is the record
(`fme/engines/manifestdb.py`, since v2026.11.306): resume and the rebuild
of an interrupted run (`fme/review/recover.py`) read it. `manifest.csv` is
written row by row beside it for people, Excel and the live gallery, and
`manifest.json` at the end; a case from before v2026.11.306 has only the
CSV, and both readers still accept that. A case folder with no
`manifest.json` is not an empty case.

## 3. Conventions

- **Comments say why, not what.** A comment explaining what the line
  below does is noise; one explaining why it is that way, or what went
  wrong when it was not, is the only documentation a later session
  gets.
- **American English** in everything the examiner reads.
- **A key is never written down.** Passwords and key files for encrypted
  volumes live in an `unlock.Credentials` for one run: a parameter of
  `run_extraction`, never an option, never in stats, the summary, the
  progress note, the log, `JOBS` or a report. Record which volume was
  opened and with what kind of key (`unlock.opened_line`), never the
  secret. `tests/test_unlock.py` searches every file a run leaves for the
  password; a change that fails it has leaked one.
- **Times go through `timeutil`, in and out.** A record's `captured`,
  `crtime`, `mtime`, `atime` and `ctime` hold instants only; a zone-less
  reading (FAT, a camera clock) lives in `recorded_times`.
  `timeutil.settle()` sorts them in `OutputManager.store`; read them with
  `timeutil.stored()`, `instant()` or `reading()`, never `rec["mtime"]` or
  `rec.get("captured")`. Three releases running fixed a reader that cut a
  time's string and lost or misused its zone; `tests/test_time_model.py`
  now refuses any reader in `exports/`, `review/` or `web/` that goes around
  the accessors.
- **Tests are scripts, not a framework.** `python tests/test_x.py`,
  prints what it checked, exits non-zero on failure. Each is readable
  top to bottom as a statement of what is true.
- **Every test uses its own directory**, `"/tmp/name-" + str(os.getpid())`.
  Fixed paths let concurrent runs delete each other's work, which cost
  nine sessions of a phantom bug.
- **The version is one incrementing integer.** No major or minor part:
  the numbers must compare numerically for the hash store's version
  floor, and a `1.4.2` would advertise a compatibility promise this
  project does not make.
- **Bump `VERSION` and `fme/VERSION`, add a CHANGELOG entry, and
  repackage** for every change that ships. Releases are numbered
  Year.Month.Build (`2026.11.271`): the year and month of the day the
  release is made, and a build counter that carries on from the old single
  integers and never resets. `pyproject.toml` carries the same string. Code
  that compares releases uses `fme.build_number()`, never the first number.
- **Vendored code is never edited.** `fme/vendor/` is third-party and
  must stay byte-identical to what was published; `tests/test_vendor.py`
  enforces it.

## 4. Before you call anything done

```
python tests/test_<the one you touched>.py     # while working
for t in tests/test_*.py; do python3 "$t"; done # before packaging
python tests/test_browser.py                    # if you touched the UI
python tools/verify.py                          # if you touched a reader
```

Then unpack the zip somewhere clean and run the suite again from
there. A test that passes in the working directory and fails from the
package has found a file that was never shipped, and that has happened
here.

## 5. Gotchas — the things that have actually bitten

**Shipping something unreachable.** Five features were written, tested
and never wired to anything an examiner could press. Before claiming a
feature exists, press the button or call the endpoint. `grep` for the
function name from the interface.

**media_core re-exports; it does not own.** Since v2026.11.314 most of the
engine lives in the modules media_core imports from. `media_core.X` reads
the right object, but `media_core.X = stand_in` rebinds only media_core's
name: carving.py and the rest still call the real X, and a test that did
that passes for a reason other than the one it states. Use
`tests/_engine.py` (`replace`, `restore`, `replaced`), which rebinds X in
every engine module that binds it.

**Route modules copy, they do not reference.** `fme/web/routes_*.py`
copy media_gui's namespace at import. Shared mutable things -- the
app, the job table -- work. Anything media_gui **rebinds** does not:
the copy keeps its import-time value. `OUT_ROOT`, `STORE_PATH` and
`DEFAULT_IMAGE_PATH` are rebound at run time and must be read as
`_core.NAME`. The examiner found this as "the results folder cannot
be changed".

**Moving code out of `media_gui.py`.** The route modules
(`fme/web/routes_*.py`) are imported at the end of `media_gui.py`, and
each binds the names it needs from there. A module-level constant that
travels with a route leaves the page's sight and the page 500s —
`CONVERTIBLE` and `THUMB_EDGE` did, then `REPORTS: dict = {}` did,
because the guard checked `ast.Assign` and that is an `ast.AnnAssign`.
`tests/test_endpoints.py` now refuses a route file containing anything
but routes.

**A large case is never on the page.** Past `PAGED_THRESHOLD` (media_gui)
`files` is empty and `paged` is true: the gallery is `pv.files`, the page the
server sent, and `visible()` returns only it. Anything new that needs more
than the page -- a count, every match, a group -- asks `/api/gallery/query`,
and the server's answer must be the page's own (`tests/test_gallery_parity.py`).
Use `caseSize()` and `lookup()`, not `files.length` and `files.find`. Run
the browser tests with `FME_PAGED_THRESHOLD=0` as well as without:
`tests/test_gallery_paged.py` is the paged path's own check.

**The page is three files.** `fme/web/ui/page.html`, `styles.css`,
`app.js`, assembled at import. `app.js` is real JavaScript — run
`node --check` on it.

**The interface's controls exist once.** The Display tab moves the real
controls into the ribbon rather than rebuilding them; the ribbon
redraws with `innerHTML`, so they are rescued into a hidden holder
first (and put there at load, `homeDisplayControls`, so the toolbar does
not change when the tab is first opened). Two copies of a control means
one stops working.

**`pytsk3` is The Sleuth Kit.** Comparing our NTFS output against
`icat` is the same library answering twice. The independent pair is
`pytsk3` versus the vendored reader (`FME_NO_TSK=1`).

**Ask `tsk_enabled()` and `tsk_kinds()`, never `pytsk3 is None`.** The
decision "does TSK read this run" was made in five places and only two
honored `FME_NO_TSK`, so on every machine with pytsk3 the cross-check
compared TSK with itself (v2026.11.306). And "TSK is installed" is not "TSK
reads APFS": the pytsk3 on PyPI has no `Pool_Info`, so `tsk_kinds()` leaves
APFS to the vendored reader. `tests/test_tsk_switch.py` and
`tests/test_real_volumes.py` are the checks.

**This environment can have TSK and libewf.** PyPI is not reachable, but
GitHub is: libewf from its release tarball (`./configure --enable-python`),
pytsk3 from the py4n6/pytsk repository with sleuthkit cloned at the tag
its update script names, and TSK's own tools from the sleuthkit
release tarball. Run the suite with them and without them (a
`PYTHONPATH` directory holding a `pytsk3.py` and `pyewf.py` that raise
ImportError hides them): the four defects in v2026.11.306 were visible
only with them.

**A format with no length field can carve one frame long.** AMR and
SILK have no length anywhere, so the end is found by walking frames,
and unrelated bytes after the file pass that test about 1.8% of the
time. `docs/VALIDATION.md` §5.11.

**Custom signatures are interface-only.** They are saved through
`/api/signature/save` and applied to a run started from the page. There
is no `--signatures` flag on `extract`, so a command-line run cannot
use them.

**Claims in documentation are checked too.** `tests/test_manual.py`
fails if the validation document stops saying what has not been
tested, or if its limitations section becomes shorter than its claims.

**A resume point is the first thing not yet stored, not the first thing
not yet scanned.** The parallel carve's note once said the first
unfinished stripe while the merge still held records below it; a cancel
there lost them to both runs (v2026.11.278). Anything that writes
`run_state.json` must keep every unstored find in front of the offset.

**Never rewrite a case file from a partial read.** `OutputManager` with
`resume=True` rewrites manifest.csv and duplicates.csv from what it read;
a read that stops early must refuse (`ManifestUnreadable`), not return.

**Hash store writes roll back on error** (`_rolls_back`). Each thread has
its own connection and the servers keep their threads, so a write left open
by an exception holds SQLite's only write lock until that thread commits
again -- every other writer meanwhile gets "database is locked".

**A reader that can hang or crash runs through `fme/engines/isolated.py`.**
The ESE reader loops forever on a truncated file; the texture decoder can
segfault. In-process, either ends the examiner's session. Add a worker to
`isolated.WORKERS`, never a bare subprocess: that is what makes it work in a
frozen build, where there is no interpreter to call.

**An SQLite connection that is only read from must not hold a transaction.**
`fme/review/fileindex.py` first leaked Python's implicit transaction from an
`INSERT`, which pinned a snapshot of the attached case.db: gradings stopped
reaching the page and nothing errored. Connections there use
`isolation_level=None` and explicit `BEGIN`/`COMMIT`.

## 6. Debugging: hypotheses before changes

When something fails and the cause is not obvious, **write down five
hypotheses before changing a line**, each with how to tell whether it
is true, and test the cheapest one first.

This is not ceremony. The intermittent test failure in §5 took nine
sessions because each session took its most plausible hypothesis,
fixed something real, and shipped — twice fixing a genuine bug that
was not the cause. The actual answer, that the test's own random
padding was being read as an audio frame, would have been on any
five-item list, and the test for it was thirty seconds of arithmetic.

Two rules that came out of that:

- **Instrument before fixing.** Add the counter, reproduce, read it.
  The probe that cracked the AMR bug did so by producing *nothing* —
  which ruled out the half of the search space I had been working in.
- **A fix that does not change the symptom was not the fix.** Keep it
  if it corrects something real, say so plainly, and keep looking.

## 7. Where the honest state of things is written

- `docs/VALIDATION.md` — what the program does, how it was tested,
  and at equal length what it does not do. Written to be disclosed.
- `docs/EXAMINER_TASKS.md` — what only the examiner can run, because
  this environment lacks the hardware or libraries.
- `docs/AUDIT.md` — comparison with the other tool in this space, and
  open findings.
- `docs/DEPLOYMENT.md` — installing, versions, the shared store.
- `CHANGELOG.md` — every change, including the ones that were wrong.

When you find that something does not work, write it in the relevant
document in the same change. A known limitation is a feature; an
unknown one is a liability.
