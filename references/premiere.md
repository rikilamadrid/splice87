# Premiere operating manual (premiere-connector)

Read before any Premiere edit. Everything marked **verified** was exercised live on Premiere Pro 26.3.0
(in a disposable sandbox project, through prmcp's MCP server `premiere-connector`,
[github.com/zahediamrei/prmcp](https://github.com/zahediamrei/prmcp)).
Anything else is **available, unverified**: dry-run it or try it on a sandbox clone before relying on it.
Discover tools with ToolSearch (`+premiere-connector <keyword>`); never assume a capability that is not listed.

## 1. Before touching a timeline

0. **Production startup, mandatory for the operator:** `python3 scripts/session.py startup --project <root>
   --expect-project "<Film>.prproj"` runs the three startup checks in order and exits 0 (`startup: READY`) only
   when all hold: (1) the connector answers live, `get_status` reports the panel connected **and names the active
   project** (the expected one); (2) every denied tool is refused before it reaches the server; (3) this session
   takes the exclusive Premiere lease (`claim --premiere`) and is verified to hold it alone, for this project, with
   no other session on the connector port or in the project. Exit codes as for preflight below; 2 also for no or
   the wrong active project, or a lease this session does not hold alone. It mutates nothing in Premiere. The
   preflight it starts with can also be run on its own:
   **Connector preflight, every production start and after any connector restart:**
   `python3 scripts/session.py preflight --project <root>` (exit 0, `result: ready`). It refuses when another
   session owns port 8095 (when listeners cannot be inspected, it says so in a NOTE: confirm no other session
   operates Premiere); otherwise it checks that the harness deny rules are configured, then starts the connector through
   `scripts/premiere_client.py`, waits for the panel, proves `get_status` reports `connected: true`, and proves
   each denied tool is refused by the client without reaching the server. Results: 2 blocked (another session
   operates Premiere, or deny rules missing), 3 connector not configured, 4 timeout (usually a modal dialog in
   Premiere: ask the director to dismiss it; never retry a mutation blindly), 5 server failed or panel not
   connected. Not ready means no Premiere work this session.
1. `get_status` → `connected: true`. If false: Premiere must be running with Window → Extensions → Premiere
   Connector open. Never enable CEP debug mode or work around the connector.
2. `get_project_info`: the active project **and every open project** must be the intended one (path, not name).
   Re-check after any pause, after the director says they worked in Premiere, and before saving or exporting.
3. Session safety: project `.prproj` backed up to a dated copy, and the sequence to be edited duplicated
   (`clone_sequence`), per the project's CLAUDE.md. Work on the duplicate. Ask before `save_project` on the
   main project file.
4. If any result contains `changedOutsidePrmcp`, the director edited by hand: re-read `get_timeline_clips`, adapt,
   never "restore" their changes.

### The single operator and the stdio client

Exactly one session operates Premiere: the one holding the Premiere lease. Sub-agents never call connector
tools and never run the client. When the operating session's harness does not expose the connector tools (for
example, an orchestrator whose sub-agents were started without the connector), the orchestrator is the operator and
uses the stdio client:

```sh
python3 scripts/premiere_client.py list  --project <root>                        # denied tools marked [DENIED]
python3 scripts/premiere_client.py call  get_project_info --project <root>
python3 scripts/premiere_client.py call  get_status get_active_sequence --project <root>   # several calls, one session
python3 scripts/premiere_client.py probe --project <root>                        # what preflight runs
```

It reads the server from `FILM_EDITOR_HOME/connector.json` (or `FILM_EDITOR_CONNECTOR_NODE/_SERVER`). Its deny list
is the skill's canonical list (`assets/harness/claude-settings.json`) plus any premiere-connector deny rule in the
project's `.claude/settings.json` and `.claude/settings.local.json` (tool names, globs such as
`mcp__premiere-connector__save_*`, `mcp__premiere-connector__*` or the bare server name): a project can add tools,
never remove one. A denied tool is refused and never sent; a `call` sequence that contains one is refused whole,
before anything is sent. Each call has a timeout (`--timeout`, default 90 s); a timeout is reported with the
modal-dialog diagnosis and exit 4 (after one, nothing is retried: re-read the real state, see §6b *Resume by reconcile*). A sequence of calls stops at the first tool error. If a harness connector is already running,
prmcp relays the client through it, so there is still one link to the panel. Every rule in this manual applies to
calls made through the client exactly as to harness tool calls.

## 2. Hard rules (each backed by an observed failure or a standing instruction)

- **Checkpoints, not undo.** `undo` reported `undone: 1` while the edit stayed (one scripted edit = several
  Premiere undo steps). Use `create_checkpoint` before structural edits; `restore_checkpoint` to revert.
  Auto-checkpointed (per `src/safety.ts`): `ripple_delete_range`, `close_gaps`, `razor_all_tracks`,
  `remove_track`, `remove_empty_tracks`, `slide_clip`; `remove_clip` and `set_clip_speed` **only with
  `ripple:true`**; `scene_edit_detection` only with `action:"ApplyCuts"`. Everything else: checkpoint yourself.
  After a restore **every clip ID changes**: re-read the timeline.
- **Verify after every mutation.** Re-read `get_timeline_clips` (or `get_clips_at_time`) and compare with intent.
  Tool "success" is not evidence. Read the `changes` list: it is how the A2 overwrite below was caught.
- **Protect audio beds.** Placing or duplicating a video clip also places its linked audio on the matching
  audio track and overwrites what is there (verified: duplicate to V2 cut 4 s out of music on A2). With the
  music track **locked**, the linked audio was redirected to the next unlocked track (verified: A2 locked →
  went to A3). So: keep music/ambience on their own tracks, **lock them** (`set_track_locked`) whenever you
  are not editing them, `dry_run` placements, and read where the audio landed.
- **Ripple edits move unlocked music too.** `ripple_delete_range` cut the first 2 s of the music on unlocked A2
  (verified). Lock the music to keep it continuous, then check picture/music end alignment (an insert at the
  head with music locked made picture run 2 s past the music).
- **Transitions vs handles.** A 1 s centred dissolve became 0.5 s silently where the incoming clip had no head
  handle; the top-level `duration` still said 1. Check handles first (§4) and read `transitions[]` /
  `get_transitions` for the real length.
- **One-frame audio shortfall.** An audio insert for 15.5 s produced 15.4667 s; `trim_clip newEnd` fixed it.
  Re-read durations of placed audio; fix when it matters (music ends, sync).
- **`razor_clip` cuts one track only** (linked audio not cut, verified). Use `razor_all_tracks` (unverified) or
  razor each track.
- **Frames stay local.** `export_frame` with `returnImage:false` and `outputPath` under
  `<project>/.film-editor/frames/` (verified). Returning the image sends it to the cloud model: only with the
  per-project permission recorded in `editing/state.md`. `export_frame` also sets/restores the sequence in/out
  and deletes an existing PNG of the same name.
- **Never overwrite approved work.** `export_sequence` silently overwrote an existing file (verified). Test
  `[ -e path ]` before every export and bump the version instead. Approved sequences are never edited (§5).
- **Denied/disabled, never work around:** `execute_extendscript` and ElevenLabs tools (disabled in the server);
  `save_project_as`, `close_project` (saves by default), `create_proxy`, `relink_media`, `set_scratch_disks`,
  `set_xmp_metadata` (denied in settings). No raw ExtendScript by any route. Ask before any install.
- **Callable but destructive: only on the director's explicit request, naming the target:** `open_project`,
  `new_project` (switch the open project), `delete_project_items`, `delete_sequence`, `clear_checkpoints`,
  `consolidate_duplicates`, `clear_markers`, `remove_track`, `remove_empty_tracks`, `close_sequence`, and the
  proxy tools `attach_proxy` / `toggle_proxies` (no proxies unless the director asks). Never as a side step.
- **Originals are read-only.** Never import from, export to or write next to the footage folder except reading.

## 3. Track layout (default; record per project in `editing/state.md`)

| Track | Use |
|---|---|
| V1 | main picture |
| V2 | cutaways, overlays, picture-in-picture |
| V3+ | titles (`add_text` picks a free track above V1; verified it used V3) |
| A1 | sync sound linked to V1 |
| A2 | buffer for linked audio of V2 material (keep empty or accept overwrites) |
| A3 | music (locked when not editing it) |
| A4 | ambience / sound bridges / room tone (locked when not editing it) |

**Native builds (`native_build.py`) map roles to tracks**, bottom to top: `background` (grounds and `under_picture`
graphics) → `picture` (clips) → `panel` (`tile`, `grid`) → `photo` (stills) → graphics, packed by `z_order`
(plates, texture, type). Each tier gets as many tracks as its overlaps need. Audio: `spine` (the continuous live or
music bed) → `secondary` (any role containing `crowd` or `secondary`) → `ambience` (`amb`, `room`). A package gives
roles and `z_order`, never track numbers: the builder assigns tracks, so a later package cannot collide with one
placed earlier.

