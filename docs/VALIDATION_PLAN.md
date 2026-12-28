# FME Validation Plan

Det. Christopher A. Tankelewicz (ThinkTank4n6) · draft of December 6, 2026

This is the plan for validating Forensic Media Extractor against NIST
reference data with the Forensic Tool Validator (FTV). It is a plan, not a
result: until a signed validation report is published with a release, the
testing FME has had is the testing described in
[VALIDATION.md](VALIDATION.md), done by the people who build it.

## Purpose and scope

This plan establishes, with published evidence, what Forensic Media Extractor (FME) recovers correctly, what it misses, and how often — for every stable release, before any lab relies on it.

**In scope** — the functions an examiner's testimony rests on:

- **Active file listing and extraction** from FAT12/16/32, exFAT, NTFS, ext2/3/4, HFS+ and APFS.
- **Metadata-based deleted file recovery** (names, content, timestamps).
- **Signature-based carving** of images and video from unallocated space, including fragmented, braided and partial files.
- **Image formats**: raw (dd), split raw, E01/Ex01, and the phone-extraction packages FME reads (UFDR, GrayKey).
- **Hashing and integrity**: MD5/SHA-1/SHA-256 of every output file and of the source; known-file matching against a reference hash set.
- **Reproducibility**: the same image and options give the same results on a second run and on a second machine.

**Out of scope** for this plan — documented separately as leads, not findings: skin-tone screening, NudeNet, content similarity and face matching. Their results order a backlog; they are never the basis of a finding, so they are measured for usefulness, not certified.

**What a pass means:** the release met the stated thresholds on the stated data on the stated date. It does not certify FME for data unlike the test sets, and each lab still verifies the release on its own hardware (ISO 17025 requires it).

## Standards it follows

FME is validated as an in-house developed tool under SWGDE's minimum requirements, using NIST's test methods and NIST's reference images, and documented so an ISO 17025 lab can review it rather than repeat it.

