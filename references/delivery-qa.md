# Deliverables and pre-delivery QA

Load this for stage 11 (platform adaptations), stage 12 (quality review) and stage 13 (final exports).

## Deliverable formats

Defaults; the project's `editing/export-spec.md` may override any of them.

| Deliverable | Frame | Aspect | Rate | Colour | Typical length |
|---|---|---|---|---|---|
| Landscape (YouTube, Vimeo, TV) | 1920×1080 | 16:9 | 30 fps | Rec.709 SDR, yuv420p | as the story needs |
| Portrait (Instagram Reel, Shorts, TikTok) | 1080×1920 | 9:16 | 30 fps | Rec.709 SDR | 15–90 s |
| Square (feed post) | 1080×1080 | 1:1 | 30 fps | Rec.709 SDR | 15–60 s |

Audio defaults: AAC stereo at 48 kHz; true peak at or below **−2 dBTP**; integrated loudness **−16.5 LUFS for YouTube (accepted −17 to −16)** and **−16 LUFS for Reels (accepted −17 to −15)**. Record the director's approved reference mix (integrated loudness, LRA, true peak) in `~/.splice87/sonic-profile.md` and compare against it. Platforms normalise, so loudness is a comfort and balance check, never a reason to push a limiter. Loudness is the final, gain-only step (`sound-mixing.md` §5). A film is not finished because its loudness passes. The audio gate in `workflow.md` (full table in `audio-aware-editing.md` §8) also needs `audio_qa.py`, a matched-loudness A/B and the director's ears.

Export presets verified on Premiere 26.3 (details and the no-overwrite procedure in `premiere.md` §6): `YouTube 1080p HD` for landscape; `00 - Match Source - High bitrate` for square; the default preset (no `preset` argument) for portrait. Always confirm the result with `verify_export.py`, not the preset name.

Match the sequence frame rate to the deliverable. Footage at 24, 25 or non-standard rates conforms in Premiere: 24 fps in a 30 fps sequence was verified to play correctly. Check motion cadence on non-standard-rate clips by eye.

### Platform notes

- **Instagram Reels and other vertical feeds:** the app's interface covers the frame. Keep titles and key action out of roughly the **top 14%** (≈ 270 px of 1920) and the **bottom 20%** (≈ 380 px: caption, buttons), and inside about **6% side margins** (≈ 65 px). The right edge carries the like/comment buttons, so keep text slightly left of centre. The cover frame is chosen in-app; design a strong frame near the start.
- **YouTube:** 16:9 at 1080p is the default. The first seconds and the thumbnail matter, but the opening should still be authored, not a hook template. Chapters can come from sequence markers.
- **Square:** centre-weighted framing. Reformatted landscape needs the same safe-area thinking as vertical, but milder.
- **Native portrait footage beats reframed landscape** for vertical deliverables wherever the story allows. The crop-band measurement in `footage-analysis.md` says which landscape shots survive a 9:16 crop.

## Pre-delivery checklist

Run it on every candidate final export, and on any review export the director will judge technically. Record results in the QA section of `editing/export-spec.md`; note anything the director must judge in `editing/review-notes.md`.

Who checks what:

- **auto**: `verify_export.py` measures it from the rendered file, independently of Premiere.
- **Premiere**: read back from the project with premiere-connector read tools.
- **human**: needs eyes or ears. That means the director, or any agent session when cloud visual review is allowed for this project and environment.