Add tracks with `add_tracks` (unverified) if the template sequence has fewer. Name them with `rename_track`
(unverified). The 3 V / 4 A default comes from `create_sequence` (verified).

## 4. Recipes

**Place media.** `append_clip` / `insert_clip` (ripples later clips on targeted tracks) / `overwrite_clip`, with
`sourceIn`/`sourceOut` in seconds (all verified; audio-only insert on A2 did not ripple V1/A1). Placements also
change the project item's in/out; harmless, but do not rely on item in/out.

**Source in-points snap earlier (verified in a sandbox rough cut).** A requested `sourceIn` is
rounded down to a source frame and then down again to the sequence frame grid. With a 24 fps source in a 30 fps
sequence, 25.9 became 25.8667 and 27.45 became 27.4, each just before a cut in the source, so both clips opened
with one frame of the previous shot. When taking a shot out of an already-edited source (a previous export or an
openly licensed film), set `sourceIn` at least two source frames after the cut, read back `sourceIn` from
`get_timeline_clips`, and check the first frame: `export_frame returnImage:false` at the clip start and one frame
later, then compare locally (`ffmpeg ... psnr`); a same-shot pair scores far higher than a cut. Camera originals
that hold one shot per file are not affected.

**Source-internal cuts and fades.** An already-edited source carries its own cuts, fades and dissolves into the
sequence. A clip can hold several shots (in one sandbox demo, three clips held cuts made by the trailer's
editor: twelve shots on screen from nine clips). A source fade-out cut off part-way reads as an error (the shot
dimmed by a third, then cut), and a clip that starts inside a fade-in arrives dim. Before placing, list the
source's cut and fade times, keep `sourceIn` and `sourceOut` clear of them (or let a fade finish on purpose) and
note them beside the clip in the read-out. Do not call a film "straight cuts only" when its sources dissolve.

**Scripted work outside a harness session** is not part of this skill. Drive Premiere only through the harness's `premiere-connector` tools, with the Premiere lease held.

**Panel reconnects.** After a runner start the panel reconnected in about 2 to 4 s, but once it took about a
minute with no error. Poll `get_status` until `connected` is true before
the first edit; a few "not connected" replies are not a failure.

**Generated graphics with alpha (verified).** A ProRes 4444 movie from `scripts/motion_render.swift`
imports through `import_media` as "Straight Alpha", composites correctly on V2 over picture, and is frame-accurate:
the Premiere frame at 1.5 s matched renderer frame 30 at 57 dB, against 29 dB for the neighbouring frames (the
card starts at 0.5 s on the timeline), and `#C9A46A` came back as `#C8A36A`. Give each revision of a graphic a
**new file name** and import it fresh. A movie re-rendered over the name of an imported file is not picked up:
in a sandbox test, `export_sequence` itself (not only frame exports) used the stale render, so the
export kept the old title exit. Relinking to a replaced file is untested. See `references/motion-design.md`.

**Handles before a transition.** From `get_project_item_info`: `Media Start`, `Media End` (verified fields). From
`get_timeline_clips`: `sourceIn`, `sourceOut`. Head handle = `sourceIn − Media Start`; tail handle =
`Media End − sourceOut`. A centred transition of length d needs outgoing tail ≥ d/2 and incoming head ≥ d/2;
otherwise use `alignment: start|end`, shorten d, or trim to create handles. Then read `get_transitions`.
Verified names: Cross Dissolve, Dip to Black (video), Constant Power, Exponential Fade (audio). Others:
`get_effects_list kind:videoTransitions|audioTransitions`.

**Trim, split, move, rearrange.** `trim_clip` (head/tail, source follows, linked follows), `razor_clip`,
`move_clip` (linked audio follows; **do not use on overlays**: it has left an invisible extension back to the clip's old start that timeline reads did not show and the export did, so revise by `remove_clip` and re-place with `overwrite_clip`, then check exported frames), `close_gaps` (its `gapsClosed` counts moved clips, not gaps),
`ripple_delete_range` with `dry_run` first (accurate in tests). All verified. `slip_clip`, `slide_clip`,
`move_clip_to_track`, `remove_clip`: unverified.

**J-cut / L-cut (verified).** L-cut at a cut at time T (outgoing sound runs under incoming picture for x s):
`trim_clip` the incoming *audio* clip `newStart: T+x, includeLinked:false`, then `trim_clip` the outgoing
audio `newEnd: T+x, includeLinked:false` (needs tail handle). J-cut is the mirror (incoming sound early).
Verify with `get_clips_at_time T+x/2`.

**Standalone WAV source marks.** On a disposable 30 fps sequence, Premiere placed a 48 kHz stereo WAV requested at 0.5–3.5 s one frame early. Its three-second export matched source samples 22400–166399. The same PCM in a 30 fps MOV placed on A1 matched samples 24000–167999, and the native builder removed the companion picture. Keep the four-mark placement check enabled.

To prepare a carrier for an existing audible native audio row, run the following command with its plan and item ID. The row needs a source basename, absolute path and matching full-file `source_sha256`. The command accepts zero-origin stereo PCM16 WAV at 48 kHz on a 30/1 plan with whole-frame media and edit boundaries. It checks the complete RIFF container, permitting only the PCM format and data, zero-filled padding, and an optional encoder string. WAV files with timing metadata or unrecognized chunks are refused. It records the input plan hash, row ID, both file hashes, full interleaved PCM hash, sample count and selected sample interval in the new folder’s `lineage.json`.

```sh
python3 scripts/source_conform.py prepare-pcm-carrier --plan "$plan" --audio-id "$audio_id" --folder "$new_folder"
```

Preparation leaves the editorial plan intact. To adopt the disclosed derivative, use the receipt’s exact paths in the existing lineage command, retain both media files and the receipt, and revise the approved audio row through the normal plan review. Keep its track, source marks, mix and director’s sound decision. The revised row’s source path and hash identify the MOV. Canonical productions also need the derivative declared as the actual media asset so native-source verification agrees. Guided builds need the updated plan and source inventory reviewed before execution. Verify the retained A1 clip, the absent companion picture and the exported samples.

```sh
python3 scripts/intent.py lineage --project "$project" --derived "$carrier_mov" --source "$original_wav"
```

**Audio levels.** `set_clip_volume` (dB), `fade_clip_volume` (fade in/out keyframes), `get_clip_volume` (all
verified; levels matched predictions within 0.1 dB in the export). **Keyframed volume is verified:**
`set_clip_volume` with `time` (seconds) adds a keyframe and returns the full keyframe list (verified: keyframes
at 15.1, 15.3 and 15.9 s making a 30 dB dip measured about 30 dB in the export; checkpoints also restore volume
keyframes). Track volume, channel volume, mute: unverified. **Duplicate-key quirk (production):**
`set_clip_volume` with a `time` that already holds a key adds a second key at that time instead of replacing it;
remove the old key (`remove_keyframe`) and read the list back. The same happens with `set_effect_property` on the
Volume effect's Level: re-read the keys with `get_keyframes`, then remove the stale one by index, **higher index
first** (indices shift after each removal), and read back again.

**Clip Level scale (production, Premiere 26.3).** The Level value read through the effect properties is
**linear gain × 10^(−15/20)** (0 dB reads 0.1778): a plan's +3.0 dB read back as 0.2512 and +7.8 dB as 0.4365.
So dB = 20·log10(value) + 15. Multiplying a key's value by 10^(Δ/20) changes it by exactly Δ dB, which is the
safe way to trim existing keys (for example −1.5 dB on the keys of the clips over a true-peak limit).

**Framing.** `set_clip_transform` with pixel x/y and percent scale (verified). Fill scale =
`100 × max(seqW/srcW, seqH/srcH)` using the clip's *display* size: 1920×1080 into 1080×1920 → 177.78. Reframe
by moving x (centre = seqW/2). Rotation metadata (iPhone portrait) is usually honoured (verified; see the
exception below). Keyframed moves: see "Positions, keyframes and crops". `auto_reframe_sequence`: unverified;
prefer native portrait footage for portrait cuts, and `scripts/frame_track.py` for subject-aware reframes.

**Colour (Lumetri).** `apply_effect effectName:"Lumetri Color"` (verified). Lumetri property *names repeat*
(two Temperature, three Saturation): always address by index after `get_clip_effects`. Indices seen on 26.3:
Basic Temperature 14, Tint 15, Saturation 16, Exposure 19, Contrast 20, Highlights 21, Shadows 22, Whites 23,
Blacks 24; Creative Faded Film 40, Vibrance 42, Saturation 43; Vignette Amount 110. Temperature was verified by measurement (Saturation was set without error but not
measured); re-check indices on other Premiere versions. Verify a grade locally:
export the frame (`returnImage:false`), then
`ffmpeg -v error -i f.png -vf scale=1:1:flags=area,format=rgb24 -f rawvideo - | od -An -tu1` gives mean R G B
(warmer = R−B rises). Match shots by comparing these numbers on the same subject before applying a look.
For a shared look, apply the same values to each clip; adjustment layers via the connector are unverified.

**Titles.** `add_text` renders the text to a **PNG** (stored in `~/Documents/Premiere Connector/text/`) and
places it as a still (verified). It is not editable as text in Premiere. Always record the full spec in
`editing/titles.md` (text, font, size px, colour, stroke/shadow, background, position or x/y, start, duration,
fades, asset path) so it can be regenerated: `remove_clip` the old title, `add_text` with the edited spec.
Native editable options, preferred when available: `add_captions` (real caption track) and After Effects
`.mogrt` templates via `import_mogrt` + `set_mogrt_property` (both unverified; test on a sandbox clone first).
Fonts: any installed font name works (`system_profiler SPFontsDataType | grep "Full Name"` lists them).
Defaults are a **bold system font with a drop shadow**: always pass `font` and `shadow:false` (unless the
spec wants a shadow), plus `fontSize`, `color` and `position` or `x`/`y`. `add_text` has no fade, tracking or
weight parameters: choose weight through the font name (e.g. `Helvetica Neue Light`), add spaces only if the
spec says so, and fade with Opacity keyframes (`set_clip_transform` with `time`, unverified) or a short
Cross Dissolve on the title clip (needs handles; check).

**Markers from music analysis.** `add_markers` with the array from
`<project>/.film-editor/music/<track>.markers.json`, shifted by the music clip's timeline start (verified:
markers read back at exact times with `get_markers`). Use phrase and section markers, not every beat.

