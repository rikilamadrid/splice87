# Wave 04 - sequential measurement of Benchmark 001 (FableCut vs Kdenlive/MLT)
Measured 2026-12-05, one job at a time, nothing else of mine running. Machine Mac17,3 (Apple M5, 24 GB), macOS 26.6.2, free memory 64-66 % before every job.
Helper: `tools/independence/measure_job.py` (gate, `/usr/bin/time -l`, 0.5 s `ps` sampling of the process tree). Files: `.../benchmark-001/w04-measure/` (renders, `qa/`, logs). w03 untouched.
Legend: M = measured, E = estimated/derived. Renders are from the committed w03 projects (`w03-fablecut/project/*.generated.json`, `w03-kdenlive/*.kdenlive`), same melt/export settings as w03.
FableCut: own fresh data dir (media copy), project imported through the REST API, ONE headless export job, server started and stopped inside the timed job. Kdenlive: same melt command as `render.sh`, output redirected.
Gate per job: free >= 50 % and no melt/ffmpeg/node-server running (M). Swap used 4743 MB before and after every job (delta 0.0 MB, M, so the machine was already swapping before; unchanged by the jobs). Free disk 3.56 TB.

## Jobs (run 1 of each; run 2 only for 16:9)
| job | wall (M) | tree peak RSS (M) | procs at peak | swap delta | output size | observed export jobs or invocations |
|---|---|---|---|---|---|---|
| FableCut 16:9 | 17.9 s (export job 14.1 s) | 2885 MB | 17 | 0 MB | 25.77 MB | 1 export job |
| Kdenlive 16:9 | 36.3 s | 2707 MB (`time -l` max RSS 2835 MB) | 3 | 0 MB | 12.58 MB | 1 `melt` invocation |
| FableCut 9:16 | 20.0 s (export job 16.1 s) | 2935 MB | 17 | 0 MB | 25.83 MB | 1 export job |
| Kdenlive 9:16 | 41.8 s | 2717 MB (`time -l` max RSS 2846 MB) | 3 | 0 MB | 13.47 MB | 1 `melt` invocation |
Free memory at start: 65, 66, 66, 65 % (in the order above). Run 2 (16:9): FableCut 22.1 s wall (export job 18.1 s), peak 2936 MB; Kdenlive 40.3 s, peak 2730 MB (M).
Notes. (1) FableCut peak is the SUM of RSS over server + headless Chrome tree; it double counts shared pages, so it overstates real memory (E). w03 reported 597 MB for the server alone; here the whole tree is about 2.9 GB, close to melt's 2.7-2.8 GB.
(2) `time -l` around the FableCut job script only sees the script's own children (max RSS 33 MB, useless); the server's own `time -l` file stayed empty because the server was stopped with a signal. So no per-process FableCut `time -l` figure exists (M, gap).
(3) The last column counts outer jobs or invocations. Internal render passes were unmeasured because neither engine exposed a pass counter in these runs.
(4) Wall includes server start (3 s sleep) and project import for FableCut. FableCut wall varies 17.9 to 22.1 s across runs (M).

## Determinism (16:9, run 1 vs run 2)
| | FableCut | Kdenlive/MLT |
|---|---|---|
| file sha256 equal | no (`44df22477103` vs `0bbc18b2a78c`) | yes (`6e3e2b920604`, also equals the w03 hash) |
| video framemd5, differing frames | 56 of 1350 | 0 of 1350 |
| audio framemd5, differing frames | 0 of 2110 | 0 of 2110 |
| PSNR (avg / min) | 74.42 dB / 55.28 dB | inf |
| SSIM (All) | 0.999991 | 1.000000 |
All M. FableCut is not bit-reproducible in video (a browser compositor), but the differences are visually negligible (PSNR above 55 dB on every frame, SSIM 0.99999); its audio is identical. Kdenlive is fully bit-reproducible. Stats files: `qa/determinism/`.

## QA (run 1 of each output; all tools exit 0; `qa/exitcodes.txt`)
| check | FC 16:9 | KD 16:9 | FC 9:16 | KD 9:16 |
|---|---|---|---|---|
| verify_export.py (`--platform youtube`/`reel`, `--duration 45`) | PASS 0 warn | PASS, 1 warn | PASS 0 warn | PASS, 1 warn |
| ... warn | none | colour tags: transfer and primaries untagged (range tv, space bt709 only) | none | same |
| ffprobe | h264 1920x1080 30 fps yuv420p bt709 tv, 45.000 s, aac 48k stereo, video 4.27 Mb/s | same, container 45.013 s (audio 45.013 s, video 45.000 s), video 1.92 Mb/s | 1080x1920, video 4.28 Mb/s | 1080x1920, 2.08 Mb/s, 45.013 s |
| blackdetect (d 0.1 s) | 0 | 0 | 0 | 0 |
| freezedetect (n -60 dB, d 1 s) | 0 | 0 | 0 | 0 |
| ebur128 integrated / LRA / TP | -16.5 LUFS / 4.6 / -2.8 dBTP | -16.4 / 4.6 / -2.6 | -16.5 / 4.6 / -2.8 | -16.4 / 4.6 / -2.6 |
| audio_qa.py (measurement, `--platform youtube`/`reel`) | 8 ranges, 1 high | 8 ranges, 1 high | 8 ranges, 1 high | 8 ranges, 1 high |
| 1 fps contact sheet | `qa/<backend>_<aspect>/contact_1fps.png` (10x5 tiles, 45 frames) in each of the four folders |
Measured, M. The one "high" audio_qa flag is identical in all four: 37-39 s, top-end build-up above 8 kHz (judgement class, from the shared music, not a technical fault). No FAIL anywhere.
Not applicable: none of the scripts needed a project structure here; `av_timeline.py`, `story_review.py` and the marker/cut checks need edit-list inputs and were not part of this wave. QA ran with HOME and FILM_EDITOR_HOME set to throwaway temp dirs.

## Comparison in one line
FableCut renders about 2x faster (18-20 s vs 36-42 s) at about the same tree memory (about 2.9 vs 2.7 GB); its files are 2x larger (higher video bitrate, same CRF 18) and not bit-reproducible; Kdenlive is bit-reproducible but leaves colour transfer/primaries untagged.

## Cleanup
FableCut server stopped after every job; at the end nothing listens on 7788 (server) or 9333 (CDP, never used here). Other node listeners on 5173/5175/5180 are the user's own and were not touched. No GUI, no leases, no sub-agents.
