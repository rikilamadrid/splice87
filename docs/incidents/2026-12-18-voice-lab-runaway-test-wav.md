# Incident 2026-12-18: a Voice Lab test filled the internal disk

## What happened

During development of PR #146, a new unit test in `tests/test_voice_lab.py` built a fixture with ffmpeg: four
seconds of generated silence followed by six seconds of test tone. The duration option was placed after the
silence input, so it applied to the next input instead. The `anullsrc` source never ended.

The test run hung, and the development harness moved it to the background, where it kept running for about ten
minutes. ffmpeg wrote a single WAV of 147,778,363,494 bytes (138 GiB) of digital silence into the system
temporary folder on the internal disk. Free space fell by about 100 GiB, from well above the studio's 100 GiB
permanent minimum to about 14 GiB. The studio's storage monitor detected the growth, and its session traced the
file. The test process was stopped, the file was confirmed to hold only zeros, and it was deleted with the
owner's approval. No recordings, voice profiles or productions were affected.

## Root cause

| Layer | Cause |
|---|---|
| Trigger | `ffmpeg -f lavfi -i anullsrc ... -t 4 -i speech.wav`: `-t` before an input limits that input, not the one before it. |
| No per-process bound | Test fixtures and Voice Lab subprocesses had no output-size limit, and test fixtures had no time limit. |
| No aggregate bound | Nothing measured how much a job, or a test run, had written in total. |
| Wrong place | Tests and several Voice Lab steps (transcription, assembly, mic checks, parameter files) wrote to the system temporary folder on the internal disk. Only libraries, sessions and models were on the production drive. |
| No floor watch | No running job checked the internal disk's free space, so nothing stopped as it fell below the minimum. |
| Process | A long foreground test run was moved to the background instead of failing, and the hang was not noticed until the storage monitor raised it. |

## Fix (PR #146)

- **One storage guard per command** (`scripts/voice_lab.py`, section "storage guard"):
  - **Scratch on the production drive.** Every temporary file goes to Voice Lab's own scratch folder
    (`init --scratch`, by default `Scratch` next to the sessions folder). The scratch folder is refused on the
    internal disk.
  - **Missing drive.** A missing volume is refused and never created, and Voice Lab never falls back to an
    internal path.
  - **Time limit and watchdog.** Every subprocess runs through `guarded_run`. It has a time limit (1,800 s per
    ffmpeg/ffprobe/whisper call; engine jobs are sized by item count). A watchdog measures every 0.25 s:
    - the job's total growth in its scratch and output folders against a budget (`job_budget_gib`, 20 GiB);
    - internal free space against the permanent minimum (`internal_min_free_gib`, 100 GiB).
    Either breach kills the child, removes the job's scratch and exits with "refused".
  - **Refusal at start.** Heavy commands refuse to start while the internal disk is below the minimum.
  - **Cleanup.** Scratch folders are marked with their owner process. They are removed when the job ends, fails
    or receives SIGTERM/SIGHUP. Folders left by a killed process are swept by the next command; unmarked folders
    and those of live processes are never touched.
  - **Runaway speech.** Speech engines get a per-chunk audio ceiling from the text length, and a model that never
    stops is cut off and the take discarded.
  - **exFAT sidecars.** Media is copied without extended attributes, and '._' sidecars that macOS leaves next to
    Voice Lab's outputs on exFAT are removed.
- **Tests:**
  - **Location.** Test artifacts go to `SPLICE87_TEST_SCRATCH`, else the configured Voice Lab scratch (read-only
    lookup), else the system temp folder. On a studio machine the suite stops before writing to an internal disk
    below its minimum.
  - **Limits.** Every fixture ffmpeg call is capped at 50 MB and 120 s, every CLI call at 300 s, and each test
    class at 300 MB in total. Abandoned test folders are swept at the start of the next run.
- **Regression tests** (`StorageGuard` and `VoiceLab` in `tests/test_voice_lab.py`):
  - budget kill and cleanup;
  - time limit;
  - internal minimum during a job and at start;
  - scratch refused on the internal disk;
  - missing production drive, with no fallback (library helper and CLI);
  - cleanup after success, failure, SIGTERM and SIGKILL followed by a sweep;
  - runaway generation;
  - no files in the system temp folder after a narration;
  - no '._' sidecars.

## Verified

- `tests/test_voice_lab.py`: 40 tests, three consecutive passing runs, with the test root on the production
  drive. After the runs the scratch folder held only its empty `tests` folder.
- The internal disk's free space was unchanged by the test runs.

## Unrelated findings (not fixed here; for future engineering)

- `scripts/splice_home.py` `data_home()` creates a `splice87-test-home-*` folder in the system temp folder for
  every test process and never removes it. 1,104 such folders had accumulated (12 KB in total, 1,101 empty).
  Suggested fix: register removal at exit, plus a sweep of old empty test homes. This affects the whole SPLICE87
  suite, so it was left out of this PR.
- Other SPLICE87 tests and scripts that generate media with ffmpeg `lavfi` sources should get the same bounds
  (output-size cap, time limit, temp root on the production drive). This PR covers Voice Lab only.