**Speed.** `set_clip_speed` (checkpointed; unverified live). Mixed 24/30 fps clips play at sequence rate (verified);
for slow motion from high-frame-rate clips, test `set_override_frame_rate` on a clone first (unverified).

**FCP XML import (verified in production).** Agent-written FCP7 XML in Premiere's own export structure imports exactly: exploded stereo audio tracks, Audio Levels keyframes, Constant Power `transitionitem`s, and source in-points when `pproTicksIn/Out` are written (frame-only in-points from 24 fps sources land at ×0.8). A re-imported Premiere picture XML keeps Lumetri and Motion; SDR Conform is lost and must be reapplied. Premiere ignores XML track names: rename after import. Writer: `scripts/audio_xml.py`; details in `sound-mixing.md` §6. Keyframe easing is applied after import with `set_keyframe_interpolation` ("ease" → bezier, verified on four films).

**Correction (learned in production):**
- Ticks protect a 24 fps clip only when the clipitem's `<rate><timebase>` is 30, as in Premiere's own exports and `audio_xml.py`. A clipitem written with timebase 24 still imported at ×0.8 (a clip landed at 3.2 s instead of 4.0 s) despite correct ticks.
- **Rule:** write every clipitem on the sequence timebase, and read back each 24 fps clip's `sourceIn` after import.
- **Round-trip check:** after import, `export_fcp_xml` of the active sequence and compare it with the built XML (clip counts, keyframe counts, `pproTicksIn`).
- **Two export quirks:**
  - Premiere's export reports clips beside a transition with start or end −1 and their in-point at the transition head (half the transition earlier). That is not a sync error.
  - `export_fcp_xml` ignores its sequence argument and exports the active sequence.
- **SDR Conform:** HLG clips list as Lumetri then SDR Conform in `get_clip_info` even when SDR Conform was applied first. Previously approved clips list the same way.
- **HLG clips arrive through XML import without tone mapping.** In an SDR sequence they exported washed out (mean luma about 217, peaks at 255, saturation about 17 on a 0–255 scale); `apply_effect` `SDR Conform` with its defaults gave about 189 / 235 / 34, in line with the neighbouring SDR shots. When building a plan, list the HDR sources (ffprobe `color_transfer` `arib-std-b67` for HLG, `smpte2084` for PQ), apply SDR Conform (or the project's auto tone-mapping) to each before export, and in QA compare each HDR shot's luma and saturation with its neighbours.
- **Overlapping clips on one track stay overlapped.** An XML that puts two overlapping clipitems on one track (two captions with overlapping ranges on the card track; a bed and a sync clip both on A1 in a split screen) imports them that way, and one hides the other. Give each overlapping clip its own track before import (`edit_build.py` allocates video tracks and stereo audio lanes by overlap and reports the moves), or fix after import with `add_tracks` and `move_clip_to_track`, then re-read.

**Positions, keyframes and crops (verified in two productions, Premiere 26.3).**
- **FCP XML Basic Motion `center` is unreliable.** Horizontal offsets come out as a fraction of the sequence width,
  but the vertical offset is scaled by a source-dependent factor (three different factors seen for three source
  sizes). Write the XML with scale and a centre of 0,0 only (`scripts/edit_build.py` does), then apply every
  position and crop natively from its `native.json` with `set_clip_transform`, and read each back with
  `get_clip_transform`.
- **Keyframed Position is verified:** `set_clip_transform` with `time` (seconds) at each key, then
  `set_keyframe_interpolation` `ease` on those keys, then `get_keyframes`. Keep a reframe to at most four keys
  (`frame_track.py`), and check the export with `render_match.py --track`.
- **Asymmetric crops** (`cropTop` ≠ `cropBottom`, or left/right) keep the clip's anchor: the kept strip stays
  where it was in the clip, so move the clip to put it where the composition wants it (`frame_track.py` gives
  the compensating position for bands).
- **Non-16:9 sources** (4:3, 3:4) pillarbox or overflow a band at "fit": default to fill, and crop bands natively.
- **A rotated phone clip can import unrotated.** One of 65 rotated clips came in as a 1920×1080 item (the project
  item was first created by a test XML). Detect it by comparing `get_project_item_info` Video Info with the
  ffprobe display size (rotation applied), or with `render_match.py` (a sideways shot scores near zero); fix it
  with `set_clip_transform` rotation 90 and the matching scale, then read back.
- **A/V links do not survive XML import.** Video and its audio arrive unlinked: move, trim and remove them
  together deliberately, or relink with `link_clips` and verify.
- **`overwrite_clip` on V2 with A2 locked created a new A3** for the linked audio. Lock and `dry_run` as in §2,
  and read where the audio landed.
- **Delayed stack tiles:** a tile whose picture starts late (`v_delay`) imports with its source in-point shifted by
  the same delay, so it stays in sync with its sound.
- **Eased keys can overshoot a crop edge.** Two Position keys 2 px apart next to the crop limit (1699 and 1701
  against a limit of 1706) gave black top rows mid-shot once eased. Keep keys at least about 25 px inside the limit
  (`frame_track.py --key-margin`, default 24) and let `render_match.py`'s edge scan confirm.
- **QA against what was applied.** Positions, crops and keys set natively (builder defaults, `frame_track.py`
  reframes, band crops, hand corrections) are merged into one apply list before applying; keep that list as the
  as-applied plan and give it to `render_match.py`, so the export is checked against what Premiere was told, not
  against the builder's first guess.

**Source ranges must lie inside the media.** A requested out-point past the end of a clip rendered black frames
(production). Before `overwrite_clip`, `insert_clip` or an XML import, check `sourceOut ≤ media duration − one
frame` (`get_project_item_info` Media End, or `scripts/edit_build.py --validate PLAN.json`), and after placing,
read back the clip's `sourceOut` and duration.

**Offline media.** `get_project_item_info` did *not* flag a file that went missing during the session. Check
locally: `get_project_items recursive:true`, then test every `mediaPath` exists on disk.

## 5. Versions, alternates and approvals (all verified)

- Names: `{PROJ} {DELIV} {stage} v{NN}[ {variant}]`, e.g. `LIS YT rough v03`, `LIS REEL fine v02 opening-B`.
- New version = `clone_sequence` of the latest, then `set_active_sequence` on the clone. Never edit in place
  across a review boundary.
- Alternates (three openings, pacing, soundtrack, grade, ending): clone the same base once per variant, change
  only what the variant tests, and describe each in `editing/decisions.md` (what differs, why, what to look for).
  The director reviews them side by side in Premiere's project panel. Verified with three openings of different
  lengths from one base.
- Approval: `rename_sequence` to append ` APPROVED`. Never mutate an APPROVED sequence; clone it to continue.
- Surgical revision: `native_build.py --update` is this rule applied to a plan diff: it clones the existing sequence to the next
  version (`clone_sequence`, §6b) and changes only the clone. It never edits a sequence in place and refuses an APPROVED one.
- `get_sequences` also lists checkpoint copies (`… · before <tool> HH:MM:SS`, `… · replaced HH:MM:SS`) from the
  `prmcp checkpoints` bin; ignore them when choosing what to edit. The connector keeps the newest 10 per
  sequence. `clear_checkpoints` and `delete_sequence` only on the director's request (`native_retention.py apply` is that request, see §6b).

## 6. Export

1. Re-check project identity; pick the sequence by exact name.
2. `[ -e <project>/exports/<name>.mp4 ]` must be false (overwrite is silent).
3. `export_sequence` with `preset` and `outputPath` (blocks until done). Verified presets on 26.3:
   `YouTube 1080p HD` (1920×1080, 30/1, BT.709); `00 - Match Source - High bitrate` (square 1080×1080, 30/1,
   BT.709); no `preset` (the default "H.264 Match Source - High bitrate": portrait 1080×1920, 30/1, BT.709). List others with `get_export_presets filter:"h.264"`.
4. Run `scripts/verify_export.py` (see `delivery-qa.md`) and record the result in `editing/export-spec.md`.
5. If a graphic was revised for this version, check the revision in the exported file itself, not in
   `export_frame` stills or the render: a stale graphic render can reach `export_sequence` (verified).
   For a title's hold and exit: `scripts/title_hold.py EXPORT --box X,Y,W,H --window T0-T1 --words N [--frames]` (entrance completion, exit start, readable hold against the reading time, fade or one-frame cut).
`queue_export`, `export_audio`, `export_fcp_xml`, AAF/OMF: unverified.

For a long `export_sequence` or `export_audio`, `premiere_client.py` reports elapsed time and observed output-file
activity to stderr every 15 seconds. The client sends one export request. It observes the output path without
polling Premiere, so a busy panel can keep encoding while the operator checks the command log and prepares
independent review work. A silent or unchanged output path can mean the encoder is buffering or writing elsewhere.
Growing bytes show activity. Completion requires the connector reply and the normal export checks.

An `export outcome unconfirmed` message means the connector stopped providing evidence before a final reply.
Keep the output and the existing edit. Check the encoder and the target file's activity, wait for the encoder to
close it, then verify the rendered file against the intended sequence and deliverable. Re-establish the correct
project, sequence and lease before any new mutation. Record the reconciled result and exact path in the production
checkpoint so a receiving harness can continue from the same timeline and file. Repeat an export only after its
previous outcome is reconciled, using a fresh path. An actual Premiere export error still stops the command.

## 6b. Native builds and finishing (`scripts/native_build.py`, `scripts/native_finish.py`)

A plan JSON (plus graphics package specs) becomes an editable Premiere sequence through the connector itself, not an
XML import; `native_finish.py` exports, measures and applies the final gain natively. Both run only in the operator
session: `preflight` ready, Premiere lease held (`session.py check --premiere` is run first), and the open project
named on the command line (`--expect-project "My Film.prproj"`), with its path inside `--project` and no other
project open; anything else stops before any mutation (a same-named backup elsewhere does not pass). The builder
makes the new sequence active and checks it with `get_active_sequence` before placing anything, and refuses a
plan item whose name matches more than one project item. Both use
`premiere_client.py`, so the deny list holds. `native_build.py --dry-run` prints the track allocation without
Premiere. Plan and spec fields are in the script's `--help`.

Lessons they encode, verified on Premiere 26.3 in production:

- **Linked halves come along, both ways.** `overwrite_clip` of a video item places its linked audio too; an audio
  overwrite of an item with picture places the linked **video on a new top track**, which hid every graphic above
  it. The builder keeps the half it wanted: `unlink_clip`, then `remove_clip` with `includeLinked:false` on the
  other half. Readback counts video and audio items against the plan to catch a stray half.
- **Occupied tracks are protected on both media types.** A lock can redirect linked media. Before overwrite,
  the builder verifies locks on occupied opposite tracks at or after the insertion point. It also checks that
  the target track is clear from that point onward because Premiere can clamp or ignore source marks during overwrite.
- **Use Premiere's dimensions for stills.** Premiere's size for a portrait JPEG can differ from ffprobe's (EXIF
  orientation). Cover-fit reads `get_project_item_info` → `Video Info` ("W x H (par)"), then scale =
  max(boxW/srcW, boxH/srcH); crop percentages split around `crop_anchor`; the centre moves by
  x = box_cx − (cropL − cropR)/100 · displayW/2 (and the same in y), because Premiere crops in source space.
