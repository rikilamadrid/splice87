# Adobe delivery journal

`scripts/adobe_delivery.py` records and verifies externally queued Adobe Media Encoder deliveries. It is an **offline journal and technical QA tool**, not an AME controller. It never submits, starts, pauses, cancels or retries a host job. The current Premiere 26 / AME 27 installation also fails the matching-major-version policy. `compatible_versions()` is a read-only prerequisite for a future adapter, not proof of Dynamic Link.

## Why this scope

The existing hardened Premiere Connector exposes queue submission, but returns only a job ID and output path. Reliable asynchronous automation also needs an application lease retained for the whole host job, host status readback and reconciliation after lost responses. A short-lived submission lock is insufficient. Until that is independently implemented and reviewed, queue through the coordinated Premiere/AME workflow manually, retain the production/application lease, and record the actual observed ID. Existing direct Premiere exports, delivery QA and FFmpeg fallbacks remain available.

AME 27's officially documented UXP queue/event API is public beta. No plugin is installed or developer setting changed by this tool. See [discovery and sources](../docs/adobe-capabilities.md).

## Commands

Run from the skill checkout. Use a new versioned output and journal ID for each attempt; never recycle an interrupted job ID.

```sh
python3 scripts/adobe_delivery.py --project "$PROJECT" prepare youtube-v01 \
  --output exports/youtube_v01.mp4 --preset "$PRESET" \
  --sequence 'Film YouTube v01' --platform youtube --duration 120 --fps 30
python3 scripts/adobe_delivery.py --project "$PROJECT" record-submission youtube-v01 \
  --adobe-job-id 'ACTUAL-OBSERVED-ID' --evidence 'Operator read this ID in the AME queue'
python3 scripts/adobe_delivery.py --project "$PROJECT" inspect youtube-v01
python3 scripts/adobe_delivery.py --project "$PROJECT" verify youtube-v01
python3 scripts/adobe_delivery.py --project "$PROJECT" reconcile youtube-v01
```

`prepare` writes only `<project>/.film-editor/adobe-delivery/<id>.json`. It requires an existing `.epr`, records its checksum and the exact sequence, expected duration/frame rate and platform dimensions. `youtube` expects 1920×1080; `reel` expects 1080×1920. The `.epr` must already be configured for the selected platform; the journal does not synthesize or modify presets. Paths to exports stay inside the project, including resolved symlink targets. Existing journals/outputs and duplicate output reservations are refused. One advisory project queue lock serializes journal writes.

`record-submission` records an **operator observation**, with evidence text and the real host job ID. It does not claim that SPLICE87 submitted the job. Preset changes since preparation are refused. The command accepts only `prepared`, preventing accidental duplicate submission records.

`inspect` reports journal state and file existence. Progress is always `null` because the tool cannot observe host progress; neither a growing file nor an ID implies completion.

`verify` requires an externally recorded submission and a completed output. It runs ffprobe, a full video decode with FFmpeg errors fatal, and the existing `verify_export.py` with the recorded platform, width, height, duration and frame rate. SHA-256, byte count and modification time must remain unchanged across measurement. A changed, missing, undecodable or failing output cannot become verified. The QA report, probe, output hash and logs remain under a distinct QA directory. Warnings remain visible in the report; technical success is not editorial approval, listening judgement or proof that the AME host itself reported success.

`reconcile` converts a submitted or interrupted-verification record to `uncertain`. Inspect the application and existing result before any new action. There is deliberately no auto retry, auto cancel, reclaim-by-age, delete or output replacement. An existing complete file may be independently verified from uncertain state. Failed QA may be rerun after manual investigation; unchanged records do not trigger another export.

The 60 GiB free-storage floor is enforced before journal preparation and QA. Planning/QA estimates do not reserve disk space for an externally driven render; the operator must enforce storage preflight for that application job too. Keep private machine paths and operational journals out of public contributions.

## Evidence

`python3 tests/test_adobe_delivery.py` uses temporary synthetic fixtures and no Adobe connection. It verifies offline/no-process planning, output version protection, path containment, duplicate reservations, preset drift, interruption without resubmission, preserved failure evidence, the version gate, and an actual small synthetic MP4 through existing technical QA when FFmpeg is installed. It does not demonstrate queue control, Dynamic Link or a host preset's behavior.