| # | Check | How | Notes |
|---|---|---|---|
| 1 | Resolution and aspect | auto | FAIL on size mismatch, non-square pixels or leftover rotation metadata |
| 2 | Frame rate and colour space | auto | FAIL if r/avg fps differ from target or tags aren't bt709; WARN if untagged |
| 3 | Black frames and unintended gaps | auto + Premiere | blackdetect ≥ 0.1 s: FAIL inside the programme unless passed as `--black-ok`, WARN at head/tail. In Premiere, scan `get_timeline_clips` for gaps on V1 and on every audio track |
| 4 | Framing and scaling | Premiere + human | `get_clip_transform` per clip: scale gives no letterbox or pillarbox (for example 177.78% for 16:9 → 9:16), position is intentional; check safe zones on title frames |
| 4b | Shot content and framing | auto (from the plan) | `render_match.py PLAN EXPORT`: each shot correlated with its source as planned (crops, keyframed positions). A sideways, wrong, mis-scaled or misplaced shot scores low; the edge scan flags black borders where the shot should fill. Exit 1 on either |
| 4c | Subject relevance | auto + human | `subject_qa.py qa`: per-shot window verdicts; FAIL on a protagonist shot that is sibling-only or adults-only; WARN when more than a quarter is unverified. See `references/subject-and-action.md` |
| 4d | Source ranges | auto | `edit_build.py --validate PLAN.json`: every source out-point inside its media (an out-point past the end renders black) |
| 5 | Missing or offline media | Premiere + local | `get_project_items recursive:true`, then check that every `mediaPath` exists on disk (`get_project_item_info` did not flag a file that went missing mid-session; treat its `offline: true` as a FAIL when present, but never its absence as a PASS). Also confirm no Premiere "Media Offline" frames appear in the QA frames |
| 6 | Audio clipping and true peak | auto | True peak > −2 dBTP is a FAIL (`--tp-limit` overrides); `audio_qa.py` gives the times of clipped and over-limit windows |
| 7 | Abrupt audio cuts, dropouts | auto + human | INFO on ≥ 12 LU jumps within 0.4 s; WARN on silence < −50 dBFS inside the programme. Listen at each flagged time: a hard cut may be intended |
| 7b | Listening comfort | auto + human | `audio_qa.py`: spikes, harsh 2–5 kHz, top-end and low-end build-up, over-compression, abrupt jumps, mono loss. Fix each or mark it designed; the director listens |
| 7c | Audio gate | auto + human | `audio_qa.py`: local loudness rises (notice ≥ 3 LU, investigate ≥ 6 LU against the preceding seconds), transients against their context, noise-floor steps, digital silence, abrupt cut-offs and hard entries, negative phase, and voice-band masking with `--stems`. Each finding has a cause, a correction and a class: technical findings are corrected automatically, judgement findings are fixed or marked designed. Check against `~/.splice87/sonic-profile.md` |
| 8 | Transition durations | Premiere | `get_transitions` on every track; compare actual duration with what was intended (transitions shorten silently when handles are short) |
| 9 | Title legibility | human + Premiere | Size, contrast and duration (reading time about 0.4 s per word, minimum about 2 s), safe zones, spelling. Read text, font, colour and position from `editing/titles.md` and compare. On the **export**, check every title, card and stamp over its whole on-screen time (across cuts) against faces, signs and the vertical platform's caption and button zones; a hit is a framing failure, not a note |
| 10 | Colour consistency | auto + human | INFO where a 2 s sample's luma or R−B balance departs from the programme median; decide whether it is an intended look change or a mismatch |
| 11 | Export integrity | auto | Full decode with zero errors; duration as expected; frozen-picture ranges listed for review |
| 12 | Soundtrack licensing | human | See below; record the decision in `editing/export-spec.md` |

### Running the automatic part

```bash
python3 -I "$SKILL_DIR/scripts/verify_export.py" "<project root>/exports/<file>.mp4" "<project root>/.film-editor/qa" \
  --platform youtube --duration 214.5 --black-ok 0-0.5 --black-ok 213.8-214.5
```

`--platform youtube|reel|square|none` sets the expected size (30 fps, bt709) and the loudness target: YouTube −16.5 (WARN outside −17 to −16), Reel and square −16 (WARN outside −17 to −15). An approved mix just outside the range WARNs, which is a balance note, not a defect. `--lufs-target T` alone still means T±1, and `--lufs-range LO HI` sets the range. Override with `--width/--height/--fps/--color`. Use `--duration` with `--duration-tol` (default 0.1 s), one `--black-ok START-END` per intended fade or dip to black, `--lufs-target` and `--tp-limit` (default −2; pass −1 to reproduce reports made with the earlier −1 dBTP default).

Exit 1 means at least one FAIL. Output goes to `qa/<stem>.qa.md` and `.qa.json`, plus six local QA JPEGs. Those JPEGs follow the same viewing rule as all personal frames: the director looks, or an agent session looks only with cloud visual review permission for this environment.

For an export with audio, a failed analyzer or the absence of a single whole-stream loudness and true-peak summary is an **audio measurement FAIL**. Resolve it and remeasure the export before delivery. The report measures one primary mix, preferring the default audio stream. A complete measurement of digital silence and an export with no audio stream each raise a warning so you can confirm intent. Missing momentary samples also raise a warning because abrupt changes cannot be assessed. `native_finish.py` requires a usable measurement before applying gain and stops on digital silence. These checks are technical evidence. Record human listening approval separately using the passages that need a decision.