- **Lumetri by index.** Names repeat inside Lumetri; the builder addresses Temperature 14, Tint 15, Saturation 16,
  Exposure 19, Contrast 20, Highlights 21, Shadows 22, Whites 23, Blacks 24 (re-check on other versions).
- **`ease` reads back as bezier.** `set_keyframe_interpolation interpolation:"ease"` succeeds and reports
  `bezier`: verify interpolation as bezier.
- **Track allocation.** Greedy interval lanes per picture tier (background < picture < panel < photo), then the
  graphics packed by `z_order`, order-preserving: each layer goes on the lowest lane above every overlapping
  lower-z layer and free in time. Intervals use sequence frames. Touching clips share a lane and every overlap
  gets a separate lane. Audio: spine, secondary,
  ambience tiers. Track names default to the tier names; a plan may set `track_names`.
- **Readback is the proof.** The builder compares timeline and source boundaries within connector serialization
  precision, checks track and project item identity, and verifies clip counts before saving. It reads back the
  audio Level keys it writes, using the observed clip bounds for key placement. Use exported frames and audio
  measurements to verify the result. A fresh build with a placement mismatch exits 6 and records the problem.
  Millisecond-rounded plan marks are normalized to their frame span. If mixed-rate Premiere snapping changes
  a requested source boundary, inspect the source cut and adjust the plan before building a new version.
- **Track names Premiere refuses open a modal dialog.** `\ / : * ? " < > |` in `rename_track` raise a blocking
  "Invalid Track Name" dialog, and every later call times out. The builder replaces them with `-`.
- **A safety ceiling on every audio clip.** Each placed audio clip gets a Hard Limiter at `--limiter-ceiling`
  (default −2.5 dB, Maximum Amplitude 0.975, Limit True Peak on; `--no-limiter` to skip). It catches stray peaks;
  it is not the loudness step, and a value read as dB (0.85 for "−15") crushes the mix. The report records it.
