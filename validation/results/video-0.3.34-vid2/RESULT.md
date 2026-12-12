# F-VID-2 re-run: pictures without their reference pictures are now named

Finding F-VID-2 (`validation/results/video/REPORT.md`, "Failures" 2): after the camera freeze in the `freeze` case,
the camera resumed with two predicted pictures (frame indices 373 and 374) whose reference pictures were never
sent. They decode to concealed content, Sentinel's per-picture hashes seal that content, and nothing said so.

The pictures cannot be made right: they are stored byte for byte, as they should be. The fix makes Sentinel
disclose them (docs/03 §3, "Pictures without their reference pictures"). So the acceptance criteria of TC-VID-01
and TC-VID-03 are unchanged, and the freeze case still fails them, as it must. What is new is checked by
`check_vid2.py` (this folder): every concealed picture is named by Sentinel, by file, line of the per-picture list
and time, and nothing else is named.

Run 2026-12-12 by the developer's assistant, on the development PC, from branch
`fix/vid2-pictures-without-reference` (based on `validation/0.3.33`, 0cb3d91). Not an independent evaluation.

## Commands

From the repository root, with `PYTHONPATH="src;tests;tests/unit;tests/integration"` and
`SENTINEL_TEST_TOOLS_DIR="<repo>/dist/Sentinel/ffmpeg"` (the bundled FFmpeg n9.0.2, as delivered):

1. `python validation/tests/video/refstream.py WORK/ref --seconds 100` (ref.ts SHA-256 `b1756665…2ee0b6`, the
   same as the 0.3.33 run; losslessness check passed)
2. Before the fix (unchanged 0cb3d91): `python validation/tests/video/record_cases.py WORK --cases freeze --reps 1,2,3`
3. After the fix: `python validation/tests/video/record_cases.py WORK --cases freeze,clean4,clean10,outage --reps 1,2,3`
4. `python validation/tests/video/analyze.py WORK OUT` (unchanged; the test scripts and criteria were not edited)
5. `python validation/results/video-0.3.34-vid2/check_vid2.py WORK OUT check.json`

## Results

**Before the fix** (`before/`): freeze r1, r2, r3: TC-VID-01 and TC-VID-03 FAIL on frame indices 373 and 374
(file `seg_000003.ts`, lines 43 and 44), as in the 0.3.33 report. The only mark on that file was the warning
`internal_timestamp_gap`; no log entry. `check_vid2.py`: **FAIL** in 3 of 3 (2 concealed, 0 named).

**After the fix** (this folder): 12 runs.

| Run | TC-VID-01 | TC-VID-03 | Concealed pictures (analyze.py) | Named by Sentinel | check_vid2 |
|---|---|---|---|---|---|
| freeze r1 | FAIL | FAIL | 373, 374: `seg_000003.ts` lines 43, 44 | `seg_000003.ts` lines 43, 44 | PASS |
| freeze r2 | FAIL | FAIL | 373, 374: `seg_000003.ts` lines 43, 44 | `seg_000003.ts` lines 43, 44 | PASS |
| freeze r3 | FAIL | FAIL | 373, 374: `seg_000003.ts` lines 43, 44 | `seg_000003.ts` lines 43, 44 | PASS |
| clean4 r1–r3 | PASS | PASS | none | none | PASS |
| clean10 r1–r3 | PASS | PASS | none | none | PASS |
| outage r1–r3 | PASS | PASS | none | none | PASS |

In each freeze run, Sentinel's recording log has, for `seg_000003.ts`:
* warning `pictures_without_reference` (next to `internal_timestamp_gap`);
* `validation_detail.pictures_without_reference = 2` and one range: `why = break`, `positions = [43, 44]`,
  `from_utc` = the assigned time of picture 373 and `to_utc` = the end of picture 374;
* one log entry `pictures_without_reference` (warning) with the same range.

Both concealed pictures' assigned times (the TC-TIME-01 formula of analyze.py) lie inside the range Sentinel
gives, in all three runs. No other file of any run is named, and no `pictures_without_reference` log entry exists in
the clean and outage runs.

The other verdicts are as in 0.3.33: TC-VID-02, TC-VID-05, TC-VID-06 and TC-TIME-01 PASS in all 12 runs; TC-VID-04
fails in the freeze runs only for the wording of its criterion (120 pictures the camera never sent; finding 4 of the
0.3.33 report) and passes in the others.

CPU load before and during the runs: 4–46 %, with other agents working on the PC.

## Files

* `runs/<run>.json`, `pictures/<run>.csv`, `summary.json`: analyze.py's output after the fix.
* `check.json`: check_vid2.py's output after the fix (per run: concealed pictures, what Sentinel names, log entries).
* `before/`: the same for the three freeze runs on the unchanged code.
* `check_vid2.py`: the check (standard library only; reads the recording log read-only).

## Not covered here

The validation's stream is H.264 without B pictures and one key picture a second. H.265, key pictures 4 s apart,
B pictures and open groups were tried with FFmpeg directly, not through the recorder:
`tests/integration/test_pictures_without_reference_media.py` and the table in docs/03 §3.