Tested on the sandbox exports (landscape 15.5 s, portrait 9 s: PASS) and on a synthetic file with planted defects. That file was correctly failed on resolution, fps, duration, a 1 s black gap and +5.5 dBTP clipping, and warned on untagged colour, 44.1 kHz mono audio and a 1 s dropout. Limits: blackdetect needs at least 0.1 s of near-black, so a one-frame dip midpoint is not reported. Colour sampling is a mean every 2 s, so it catches drift and mismatched shots, not local problems.

### Shot-level QA from the plan

When the cut was built from a plan (`scripts/edit_build.py`), check the export shot by shot as well as as a file:

```bash
python3 -I "$SKILL_DIR/scripts/edit_build.py" --validate "<project root>/.film-editor/build/<name>.plan.json"
python3 -I "$SKILL_DIR/scripts/render_match.py" "<project root>/.film-editor/build/<name>.plan.json" \
  "<project root>/exports/<file>.mp4" --samples 3 --track "<project root>/.film-editor/build/<name>.track.json" \
  --json "<project root>/.film-editor/qa/<file>.render-match.json"
```

`render_match.py` builds the expected picture of each shot locally from the source (rotation applied, scaled, cropped, positioned, keyframes interpolated) and correlates it with the export at the same time (grayscale, 1/8 size). In production a well-placed shot scored 0.96–0.99 and a clip that had imported sideways scored −0.09, which `verify_export.py` could not see. The default threshold is 0.6; investigate anything below it, and also the lowest few above it. Shots over a busy paper background or under a graphic score lower for honest reasons: look before changing anything. The edge scan compares a strip on each side of the export with the expected picture and reports black there only when the shot should cover it (a missing fill, a crop that left a band, a rotated source). `verify_export.py`'s blackdetect still covers whole black frames, and its silence check covers dropouts; pass `--black-ok` once per intended range (repeat the flag; comma lists are not accepted).

**Is a low shot a timing or a framing problem?** Add `--offset-scan 3`: each LOW shot's midpoint is re-correlated with the source shifted by −3…+3 frames. `offset` (the curve peaks above the threshold at a non-zero shift) means the geometry is right and the shot is a few frames early or late (variable frame rate, an in-point slip); `motion` (a clear peak that stays low) means fast motion or blur, geometry right; `framing` (flat and low) means position, scale, crop, rotation or the clip itself is wrong. Fix framing; look before changing a motion shot. Check against the as-applied plan (`premiere.md`, "QA against what was applied"). HDR sources need their own check: compare each HDR shot's luma and saturation with its neighbours (washed-out HLG means SDR Conform is missing).

### Audio QA: `scripts/audio_qa.py`

After a picture-only repair, compare the affected edition with the approved mix export. Save the JSON in the production's private QA folder.

```sh
python3 scripts/audio_qa.py continuity BEFORE.mp4 AFTER.mp4 > picture-repair-audio.json
```

Exit 0 means every audio stream matched on decoded samples, frame boundaries, timestamps, audio format and its playback default. Exit 1 reports a difference. Exit 2 means the check could not complete. The report binds the comparison to both full-file SHA-256 values. A new encode or different audio frame boundaries can change the report, so investigate differences before inheriting an audio approval. Verify picture-relative sync and any new sound contacts in the rendered edition. Keep the comparison with the rendered cut-edge checks and the fresh delivery QA for the repaired export.

```bash
python3 -I "$SKILL_DIR/scripts/audio_qa.py" FILE [--compare B] [--out DIR] [--platform youtube|reel] \
  [--target LUFS] [--tp-limit -2] [--window 1.0] [--sections FILE.json] [--section-len 15] [--b-offset S] [--strict]
python3 -I "$SKILL_DIR/scripts/audio_qa.py" FILE --start A --end B [--context 8] [--stems DIR]   # a passage in context
python3 -I "$SKILL_DIR/scripts/audio_qa.py" feedback FILE --start A --end B --note "the director's words"  # listening feedback
python3 -I "$SKILL_DIR/scripts/audio_qa.py" --self-test       # synthetic signals, about 3 s
```