- **Package photos and stills.** A package's `photos[]` replaces the named plan item with a PNG already sized to its
  box (placed at 100 % in the box centre, with the package's keyframes; no cover-fit). A plan clip with
  `freeze_at` becomes a PNG of that source frame (ffmpeg, kept next to the plan in `stills/`, extracted before any
  Premiere call), because the connector has no frame hold. Imports go into bins the builder creates when missing;
  `find_project_items` does not return bin paths, so a same-named bin elsewhere in the project counts as present
  (no duplicate bins, but check where the import landed).
- **Keyframes stay on the clip.** Position, scale, rotation, opacity and the four crops can be keyed (crop keys make
  plate wipes); a key outside the clip is clamped to its first or last frame. Plan `motion[]` keys are written in
  plan coordinates (relative to the plan's x/y and scale, or to the box centre and 100 % for a boxed item without
  them) and re-based after cover-fit (the centre and scale change).
- **An audit of every call.** The builder writes each connector call and answer to `build_<name>.calls.jsonl` next
  to the plan (`premiere_client.Client(log=...)`).
- **Two JSON blocks.** Mutations can answer with two text blocks (result, then a change report); the client
  parses the first (`premiere_client.Client.call_json`).
- **Finishing is gain-only and native.** `native_finish.py` exports with `export_sequence`, measures with ffmpeg
  `ebur128`, applies one offset to every audio track (`set_track_volume`, relative to each track's current value,
  so the balance is kept) and measures again; the reported numbers are always the delivered file's. The corrected
  file reuses the exported picture bit for bit (`--correct auto`), so one full export is enough; Premiere exports again
  only for a clipped mix, a guided build, a non-MP4/MOV output or `--correct export`. A track or master effect after
  the fader (a limiter) can make the project's next export differ slightly from that file.
  True peak above `--tp` reduces the offset and is reported; finishing adds no limiter (the builder's per-clip
  safety ceiling is the only one, and it is reported). Each round writes a new
  file and an existing output stops the run (`export_sequence` overwrites silently).
- **Internal audio scales** (`scripts/premiere_levels.py`). Clip Volume Level = linear × 10^(−15/20) (0 dB =
  0.17783). Hard Limiter "Maximum Amplitude" is normalised and linear in dB: 1.0 = 0 dB, 0.0 = −100 dB, so
  0.975 = −2.5 dB and 0.85 = −15 dB (0.85 set by mistake crushed the loudness range from 5.7 to 2.0 LU).
  "Limit True Peak" is property index 7 (set 1). Convert with `premiere_levels.py level|limiter VALUE [--reverse]`.

### Execution safeguards (journal, imports, leases, surgical updates)

Each rule below exists because a real production lost time or work to its absence.

- **Build journal.** Every mutation step (bin, import batch, sequence, track setup and rename, each clip placement, its
  transform and keyframes, Lumetri, audio levels, Hard Limiter, markers) is appended to
  `<project>/.film-editor/builds/<sequence name>.jsonl` before it runs (`intent`) and after it (`done`, with the returned
  ids), and fsynced. A `halt` record says why a run stopped; a final `state` record lists every placed item (plan `id`,
  source, start, end, track, content hash, clip id) and is what `--update` matches against. A journal whose build
  finished (it has a `state`) and whose sequence is gone is set aside as `.old`; an unfinished one is never mixed into a
  new build.
- **Resume by reconcile.** After any exit 4, 5 or 7 a plain re-run is refused (exit 2, nothing sent): a blind re-run
  duplicates imports and clips. `native_build.py ... --resume` first reads Premiere's ACTUAL state (project items, the
  sequence, `get_timeline_clips`), reconciles it with the journal and the plan, skips every step whose effect is verifiably
  present (placement identity, track and source and timeline ranges), and continues from the first missing one.
  The connector overwrite response and timeline readback together identify the linked halves the builder may remove.
  A lost overwrite or sequence creation response requires inspection and a new build version. Steps that cannot be read back and are not idempotent
  (`apply_effect`: Lumetri and Hard Limiter; `add_markers`) are never repeated blindly: a started, unconfirmed one stops
  the resume (exit 2) and names itself. Check it in Premiere, then `--resume --redo-unverified`. Idempotent steps
  (`rename_track`, transforms, keyframes, levels, locks) are simply repeated. Without a journal an existing sequence
  cannot be reconciled: bump the version.
- **Imports: reuse, batch, fail fast.** Before importing, the builder looks up each file's project item by name, media
  path and size and reuses it; a same-named item from another path or of another size stops the build (exit 2) instead of
  creating a duplicate. The rest is imported before the sequence is created, in batches (`--import-batch`, default 8),
  each with its own timeout (`--import-timeout`, default 300 s) so one slow batch does not hide behind the 90 s default.
  On a timeout it queries the project for what arrived when the panel answers, records it (`timeout` journal record),
  and stops with exit 4. The operator checks for a busy import or a modal dialog (offline media, a codec or save prompt,
  a warning, a crash report) before choosing a recovery action. `--resume` checks the project and imports missing files
  after the operator verifies its media state.
- **Surgical updates.** `native_build.py --update --plan NEW.json --name "SEQ v07"` (plan items need an `id`; graphics
  layers get one from their file and start) applies the plan diff to the existing sequence per §5's versioning: it
  verifies the source against its journal, `clone_sequence`s it to the next version (`SEQ v08`, or `--to`), makes a
  `create_checkpoint`, and then only removes the clips of removed, moved and changed items and places the moved, changed
  and added ones. A placement before a retained clip on the same lane needs a new build version. A journal from an older
  builder needs a new build version if it lacks source-range and identity evidence. The report lists `unchanged`, `removed`, `moved`,
  `changed`, `added`. A marker that is new is added; one that was removed or changed is reported (`markers_not_removed`),
  not touched. It refuses an APPROVED sequence (as source or target), a sequence with no finished journal, one changed by
  hand since its build, and an existing target (use `--resume` to continue an interrupted update). The clone uses `clone_sequence {sequence, newName}` and the checkpoint `create_checkpoint {label}`
  (checked against the connector's tool schemas).
- **Lease safety in chains.** The Premiere lease is checked at the start (`session.py check --premiere --generation N`, N the
  project-lease generation read from the lease at start or given with `--generation`), again before every batch import
  and every `--lease-every` (default 10) mutations. A failed check stops the build immediately with exit 7; nothing further
  is sent, not even the track unlock (a resume redoes it). `native_finish.py` re-checks before every export, correction
  and save the same way. A shell or Python chain that drives several builds or finishes must stop at the first non-zero
  exit, and above all at 7: `native_build.py ... || exit $?` (or `set -e`), never `;` or `|| true`. Exit 7 means another
  session may be operating Premiere: do not retry or take the lease over without the director.
- **Cleanup order.** `session.py release` and `check` need the project folder, its markers and `.film-editor/`. Cleanup
  paths (`storage.py archive-dirs`, `vault.py reclaim-apply`, `lifecycle.py` archiving) call
  `session.release_before_cleanup` first: this session's leases are released (a dead session's are removed), a lease held by
  another live session refuses the cleanup, and only then is anything of the project removed. `release` and `handoff` also work
  on a project whose markers were already removed, and never recreate it.

Limitations: the placement integrity checks and Level automation have synthetic connector coverage. A disposable
Premiere project still needs mixed-rate source trims, linked overwrite with occupied tracks, short fades with the
playhead elsewhere, and an export and reopen check after save. Keyframes support position, scale, rotation, opacity and the four crops. Looks are
limited to explicit Lumetri values and the `bw` and `xerox` presets (saturation 0; the xerox preset also contrast
45, blacks −20); a full photocopier treatment is a package PNG (see `creative-structures.md` §7). Track and clip volume read-back after `set_track_volume` is measured in
the export, not read from Premiere. A timeout mid-build leaves a partial sequence: `--resume` reconciles it with Premiere's real state (see
*Execution safeguards*); if no journal exists, bump the version.

### Host memory and bounded batches (exit 8)

A large native assembly once drove Premiere's reported memory past what the Mac could hold, and macOS paused the Adobe applications. The mechanism is **not established**; the safeguards below do not depend on it.

- **Gate.** `host_memory.py` samples system memory pressure, swap use and its growth during the run, and the Premiere process's resident size (read only, never signals an app). Resident size is a lower bound of Activity Monitor's figure (compressed memory is not resident), so pressure and swap are what stop a run; the footprint ceiling (default 55 % of physical memory), `--growth-mb-per-op` and `--memory-stop-gb` add to them. An unreadable signal warns and is journaled; it never passes as healthy.
- **Boundaries.** The gate runs between items and before each import batch, never inside a step, so a pause leaves no intent without a receipt. A stop is journaled (`pause`), nothing is retried, and the run exits 8 with a partial report. A resume on a host that is still unsafe pauses again before sending work.
- **Bounded batches.** The builder checks `--max-ops N` before starting another placement or removal. After reaching the threshold, it finishes the current item, including unlinking and removing a companion, checkpoints eligible work and pauses with exit 8. Use `--resume` for the next batch. `--checkpoint-every N` makes a checkpoint due after N attempts since the preceding checkpoint or invocation start. Saving the checkpoint also counts. During surgical removals it checks the full expected surviving inventory and records the removed clip IDs for recovery. Disposable runs save checkpoints with `--save`.
- **Mutation counts.** The report’s `mutation_accounting` records both configured thresholds and the builder’s `attempted_mutations` for this invocation. Its `last_checkpoint` records the count before saving (`before_save_ops`), at checkpoint completion (`ops`), and since the preceding checkpoint or invocation start (`interval_ops`). It is null until the invocation completes a verified checkpoint.