| Standard | What it requires of FME | How this plan meets it |
| --- | --- | --- |
| [SWGDE 18-Q-001 v2.1](https://www.swgde.org/18-q-001-2) (Mar 7, 2024), §5.3.2 recovery and carving tools | Known-dataset test; carving needs a contiguous and a fragmented file in unallocated space; deleted file recovery needs a contiguous, a fragmented and a partially overwritten file | CFReDS DFR cases 01, 02/03 and 07; carving levels L0–L5 |
| SWGDE 18-Q-001 §5.6 in-house developed tools | Test at first use and at **every revision**, on a dataset other than the one used in development; independent testing recommended; large packages need requirements, a method and published results | Every stable release runs the full suite; FME's own fixtures are excluded from scoring; an outside examiner repeats the run (see How it runs) |
| SWGDE 18-Q-001 §6 documentation | Purpose, tester, date, procedure, datasets with expected results, results, anomalies, limitations | The report format below has exactly these sections |
| [NIST CFTT](https://www.nist.gov/itl/csd/secure-systems-and-applications/computer-forensics-tool-testing-program-cftt) deleted file recovery and file carving specifications | Defined test cases with ground truth | Test cases named as NIST names them (DFR-01…DFR-17, carving L0–L5), so results compare with NIST's published reports on other tools |
| [UK Forensic Science Regulator, Method validation in digital forensics](https://www.gov.uk/government/publications/method-validation-in-digital-forensics/method-validation-in-digital-forensics-accessible) (Issue 2, Jul 2024), following ILAC-G19 | The lab using a method must show it is validated, and may rely on a developer's records after reviewing them; a software update needs at least a recorded impact assessment | Each report is complete enough for a lab's review; each release's changelog states which validated functions changed |

Two consequences shape everything below. FME counts as an in-house tool, so **every revision** is tested, not just major versions. And because the onus is on the lab using it, FME's job is to hand each lab a validation record it can review and accept, not to claim the lab is covered.

## Test data

Three NIST CFReDS collections cover deleted file recovery and carving with published ground truth; a fourth set, built and published by the FME project, covers what NIST has no images for.

| Set | Contents | Ground truth | FME functions tested |
| --- | --- | --- | --- |
| [CFReDS DFR test images](https://cfreds-archive.nist.gov/dfr-test-images.html) | Cases DFR-01 to DFR-17 (with 01-recycle, 05-braid, 05-nest, 07-one/two, 11-mft, 11-compressed), each as FAT, exFAT, NTFS and ext images; DFR-01 and DFR-04 also HFS+. FAT images hold FAT12/16/32 partitions, ext images ext2/3/4 | NIST's [setup and layout document](https://cfreds-archive.nist.gov/dfr-images/setup-july-10-2012.pdf) | Active listing, deleted file recovery, names (non-ASCII in DFR-04), timestamps, overwritten files, deep paths, large directories |
| [CFReDS file carving images](https://cfreds-archive.nist.gov/FileCarving/index.html) | Six levels × five file types = 30 images, named `L0_Graphic.dd` … `L5_Video.dd`: L0 contiguous, L1 fragmented in order, L2 out of order, L3 missing fragments, L4 nested, L5 braided | Each file's size, start and end sector, plus the original files | Carving of graphics (JPG, PNG, BMP, GIF, TIF, PCX) and video (MP4, AVI, MOV, FLV, MPG, WMV). Documents, archives and audio are run but not scored: FME does not claim them |
| [CFTT carving test-report images](https://cfreds-archive.nist.gov/filecarvingtestreports.html) | The 8 graphic and the video images NIST used for its published carving reports, with NIST's creation and analysis scripts | NIST layouts and scripts | Same as above, scored exactly as NIST scored commercial tools, so FME's results sit beside theirs |
| FME reference set (to build) | APFS and HFS+ volumes; E01/Ex01 and split-raw copies of the DFR images; an iTunes backup; UFDR and GrayKey packages; HEIC, WebP and Live Photo media; pictures inside SQLite, PDF and Office files | A ground-truth manifest written when each image is made, published with it | Formats CFReDS lacks; that every container gives the same results as its raw image; embedded media |

Every downloaded image is checked against the MD5 and SHA-1 NIST publishes with it, and its SHA-256 is recorded in the dataset manifest; a mismatched image is not used.

The container-equivalence test is cheap and strong: convert each DFR image to E01 and split raw, run all three, and require identical results. A difference is an image-reader bug, whatever the ground truth says.

NIST's DFR page warns that cases 02, 03, 05, 05-braid and 05-nest "often give interesting results, especially on FAT": those are reported case by case, never folded into an average.

## What is measured

Every result is compared file by file with the ground truth, by SHA-256 of content, never by name or count alone. A release passes only if it meets every threshold in the table; anything below threshold is published as a limitation, not hidden in an average.

| Function | Measured | Pass threshold |
| --- | --- | --- |
| Active file listing | Files listed vs ground truth; names (including non-ASCII), paths, sizes | 100% on DFR-11, 15, 16, 17 |
| Deleted file recovery, contiguous | Deleted files found; content byte-exact; name; size | 100% exact on DFR-01, 04, 06 |
| Deleted file recovery, fragmented | Content byte-exact, partial, or wrong | Recorded per case; **zero silent wrong content** (a file built from another file's blocks must be marked as such) |
| Overwritten files (DFR-07, 08, 10) | Reported as overwritten or partial, or presented as recovered | **Zero** overwritten files presented as fully recovered |
| Timestamps | Created, modified, accessed vs ground truth, in UTC, per file system | 100% match where the file system records the value; a value the file system lacks is shown empty, never guessed |
| Carving L0, contiguous | Files carved byte-exact | 100% for claimed formats |
| Carving L1–L5 | Byte-exact, partial (labeled), wrong (unlabeled) per file | Recorded per level and format; **zero unlabeled wrong files** |
| Container equivalence | Results from E01, split raw and raw of the same image | Identical output manifests |
| Hashing | MD5/SHA-1/SHA-256 of each output vs an independent tool; source hash vs the E01's stored hash | 100% agreement |
| Reproducibility | Two runs, and a second machine, same image and options | Identical manifests (paths, hashes, flags); run times excluded |
| Throughput (recorded, not scored) | MB/s per phase, peak memory | Reported for planning only |

Three outcomes per file, never two: **exact** (SHA-256 matches), **partial** (some of the original, and FME says so), **wrong** (content not the original's). "Wrong but labeled" is a limitation; "wrong and unlabeled" fails the release.

False positives are counted too: carved or recovered files that match no ground-truth file and are not marked as fragments. Their rate is reported per image.

## How it runs

The Forensic Tool Validator (FTV) runs every case unattended, compares FME's output with ground truth, and writes the results and the report; an examiner only starts it, reads the anomalies, and signs.

1. **Freeze the dataset.** A dataset manifest lists every test image with NIST's MD5/SHA-1, its SHA-256 and its ground-truth file. FTV refuses to score against an image whose hash does not match.
2. **Record the environment.** FME's version and the SHA-256 of the release zip; Windows build, CPU, RAM, disk type; FTV's own version; the date and the tester.
3. **Run FME from the command line**, one case per image, with options fixed in a run profile kept with the dataset (the defaults, and one profile per optional feature that is scored). The GUI is not used for scoring: the command line is what reproduces exactly.
4. **Compare.** FTV matches output to ground truth by SHA-256 of content and by sector ranges for carving, sorts each file into exact / partial / wrong, and counts false positives.
5. **Repeat for reproducibility.** The same profile runs a second time, and container copies (E01, split raw) run once; FTV compares manifests.
6. **Write the results.** One machine-readable results file (JSON) and the human report (next section). FTV marks the release PASS only when every threshold is met.
7. **Review and sign.** The examiner reads every anomaly, records an explanation or a defect number, and signs the report. The results file's SHA-256 is printed in the signed report.
8. **Independent repeat.** An examiner outside the FME project runs FTV on the same release and dataset on their own machine. Matching results are what make the report more than self-testing.

**Two tiers of running:**

| When | What runs | Time |
| --- | --- | --- |
| Every commit (GitHub Actions) | DFR-01, 04, 07 and L0/L1 graphics, raw only | Minutes; a regression gate, not a validation |
| Every stable release | Everything above, plus the reproducibility and container runs | Hours; produces the published report |

A preview build is never validated and the report says so; only stable releases carry a validation report.

## Report format

Each stable release gets one signed validation report, laid out in SWGDE 18-Q-001 §6 order so a lab's reviewer can check it against the standard line by line, plus the results file it was written from.

**The report (PDF, published with the release):**

1. **Summary** — release, date, PASS or FAIL, and every limitation in one list.
2. **Purpose and scope** — the functions validated and those not claimed.
3. **Tester and reviewer** — names, agencies, and the independent repeat.
4. **Environment** — as recorded in step 2.
5. **Procedure** — the run profiles and FTV version.
6. **Datasets** — each image with its hashes and its source page.
7. **Results** — one table per function: case, file system or format, files expected, exact, partial, wrong, false positives, pass or fail.
8. **Anomalies** — each one with its explanation or defect number.
9. **Limitations** — what FME does not do, or does with a stated error rate.
10. **Changes since the last validated release** — which validated functions changed, from the changelog.
11. **Signatures** — tester and reviewer, with the results file's SHA-256.

**One results row** (the JSON file holds one per file; the report's tables are built from it):

```csv
release,dataset,case,fs,image_sha256,expected_path,expected_sha256,found_path,found_sha256,outcome,note
2027.01.360,cfreds-dfr,DFR-02,ntfs,9f2c…,/dir/frag.jpg,4ab1…,deleted_000012.jpg,4ab1…,exact,
2027.01.360,cfreds-dfr,DFR-07,fat,77d0…,/over.jpg,c3e9…,deleted_000014.jpg,0e11…,wrong,flagged overwritten
```

The report is signed with the examiner's agency certificate; the release notes carry the report's and the results file's SHA-256 so anyone can check both have not changed.

## Limits, schedule and next steps

The first signed report can be out by March 1, 2027, if the reference set and FTV's CFReDS adapters are built over the holidays.

**Known limits of this plan:**

- **CFReDS is old and small.** The images date from 2012–2015, hold at most a few hundred files, and have no APFS, HEIC or phone data. They prove correctness on known layouts, not behavior on a 500 GB drive; the FME reference set and a recorded large real-world run fill part of that gap.
- **Ground truth for the FME reference set is FME's own.** It is written when each image is made, by a script separate from FME, and published so others can check it — but until someone outside the project rebuilds one, it is self-made.
- **Screening and NudeNet are not validated here.** They are leads; a usefulness study (how much earlier relevant files surface) is separate work.
- **One maintainer.** The independent repeat needs a second examiner at another agency; without one, the report must say it is self-tested.

**Proposed schedule** (not committed; the stable-release freeze on January 31 gates everything after it):

| Milestone | Dates |
| --- | --- |
| Reference set + ground truth | Dec 14, 2026 – Jan 10, 2027 |
| FTV adapters for CFReDS | Dec 14, 2026 – Jan 17, 2027 |
| Per-commit gate live | Jan 17, 2027 |
| Stable release frozen | Jan 31, 2027 |
| Full run + anomaly review | Feb 1 – Feb 14, 2027 |
| Independent repeat | Feb 15 – Feb 28, 2027 |
| Signed report published | Mar 1, 2027 |

**Next steps:**

- [ ] Download the three CFReDS collections and record their hashes in the dataset manifest
- [ ] Write FTV adapters that read NIST's DFR layout document and carving layouts into ground truth
- [ ] Script the FME reference set (APFS, E01/split copies, iTunes backup, UFDR, HEIC)
- [ ] Ask an examiner at another agency to do the independent repeat
- [ ] Decide the first stable release and freeze its features

## Sources

- [SWGDE 18-Q-001 v2.1, Minimum Requirements for Testing Tools Used in Digital and Multimedia Forensics](https://www.swgde.org/18-q-001-2)
- [UK Forensic Science Regulator, Method validation in digital forensics](https://www.gov.uk/government/publications/method-validation-in-digital-forensics/method-validation-in-digital-forensics-accessible)
- [NIST CFTT program](https://www.nist.gov/itl/csd/secure-systems-and-applications/computer-forensics-tool-testing-program-cftt)
- [CFReDS DFR test images](https://cfreds-archive.nist.gov/dfr-test-images.html)
- [CFReDS file carving images](https://cfreds-archive.nist.gov/FileCarving/index.html)
- [CFTT file carving test-report images](https://cfreds-archive.nist.gov/filecarvingtestreports.html)