One audio or video file in; `DIR/<stem>.audio-qa.md` (a short timestamped problem table) and `.json` (summary, problems, 1 s series of short-term and momentary-max loudness, crest, oversampled peak and band shares; about 20–40 KB for five minutes) out. One ffmpeg decode, about 4 s for a five-minute film.

- **Whole file:** integrated loudness, LRA, true peak, peak-to-loudness ratio, distance from target.
- **Per window (default 1 s):** crest factor (peak minus RMS), clipping (sample peak ≥ −0.1 dBFS with repeated or flat-topped peaks), near full scale (≥ −0.5), true peak over the limit (4× oversampled), loudness spikes (momentary ≥ 9 LU above integrated), dense or over-compressed (crest ≤ 8 dB within 2 LU of the integrated level), band build-up (band RMS relative to the full band, against fixed thresholds and the file's own median: low < 150 Hz, low-mid 150–500 Hz, presence 2–5 kHz, air > 8 kHz), mono fold-down loss (≥ 6 dB).
- **From the 0.1 s EBU series:** abrupt rises (short-term ≥ 6 LU in 1 s, momentary ≥ 10 LU in 0.4 s), abrupt drops (≥ 9 LU in 1 s), near-digital silence (momentary below −60 LUFS for ≥ 0.5 s inside the programme).
- **Local context and gate:** local loudness rises, digital silence, abrupt cut-offs and hard entries (20 ms frames), transients against their context, noise-floor steps, negative phase correlation, and `--stems` voice-band masking. Thresholds and meanings are in `audio-aware-editing.md` §7–8. Every problem in the JSON has `cause`, `fix` and `class` (technical or judgement). `--start/--end` measures the passage plus `--context` seconds and reports only the passage, on the file's timeline, with a before / passage / after table. Five minutes takes about 5 s.
- **`--compare B`:** both files are gain-matched to the target arithmetically (each level shifts by the file's gain; crest and band shares do not depend on gain), then compared per section (fixed 15 s, or `--sections` as `[[start, end, label], …]`). Differences above thresholds (2 LU loudness, 2 dB crest or presence, 3 dB other bands) are listed as "B brighter 2–5 kHz (+2.4)" and so on. Sections are clock time: a retimed edit needs its own sections.

Limits: thresholds are heuristics tuned on synthetic signals and real production exports, not standards; times are ±0.5 s; band shares describe energy, not perceived harshness; mono files are measured as dual-mono. It cannot tell a designed hit or silence from a fault, and it does not listen. Exit 0, or 1 with `--strict` when a high-severity problem remains. Tests: `tests/test_audio.py` (self-test, `verify_export.py` defaults and ranges, passage mode, the feedback log and `audio_profile.py` caching).

Use the FFmpeg verification **in addition to** Premiere's report: `export_sequence` returning success with `exists: true` is not proof of a correct file.

### Post-export housekeeping

After QA passes, follow `references/storage.md`:
- Run `storage.py plan --project <root>`. It verifies that each pre-normalisation master's export decodes and has an identical video stream, plus audio of matching duration.
- Apply the plan with `storage.py apply --plan <file> --yes` once the director has approved the routine.
- Normalise loudness with a gain-only remux into the final file (`sound-mixing.md` §5), so only one full-resolution copy of each version remains.
- Move a defective export to `.film-editor/qa/full-films/superseded/` and never leave it in `exports/`.

### Soundtrack licensing

Before any public upload, record for each music track: title, artist, source, licence type and its terms (personal use, social platforms, monetisation, attribution text), and proof (receipt, licence PDF or link) in `editing/export-spec.md`.

- **Personal or private viewing:** commercial recordings are fine for a private file; say so in the handover.
- **Public YouTube or Instagram:** commercial recordings usually trigger Content ID or Instagram's rights matching. Results range from muted audio and blocked regions to revenue claims. Instagram's in-app music library covers music added in-app, not music baked into an uploaded file.
- **Library or licensed music** (for example Artlist, Musicbed, Epidemic): check that the licence covers the platform and channel; keep the licence ID; expect a claim that needs clearing with the licence.
- **Ambience and effects recorded on the trip:** no licence needed.

An agent session cannot verify licences; it can only make sure the question is asked and the answer is recorded before delivery.

### Publication package (stage 13)

Before handover of any finished film (unless the director has explicitly disabled cover assets), check against `references/publication.md`:
- one YouTube thumbnail (1280×720) and one Instagram cover (1080×1920) exist, each on a real frame of the finished film, with source frame and timecode recorded;
- the Instagram cover keeps text and faces inside both centre crops (3:4 y 240 to 1680, 1:1 y 420 to 1500);
- measured: text clearance from the face box, text contrast (WCAG/APCA) on the real background, and Vision OCR (`scripts/ocr_frames.swift`) at phone full-screen and about 390 px wide grid-tile size; where family frames cannot be viewed, these measurements are the verification and the director looks at the image;
- for a public upload, three concept thumbnails are 1280×720 JPG files under 2 MB, made from real footage or photographs only, with no altered identities;
- each one is readable at about 360×202 and 168×94;
- the spec JSON and the render script are in `exports/thumbnails/source/`;
- the contact sheet exists;
- an independent reviewer has picked `Recommended Thumbnail.jpg`;
- `YouTube Metadata.md` has three titles and a recommendation, and the description has verified places and accurate credits;
- the separate rights note states the licence status of every track.

A creatively approved film with an uncleared track is ready for review, not for publication.

## Final export naming

`<project root>/exports/{PROJ}_{DELIV}_{stage}_v{NN}_{YYYYMMDD}.mp4`, for example `LIS_YT_final_v03_20250612.mp4`; a variant goes after the version: `LIS_YT_rough_v01-openingC_20250528.mp4`. Never overwrite an existing file; bump `vNN`. Approved finals are never re-exported under the same name.

## Review gate (before the director sees anything)

`scripts/review_gate.py` runs before the director sees an export. It re-implements nothing: it runs
`verify_export.py`, `audio_qa.py` and `picture_qa.py` and adds what they cannot enforce on their own. It does not replace the director's
hard requirements (`intent.py check`), the independent review record (`story_review.py review-init`), exact artifact
approvals (`story_review.py approve-artifact`) or definitive delivery; run those as before.

1. **Proof before production.** `check --kind cut|final` refuses until approved proofs cover `hook`, `story` (one human
   scene and the last image, so the premise is judged before a full cut exists), `music` and `identity`, and the scope (title, editions, target lengths) is written down. A proof is short (≤ 90 s by default)
   and passes its own gate (`--kind proof`) before `approve-proof` records the director's words. `waive-proof` is the
   director's call and still names a short proof; every later report shows the waiver.
2. **Measured is not heard.** Each high-severity `audio_qa.py` flag needs `attest --flag SECONDS --evidence "what you
   heard"`, and each hard lesson needs `attest --lesson ID` with evidence that cites times. Attestations bind to the
   export's SHA-256: a new export starts with none. Each high-severity `picture_qa.py` finding needs `attest --look SECONDS`:
   having listened there does not answer it. A film that is not 30 fps, or has intended blacks, says so with `--fps 25`
   and `--black-ok START-END` (repeatable). Both are recorded; every black inside a declared range needs its own
   `attest --look`, and a range that matches no black is refused.
3. **Lessons compound.** The register (`FILM_EDITOR_HOME/lessons.json`, seeded by `lessons init` from
   `assets/templates/lessons.example.json`) holds studio quality floors, not techniques. A director correction is
   `lessons recur ID` when a lesson covers it (a recurrence after a lesson was written is the clearest sign a rule is
   not working), or `lessons add`, scoped to that production. `lessons promote` refuses until a second production shows
   the same need, so one film's taste never becomes a template. `exempt` lets the director lift one lesson for one
   production, with the reason recorded.

`native_finish.py` runs this gate on the file it delivers (`--gate cut` by default), and a delivery package written from
the current template (`"review_gate": true`) is incomplete until each export passed it.

**What the picture check sees** (`scripts/picture_qa.py`, an 8-minute film took 35 s, more on a busy Mac; nothing leaves it): panels missing
beside a picture, text over a detected face, text held for less than its reading time, small text, faces cut by the frame,
pictures that return. They are candidates from two frames a second, and signs in the scene are sometimes read as titles.
Its report ends with what it did **not** judge; carry that list into the review instead of calling the picture clean.
Run it on a `plan_preview.py` render to find the same faults before Premiere opens, and with `--against REVIEWED_EXPORT`
after a correction to see which seconds changed and look only at those.

`review_gate.py status --project ROOT` shows proof coverage and gate history; `lessons stats` shows, per lesson, how
often it recurred after being written down and how often the gate caught it before the director did, and per production
the full exports and minutes spent on them.