- **Checkpoint mismatch.** A resume whose timeline lacks clips recorded at the last verified checkpoint (an older saved state was reopened) stops with exit 2 before anything is sent. Inspect the project; if the state was lost, build a new version.
- **Recycling an application** belongs to the production harness. `host_memory.recycle_blockers` lists what must hold first: director authorization, the lease, the owned project, and a verified, saved checkpoint; after reopening, run `--resume`, which re-reads the real state.
- **Lean reads and bounded verification.** Between full reads a placement is checked from the overwrite receipt and one `get_clip_info` per new clip, against a local model of the timeline. Before a fresh placement, the builder compares the full timeline with the model when at least `--checkpoint-every` mutations have been attempted since its last full read (50 when periodic checkpoints are disabled). It also verifies at checkpoints and final readback. A detected difference records `drift` in the journal and stops the build with exit 6, or 2 on resume. If the connector's clip record lacks a compared field, lean reads switch off and full reads resume. `--full-reads` restores per-placement full reads.
- **Production saves.** Without `--disposable`, every checkpoint (including one before the first placement and one before a pause when due) saves and verifies: same project, lease held, project file non-empty and rewritten, journal on disk matches. A failed verification stops with exit 2.
- **Repair.** `--resume --repair` re-places only missing or wrong journaled items. It refuses an occupied slot or a later clip on the same lane before sending a removal or overwrite, because a clamped source mark can extend the overwrite past the planned slot. Build a new version for a refused repair. Production still saves first and checks the timeline after placement. **Middle slot (experimental, fake-connector tested, not native-accepted):** `--resume --repair --middle-slot` (with `--save`, or in production) repairs a slot that has later same-lane clips. It refuses with nothing sent unless one full read identifies every clip once, reports the sequence duration, and shows every later same-lane neighbour is one this build's journal placed. It then takes a verified save, removes the damaged clip with an explicit `ripple:false`, places the item, and after each step re-reads the whole timeline: every neighbour must keep its ID, track and bounds, no other clip may appear, and the sequence duration must not change (Premiere 26.5.3 shortened a five-second sequence to three seconds in a middle-slot control). Any difference stops without saving, journals `middle-slot-failed` and names the verified save to reopen. The overwrite itself can still reach a neighbour before readback; the verified save is the rollback for that case.
- **Measured (synthetic fake connector, 40 % linked clips, 612 items):** original behavior 6,439 calls, 380,493 clip records, 277 MB of responses, 1,237 timeline reads, 3,219 active-sequence checks, 164 s; lean 3,762 calls, 10,518 clip records, 4.6 MB, 31 timeline reads, 30 strong checks, 47 s; both with zero readback problems. The fake's `get_active_sequence` returns per-track item lists (as modelled from the connector), so the routine check now uses `get_project_info`. **Not established:** whether this amplification, undo history, retained ExtendScript objects or media loading drives Premiere's memory. That needs a disposable project and the designated operator.

