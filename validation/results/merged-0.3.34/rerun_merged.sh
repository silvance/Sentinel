#!/bin/bash
# Re-run the four 0.3.34 fix proofs on the merged release code, one after another (timing-sensitive).
set -u
REPO="<repository>"
PY="<repository>/.venv/Scripts/python.exe"
SP="<scratch folder>"
OUT="$REPO/validation/results/merged-0.3.34"
export SENTINEL_TEST_TOOLS_DIR="<program folder>/ffmpeg"   # the bundled FFmpeg n9.0.2
cd "$REPO"
rm -rf "$SP"; mkdir -p "$SP/video" "$SP/log" "$SP/audio" "$OUT/video" "$OUT/integrity" "$OUT/audio"
echo "== $(date -u +%FT%TZ) start, HEAD $(git rev-parse --short HEAD)"
export PYTHONPATH="src;tests;tests/unit;tests/integration"
echo "== video: reference stream"; "$PY" validation/tests/video/refstream.py "$SP/video/ref" --seconds 100 2>&1 | tail -3
echo "== video: record"; "$PY" validation/tests/video/record_cases.py "$SP/video" --cases stall_defaults,stall,outage,freeze --reps 1,2,3 2>&1 | tail -5
"$PY" validation/tests/video/record_cases.py "$SP/video" --cases clean4,clean10 --reps 1 2>&1 | tail -3
echo "== video: analyze"; "$PY" validation/tests/video/analyze.py "$SP/video" "$OUT/video" 2>&1 | tail -40
echo "== video: F-VID-2 check"; "$PY" validation/results/video-0.3.34-vid2/check_vid2.py "$SP/video" "$OUT/video" "$OUT/video/check_vid2.json" 2>&1 | tail -20
echo "== integrity: TC-LOG"; "$PY" validation/tests/integrity/make_site.py "$SP/log" 2>&1 | tail -2
"$PY" validation/tests/integrity/tc_log.py "$SP/log" 2>&1 | tail -40 | tee "$OUT/integrity/tc_log_console.txt"
cp validation/results/integrity/tc_log_results.json "$OUT/integrity/" 2>/dev/null; git checkout -- validation/results/integrity 2>/dev/null
echo "== audio: L16 x1, mu-law x1"
PYTHONPATH="src;tests;tests/unit;tests/integration;validation/tests/audio" "$PY" validation/tests/audio/run_tc_aud.py --work "$SP/audio" --out "$OUT/audio/raw" --recorder-ffmpeg-dir "$SENTINEL_TEST_TOOLS_DIR" --only l16 --runs 1 2>&1 | tail -15
PYTHONPATH="src;tests;tests/unit;tests/integration;validation/tests/audio" "$PY" validation/tests/audio/run_tc_aud.py --work "$SP/audio" --out "$OUT/audio/raw" --recorder-ffmpeg-dir "$SENTINEL_TEST_TOOLS_DIR" --only mulaw --runs 1 2>&1 | tail -15
(cd validation/tests/audio && PYTHONPATH="../../../src" "$PY" summarize.py ../../results/merged-0.3.34/audio 2>&1 | tail -30)
echo "== native L16 ground truth (integration)"
"$PY" -m pytest -q -p no:cacheprovider tests/integration/test_native_audio_l16.py tests/integration/test_native_audio_recording.py tests/integration/test_connect_during_freeze.py 2>&1 | tail -3
echo "== $(date -u +%FT%TZ) done"