A storage loss detected mid-run also exits 8 and can leave an outstanding request without a receipt; it records a
pause (`.film-editor/storage-pause.json`), and `--resume` is refused until `--resume --storage-verified` re-checks the
volumes and media. A storage refusal before any request was sent exits 2 and needs no reconciliation. Follow
[Resume after an unexpected disconnect](storage.md#resume-after-an-unexpected-disconnect) before restarting the build.

### Production checkpoint intervals

Take the lower of the memory and timeline caps below. The default is 50 or the cap, whichever is lower.
An explicit production interval must fit the cap and be at least one operation. These conservative settings
await the disposable Premiere timing and memory sweep. Disposable builds default to 50 and allow an explicit
interval from 0 to 200 for that sweep.

| Resource | Condition | Maximum operations between checks |
| --- | --- | ---: |
| Physical memory | Unknown or less than 16 GiB | 25 |
| Physical memory | 16 GiB to under 32 GiB | 50 |
| Physical memory | 32 GiB to under 64 GiB | 100 |
| Physical memory | At least 64 GiB | 200 |
| Planned timeline items | Up to 150 | 200 |
| Planned timeline items | 151 to 400 | 50 |
| Planned timeline items | More than 400 | 25 |

### Native sequence retention (`scripts/native_retention.py`)

Incomplete builds that never produced a verified master cannot be a rollback, so the rollback rule keeps them. When the
director has said they may go, record it once (`lifecycle.py authorize --operation remove-sequences --subject NAME ...`,
references/lifecycle.md): retention then removes exactly those names when each is unverified and older than the newest
verified version of its edition (the interrupted-build hold is waived for them too), with the usual backup, journal and
readback. Only superseded versions and failed builds (never recorded in `versions.json`) are released; current,
approved, in-flight, rollback and unverified versions, and nested, active, pinned, delivered and newer sequences stay.
The first completed apply that evaluates any of its sequences consumes it, even when some or all names stayed
protected, so a later rebuild under the same name never inherits it; a paused or failed apply keeps it for the resume.

**Status: fake-connector-tested only.** Nothing here has run against a real Premiere; the labels `verified` and `native-tested` do not apply until the disposable-project acceptance (`native-acceptance-plan.md`, step 15) passes.

- **Automatic trigger, two validated checkpoints:** (1) `native_build.py` after a build that passed readback and was saved; (2) `native_finish.py` after a review export that passed loudness and true-peak QA (with `--save`, or `--retention apply`). All modes report the plan, kept sequence reasons and file candidates to `.film-editor/retention/native-last.json` and `splice.py status`. Automatic deletion waits for native delete-time protection to pass acceptance. The designated operator can explicitly choose `--retention apply` in the authorized disposable run. The pass is bounded (25 sequence deletions, then verify, save and stop; 100 files), does nothing and sends nothing when there is nothing to remove, and stops without deleting on any blocker, ambiguity, failed check or lost guard. **The exit code of the build or export stays the build's or export's own**: the retention outcome (`removed`, `planned`, `nothing to remove`, `blocked`, `paused`, `failed`, with its exit) is reported in `report["retention"]`, the QA output and stderr, never as the command's exit status. A guard that keeps everything (no `versions.json`, an unreadable record, an unknown active sequence) is a reported no-op (`blocked`, exit 0). The checkpoint uses the build's own memory limits (`--memory-stop-gb`, `--swap-stop-gb`, `--growth-mb-per-op`). `native_finish.py --retention apply` requires `--save` (retention saves the project first; without `--save` it would save the finish's unsaved gain changes) and is refused before any request otherwise. Exit codes of the standalone `native_retention.py apply` are the table above. The installed connector source declares `delete_sequence(sequence=ID)`.
- **Files go through the one retention engine.** After a clean native step (no blocker, no pause, exit 0) the same checkpoint calls `retention.checkpoint`: `storage_plan` plan + hold into the reversible store `.film-editor/retention-hold` (manifest-backed; `retention.py restore` puts files back). The candidates are superseded review exports, `graphics/<name>_vNN` and build artifacts as the engine classifies them (cleanup's derived categories, never sources, music, originals or `.prproj`, nothing referenced by a project, nothing in the last 15 minutes). Nothing is deleted at a checkpoint; `purge` stays a separate human step against an independent copy. A native failure, a pause or a refusal (another session's lease, an unusable volume) leaves every file in place and is reported as `files.skipped` / `files.refused`. cleanup.py's Trash flow keeps its own approval-token path (`cleanup.py recover`) and is not used here.
- **Storage guards (as for builds).** A recorded storage pause (`.film-editor/storage-pause.json`), an unusable configured root or a drive that is not mounted as registered refuses the run before any request; a drive lost between requests stops it with exit 8 before the next deletion. A deletion already requested when the drive was lost is an open journal intent: the next run reconciles it against Premiere and never repeats it.
- **Every run is journaled.** Reports, no-ops, refusals and applies each append one `audit` record (trigger `build`, `review-export` or `manual`, mode, plan, counts, exit, error, backup, files) to `.film-editor/retention/native.jsonl`; `splice.py status` shows the latest.

- **Policy, one authority.** `storage_plan.retention_kept` decides which version numbers of a film are kept (latest validated, one verified rollback, approved/final/keep/delivered, in flight, unverified); a sequence goes only when its version is in ITS film's `superseded`. On top, per deliverable format (16x9, 9x16, 4x5, from connector dimensions reduced to lowest terms; an explicit ratio in the name must agree): each (film, format) keeps its newest `--keep` (2) versions with verified masters, so a format whose newest version is older than the film's current one is never emptied. For a multi-format film, a master must be bound to the exact project, sequence ID, name and edition. `native_finish.py` records this identity in export QA, and `retention.py validate` keeps the binding when the hash, video dimensions and duration agree. Missing edition proof protects the candidates. Approved is film-wide, so approving v03 keeps v03 of every format (stricter, never looser).
- **Identity, never guessed.** A sequence is the connector id plus a name parsed as `<film> [<ratio>] vNN` and matched to an exact normalized versions.json film key (the catch-all `*` requires a build journal or the exact production name). Kept and reported as ambiguous: two sequences claiming one (film, format, version), a repeated name, two different version or ratio tokens, a name without version or film, a version versions.json does not record, a film no record names. Connector checkpoint copies (`X v03 . before <tool> HH:MM:SS`) are removed only together with the one superseded sequence they copy. **Temporary build sequences** are identified only by build-journal ownership: a `native_build.py --update` journals the one sequence its `create_checkpoint` adds as `temp-sequence` (id, name, and its own build sequence). Retention removes such a sequence only when exactly one build journal at rest (its build sequence's own journal, saved, nothing in flight) recorded it under its current id and name, and only together with, and before, that build sequence when it is itself removed. An unrecorded sequence, one claimed by two journals or recorded under another name, a build's own sequence and a name that claims a version are kept and reported. Without `delete_inactive_sequence` they are reported, never removed (fake-connector tested; native acceptance pending).
- **Unknown is a blocker, not an absence.** An existing record that cannot be read names nothing, so each of these keeps every sequence and is reported as a blocker: an unreadable, oversized, symlinked or unknown-format `exports/delivery.json` (the same check `retention_report` uses), a missing or unreadable creative review file it names, an unreadable lifecycle record, a connector that reports the active sequence nowhere (light sources first, then `get_active_sequence` as the build does; checked at planning and again before every deletion), and a production holding more than one main `.prproj` (their sequences are not examined; auto-saves and everything under `.film-editor` do not count).
- **Protected, kept with a reason in the report.** The active sequence and `--protect NAME`; names carrying APPROVED or FINAL; any sequence named by the lifecycle deliverables, the kept versions' records, `exports/delivery.json` or the creative review (`creative_review.file` / `.record`: a sequence whose name occurs in the review notes or record is treated as an approved study), or pinned in `protect_sequences` (film level or under `retention`); a build whose journal has a started step with no done, never finished, or stopped after its last finished state (and the sequence an update cloned from) until `--resume` recovers it; sequences nested, transitively, in anything kept; sequences whose media paths cannot be decoded or that reference offline media (`lifecycle.sequence_nesting` / `sequence_media` on the SAVED project); a sequence missing from the saved file; everything, when the saved file cannot be read.
- **Execution (`apply`), lease held:** verified save (`native_build.save_and_verify`, the same proof as a checkpoint) -> plan from the saved project -> a hash-verified copy of it in `.film-editor/retention/backups/<run>/` with a manifest -> per sequence, re-check the lease, the host memory gate, project path, the exact sequence inventory and active sequence, then journal intent, `delete_sequence`, verify the inventory, and journal done (`.film-editor/retention/native.jsonl`) -> verified save -> readback. `--max-ops N` bounds a run (verify, save, exit 8; run again). The journal records the whole pre-run inventory and verified backup. After a timeout or crash, a retry checks that inventory before saving and verifies the recovered state against the backup. It reconciles pending intents against Premiere (already gone: done; still there and still planned: deleted once; now protected: abandoned) and never deletes twice.
- **Readback proof:** every removed sequence is gone from `get_sequences` and from the saved file; every other sequence is present with its id and name; the kept sequences reference exactly the media paths they referenced before. A mismatch, an unverified save, a failed deletion or a lost lease stops the run at once (exit 6 / 2 / 2 / 7) with the backup and the reason in the report; nothing is retried and no later deletion is sent.
- **Recovery from the pre-retention copy.** Every apply first keeps a hash-verified copy of the saved project in `.film-editor/retention/backups/<run>/` with a manifest (the removed sequences, the source, the sha256). `native_retention.py recover --project ROOT [--run ID]` (read-only, no Premiere) re-verifies the copy against its manifest, lists each removed sequence with the media paths the copy gives it, and says whether the live saved project has it. The operator then opens the copy in Premiere as a second project, copies the sequence back into the live project (the live project is never replaced by the copy) and saves; running `recover` again must show `restored: true` for each sequence, proved from the saved live project and its media paths, not from the copy. A copy that no longer matches its manifest is refused. **Lifetime:** `cleanup.py` classifies `.film-editor/retention/` as a record (never an old backup to age out, never a candidate, and its media references keep those media from cleanup). Copies are deleted only by `native_retention.py prune --older-than DAYS [--yes]` (dry run by default; window 30 days, at least 7), which keeps the newest copy of every removed sequence (newer copies lack it) and the latest journaled run's copy; `--include-sole-copies` is the explicit decision that those sequences are not coming back; applying it is gated like `conclude` (project and Premiere leases, `--director-confirmed`, and `--director-note` with the director's own words in Autopilot). Every applied prune passes the storage guard and is journaled. **An interrupted run is not a permanent refusal:** a later run judges only the sequences the interrupted run knew (each still present under its name or one of its journaled deletions; new builds are not its business) and compares the kept sequences' media in the saved file with the copy BEFORE saving anything. A real difference (for example a kept sequence edited on purpose since) refuses with exit 6 and saves nothing; after inspecting the project against the copy, `native_retention.py conclude --project ROOT --by NAME` closes the open intents and journals the concluding readback so the next run proceeds. `conclude` is gated like a deletion: it re-checks the project and Premiere leases, needs `--director-confirmed` (the director agreed, after the inspection, to leave the project as it is), and in an Autopilot production also `--director-note` with the director's own words, journaled; Autopilot cannot conclude on its own word. It records every sequence the run knew that the saved project no longer has, and every one it tried to remove, as held by that copy, so `prune` treats the copy as their sole copy. **`prune` details:** a copy is dated by its run id and manifest time (never file times, which a copy or restore of the folder renews), sequences are matched by ID and name, the whole run folder is deleted, and a manifest that names another run than its own folder is skipped and reported. **Failed after removals:** if the last run failed after it removed something (for example a readback mismatch), `splice.py status` prints a `BLOCKED:` line with the exact `native_retention.py recover` command. A folder or record the engines refuse to read ends the run as `refused` (exit 2, nothing removed) and is audited like any other run. The one-main-project blocker uses cleanup's own project classification (`cleanup.project_classes`) and names the files. Tested with the fake connector, where the operator's step is stood in for by writing the copy over the fake's saved file; whether Premiere pastes the sequence back with its media intact is part of the native acceptance.
- **Residual native acceptance** (not established; see `native-acceptance-plan.md` step 15): behaviour against a real Premiere on a disposable project, in particular whether the connector can protect the active sequence at the moment of deletion, whether `delete_sequence` leaves the saved object graph as `sequence_nesting` expects, whether a deletion interrupted by a real timeout or crash reconciles from the journal, restoration of a removed sequence from the copy, and the file hold and restore on that project's real references.
- **Not established:** behaviour against a real Premiere (whether the saved project's object graph keeps nested-sequence references where `sequence_nesting` looks, whether a real project makes everything look nested, in which case nothing is removed: the safe failure). That needs a disposable project and the designated operator.

### Story, picture and review evidence (`scripts/story_review.py`)

Before moving an animated clip, record each key's offset in frames from the clip start. Where the connector stores a property in sequence time, place its keys at the new start plus those offsets and re-read their times and values. For a trim or retime, check which animation beats are still visible. Verify the entrance, hold, exit and any timed sound contact in the rendered edition.

Run `story_review.py qa PLAN [--pkg SPEC]` before a build and before approval: failures block (cropped story detail, title over a detail, title outside the safe area or too small, no entrance or exit, too little reading time, dangling graphic, missing or misordered story beat); warnings (flash shots, static holds, monotone pacing) are for the editor's judgment. Plans may carry `details`, `beat`, `story_beats` and graphics `role: "title"` with `box`, `font_px`, `words`, `in`, `out`, `anchor`. The review itself is a dated JSON record bound to the master's sha256 (`review-init`, `review-check`); any re-export makes it stale, and `review-carry` reuses only observations whose plan span is unchanged. Use `extracts` for short listening clips rather than asking for whole files. With `--export FILE`, every placed title is also measured on the decoded export (`title_hold.py`): entrance completion, exit start and readable hold, pass or fail per title with its numbers, and a title behind a subject (`behind_subject`, `readable_share`) held to its orientation's threshold. These checks are geometric and deterministic; they do not replace a person's eye on the exported picture, and phone-size judgement stays human.

## 6c. FFmpeg plan preview (`scripts/plan_preview.py`), only when Premiere is unavailable

`plan_preview.py OUT/<name>.plan.json OUT.mp4 [--range S E] [--size WxH] [--no-label] [--replace]` renders the resolved
`edit_build` plan to H.264/AAC with FFmpeg: tracks composited bottom to top at the plan size and fps (fill, fit and
paper framing, `scale`, `x`/`y`, `crop`, `crop_lr`, `v_delay`, rotation, VFR conformed), ProRes 4444 alpha cards with
straight alpha, the paper ground, shot sound at `rec_in - a_lead` with `gain_db` and fades, music with the plan's
ducking keys, optional top-level `sfx` stems (`[{path, rec_in, rec_out, src_in, gain_db}]`, added to the plan after
`edit_build`; mixed like music but never ducked and never ducking), 48 kHz stereo with a safety limiter (not loudness)
and an `ebur128` report. Long plans render segment by segment. It is a **labelled sketch, never the edit**: the label
"PLAN PREVIEW: not a Premiere export" is burned in (`--no-label` drops it; the metadata comment still says so), it
refuses to overwrite without `--replace`, never writes beside source media, and passes the storage gate. Limits: no
motion effects, transitions, Lumetri or Premiere audio effects; cards are laid at native size; the loudness is the
preview's own mix.

## 7. Known limits of this setup

- Verified surface ≈ 45 of 152 callable tools. The connector is a single-author CEP panel on Premiere's
  undocumented QE DOM; expect surprises on Premiere updates and re-verify after updating Premiere.
- Text titles are PNG assets (see above). Lumetri indices may shift between Premiere versions.

### Media presence (`scripts/media_presence.py`) and command status (`scripts/run_status.py`)

A build that finishes with its audio and without its pictures is not finished. Three independent checks run, none of which touches an Adobe application:

- **Source preflight** (before any import; `native_build.py` runs it itself): every sourced file must exist, be non-empty, be an encoding the application imports and decode. The bytes decide, not the extension. A progressive JPEG (SOF2), a CMYK JPEG, a lossless or 12-bit JPEG, a truncated file and a stream without a picture are named with the fix (`ffmpeg -i IN.jpg -q:v 2 OUT.jpg` writes a baseline JPEG). Nothing is sent to Premiere on a finding. Run it alone with `media_presence.py preflight --plan PLAN`.
- **Compatible working copies** (`working_copy.py`): for an encoding a copy can fix (progressive, CMYK, 12-bit or lossless JPEG; a picture under the wrong extension), `native_build.py --working-copies` (opt-in; without it the build refuses and names the option) places a baseline RGB JPEG or PNG copy from `<root>/.film-editor/working-copies/`, leaves the original untouched and journals each substitution before any import. A CMYK JPEG with an embedded ICC profile is matched to sRGB through it (sips, macOS) or refused; lineage records `colour_conversion`. Every copy must decode strictly at the expected size, whichever converter wrote it. EXIF orientation is applied to the pixels and the copy must match the original's oriented dimensions. Provenance goes through `intent.py lineage` (source path and SHA-256 to copy SHA-256, tool, parameters). The same bytes are converted once. A damaged source is refused, never concealed. `media_presence.py preflight --project ROOT [--make-copies]` offers, makes and uses the copies. A copy is `decoder-compatible` until `working_copy.py native` attaches an operator's native import record for its exact bytes (`adobe-verified`). The build report lists each copy it used.
- **Timeline presence** (at every checkpoint and at the final readback): each planned picture has a picture clip of its own media covering its whole span, enabled and online. Audio without its picture is reported as `audio-without-picture`; offline media (any of `offline`, `mediaOffline`, `online: false`, `mediaStatus`) as `picture-offline`. Matching clip counts are not evidence. The offline field names are the ones the connector is expected to report; they are not yet validated against a native readback.
- **Exported frames** (`media_presence.py frames --plan PLAN --export MASTER`): one frame from the middle of each picture span (at most 40, spread evenly) must not be flat black or white where a picture was planned. Mark an intentionally flat item `flat_ok`.

A placement that returns only linked audio stops with "the picture is missing: only linked audio arrived". If the connector reports a clip it cannot read back, the build reads the full timeline instead of trusting the report.

**Command status.** `native_build.py ... | tail -3` exits with `tail`'s status, so a failed build reads as success. Run long commands with `run_status.py run --log FILE --tail 20 -- CMD ARG...`: the full output goes to the log, a bounded tail to the screen, and the exit status is the command's own (a signal N is 128+N, a timeout 124, a command that cannot start 125). `run_status.py lint` names pipelines that hide a status and a success message that follows `;`.

### Creative approval and the brief (`delivery.py`, `brief_check.py`)

`delivery.py check` treats a package as a **definitive delivery** unless it says `"stage": "review"`. A definitive delivery needs a creative review record bound to the exact master (`creative_review.record`) or a documented exception (`creative_review.exception`: reason, approved_by, at); it never passes as a finished film without one. Lifecycle approval runs this check. An exception is listed in the report as an exception, not a pass, and it cannot excuse a record that exists but is stale or failed.

`brief_check.py check --brief BRIEF --plan PLAN --inventory INVENTORY` compares the plan with the production's own brief and its source evidence: required chapters, requested and confirmed protagonists, included and excluded experiences, media types, footage used where footage exists, dependence on stills, variation within the brief's own tolerance, required places (and whether they are mapped), authentic sound (available, used, claimed) and requested features. No quota is built in. See `references/studio-evolution-interfaces.md` for what Creative Lab owns.

### Factual integrity (`scripts/fact_check.py`)

Captions, dates, places, names and counts are claims. `fact_check.py scan FILE...` reads capture time and GPS from container tags (missing fields stay missing); `fact_check.py check --plan PLAN --inventory INVENTORY` compares each item's `claims` and presentation with that evidence. A contradicted date or place (a distance, not a guess), an unconfirmed person, media presented as an event but captured elsewhere or on another day (unless `illustrative`), non-captured material without an on-screen disclosure, and a "chronological" film that runs backwards fail. A claim with no evidence is reported as unsupported (a warning for a date or place; a failure for a count or text claim that cites none). A place given only by name is reported as unresolved, never matched. Photographs carry no tags that ffprobe reliably reads, so for a still `scan --catalog CATALOG` (or `--project ROOT`) reads its media catalogue record: Photos' capture time and location, or the still's own EXIF that `media_catalog.py discover --source fs` stores in `meta.exif` (never the file time). A still the catalogue lacks falls back to its own EXIF, then to ffprobe; a working copy is read through its original. Each source names its `evidence` basis.

### Production findings turned into checks and recoveries

- **Volume keys at clip boundaries.** If the connector rejects a Volume key at a clip's start or end, the build journals `key-boundary-rejected` and stops with the recipe: `--resume --repair --key-guard-frames 1` (first and last key stay that many frames inside the clip). Natively (Premiere 26.5.3, connector 1.2.0) a key exactly at the clip's start or end is accepted, a negative time is clamped to the start, and only a key past the end is refused, as `Time 2.5s is outside the clip`; `BOUNDARY_WORDS` matches that wording as well as "boundary", "clip edge" and similar.
- **Half-configured audio clips.** A clip whose existing Volume keys are not a subset of the planned curve cannot resume in place. `--resume --repair` now treats it as wrong and places that clip again (only that clip; neighbours are fingerprinted as for any repair).
- **Graphics shorter than their slot.** `media_presence.py preflight` probes a moving source's duration and reports `source-too-short` before assembly, so the tail never exposes the layer below.
- **Split-screen entrances.** `story_review.py qa` reports `panel-entrance-mismatch` and `panel-exit-mismatch` when panels of one composition (same `group`, else overlapping) start or end apart without a background under the gap.
- **Planned versus placed sound cues.** Build reports carry `cue_audit` (every planned audio item that is moved, trimmed, on another track or missing); `media_presence.py cues --plan --clips` does the same for any readback.

## Busy scripting engine (incident 2026-12-19)

**Root cause.** The production project holds about 2,000 clip items and 87 sequences. The connector's
`findProjectItems` walked the whole tree and called `isSequence()` on every item before checking its name. In
ExtendScript that took about 60 s or more per search, longer than the bridge's fixed 60 s deadline (prmcp
`bridge.js`). Every lookup timed out, and each retry queued behind the previous one in Premiere's single scripting
engine. A `refresh_media` call on the way made it worse. Meanwhile the UI was idle, no dialog was open, and the
panel kept answering `get_status`, so Premiere looked dead while it was only busy.
Fixed in prmcp branch `fix/fast-find-project-items`: names are matched first and only hits are typed; the call gets
a 180 s bridge deadline. The JSX fix loads at Premiere's next launch, because the panel `$.evalFile`s its scripts
once.

**Permanent mechanism.**
- `premiere_client.py`:
  - A timed-out engine call writes `~/.splice87/state/premiere-busy.json` (tool, request key, time).
  - While that marker is unresolved (≤ 30 min old), a client sends one read-only `get_project_info` probe (20 s)
    before any other engine call. If the probe answers, the marker is cleared and work proceeds. If not, the call
    is refused (exit 4) without being queued.
  - The identical request that timed out is never resent while its marker stands.
  - Any engine answer clears the marker. `get_status` (panel only) is never gated.
  - Tools known to block the engine for minutes (`refresh_media`) get a 900 s default deadline.
- `premiere_recover.py`: bounded diagnosis and recovery, every probe ≤ 60 s:
  1. process CPU and resident size;
  2. the outstanding request;
  3. panel `get_status`;
  4. engine probe, repeated `--attempts` times, `--step` s apart (never the failed request).
  Its verdicts are healthy, processing (high CPU: wait) or stuck (idle CPU). When stuck, it prints the exact manual
  steps: the panel's Reconnect button first; then Quit, pressing Save at the save prompt and never Locate in Link
  Media. `--after-restart` verifies panel, engine and the production project after a relaunch.
- Never: kill or signal Premiere, quit it from a script, or resend a mutation that timed out without reading the
  timeline back.
