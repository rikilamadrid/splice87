# Subject, framing and action

Techniques for films about a person (a child's year, a friend's trip, a team's season): making sure the right person is on screen in the seconds a cut uses, keeping them in frame when a shot is reframed, finding the moments that matter from sound, and building action montages, cutaways and compositions around them. Validated in two personal productions; the generic tools and lessons are here, the productions' data is not.

Everything here runs locally. Detections, sound events and attribute answers are numbers and short JSON; frames and crops stay under `<project root>/.film-editor/` and follow the per-project, per-environment viewing permission in `editing/state.md`. Refer to people by role (protagonist **P**, sibling **S**, adult, other child), never by name, in every file these tools write.

## 1. Who is on screen: judge the used window, never the poster

A clip catalogued as "the protagonist" from one poster frame can show someone else in the seconds the cut actually uses. In one production a delivered work-in-progress had 13 of about 150 windows showing only the sibling, including a clip the catalogue called "primary".

Judge identity **per used window**, from evidence spread over that window:

1. Windows: the `src_in`–`src_out` of every shot in the plan (`edit_build.py` writes them), as `CLIP<TAB>PATH<TAB>T0<TAB>T1` lines.
2. Faces: `scripts/vision_dense.swift` (Apple Vision, on-device, macOS) gives timed face and person boxes; `frame_track.py --detect` compiles and caches it.
3. Attributes (the endpoint and the model id the server reports are recorded per production, see `references/backends.md`): `python3 scripts/vlm_client.py attrs WINDOWS.tsv DETECTIONS.jsonl OUT.jsonl` crops head-and-shoulders at full resolution around the largest faces (up to three per window, spread in time) and asks a local VLM simple **attribute** questions: child or adult, boy or girl, age estimate, glasses, hair.
4. Verdicts: `python3 scripts/subject_qa.py verdicts OUT.jsonl --profile PROFILE.json --corrections CORR.jsonl` compares each answer with a role profile (for example protagonist: child, boy, 6–8, glasses; sibling: child, girl, 3–5) and labels the window:

| Verdict | Meaning | Use |
|---|---|---|
| `P-strong` | two or more protagonist matches, no sibling | use freely |
| `P-likely` | one weaker protagonist match | use; prefer a stronger window for key moments |
| `P+S` | both children | fine for shared moments; not for a "his moment" beat |
| `S-only` | the sibling without the protagonist | wrong subject: replace or move the window |
| `adults` | adults only | context only, unless the shot is meant for them |
| `no-face`, `unclear` | nothing decisive (wide, from behind, blurred) | unverified: use sparingly and say so |

**What does not work, measured:** asking a VLM "is this the protagonist?" (a 7B model said yes in 13 of 20 unrelated clips and 16 of 30 sibling-focused ones) and nearest-neighbour matching of generic image embeddings or Vision feature prints on face crops (61 % leave-one-clip-out, far below what identity needs). Do not ship either as an identity screen. Attribute questions, by contrast, agreed with the director's corrections. Never run face recognition against named people.

## 2. The director's corrections are authoritative

When the director says who is in a window, record it: `subject_qa.py correct CORR.jsonl --clip ID --window T0 T1 --verdict P-strong --note "..."`. Corrections are appended to a log, applied after the rules, reported with `source: director` and the verdict the rules would have given, and protected: a later rule run never changes them, and a second correction is refused unless it is passed with `--supersede` on the director's word. Keep the log in the project (`<project root>/.film-editor/subject/corrections.jsonl`), never in a harness's memory. A role decision for a whole clip (a protected "set role" basis) works the same way with no window.

## 3. Subject-relevance QA for a whole cut

Before a review export and before delivery, run `subject_qa.py qa PLAN.json ATTRS.jsonl --profile PROFILE.json --corrections CORR.jsonl`. It prints the verdict counts for the cut and **fails** (exit 1) on any shot meant for the protagonist whose window is `S-only` or `adults`. Mark shots that are deliberately about someone else in the plan (`"subject": "any"` or `"adults-ok"`). It warns when more than a quarter of the shots are unverified. Report the counts to the director with the failing shots' times; the fix is a different window or clip, not a different label.

## 4. Whole-shot visibility

A crop that holds the subject at the poster frame can lose them a second later. `scripts/frame_track.py` measures **coverage** over the whole used window: the share of sampled frames (5 per second by default) with the subject inside the crop.

- When the subject fits in the visible band, the whole person box must be inside.
- When the subject is taller than the band (most portrait-to-16:9 crops of close shots), the **upper body** (the top 45 % of the person box: head and torso) must be inside instead.
- Coverage ≥ 0.9 is `ok`; 0.8–0.9 is `low` (look at it); below 0.8 the shot is `recompose`: do not crop the subject out; switch it to a full-frame (fit) or paper composition, or choose another window. In one production 16 of 46 portrait-in-landscape crops were converted this way.
- No detection in the window means framing is unverified, not fine.

## 5. Subject-aware reframing with eased motion

For a one-dimensional crop (a portrait source filling a landscape frame moves vertically; a landscape source filling a portrait frame moves horizontally), `frame_track.py PLAN.json OUT.json --detect` (or `--detections` from any detector) follows the subject and proposes framing:

- tracking starts from a seed (`--seeds`, for example where attribute evidence placed the protagonist) or the most prominent person, and links boxes frame to frame; a frame where the subject is not found is left unverified instead of reusing a stale box;
- the target includes people close to the subject (the action) with a little headroom;
- **leading gaps hold the first detection**: falling back to the centre before the first detection made an artificial whip;
- about 1 s of smoothing, a speed limit of 0.35 visible widths per second, and at most **four keyframes**; a move under 40 px becomes one static position;
- keys stay **24 px inside the crop limit** (`--key-margin`): two keys a couple of pixels apart next to the limit produced black top rows mid-shot after Premiere's ease, because bezier interpolation overshoots between them;
- landscape **bands** in a stack get an **asymmetric** top/bottom crop (for example 12 % top and 56 % bottom) plus a compensating position, where a symmetric centre crop would cut the subject out.

Apply in Premiere natively (see `references/premiere.md`, "Positions, keyframes and crops"): `set_clip_transform` with `time` at each key, then `set_keyframe_interpolation` `ease`, then read back with `get_keyframes`/`get_clip_transform`. Check the render with `render_match.py --track OUT.json`.

## 6. Finding moments from sound

The best moments in recordings of games, parties and performances often happen late in a clip (a basket 23 s into a 30 s recording), where poster triage never looks. `scripts/sound_events.swift` (Apple SoundAnalysis, on-device, macOS) writes a sound timeline; `scripts/action_events.py MEDIA.json OUT.json --analyse` (or `--events` from another classifier) finds:

- **cheer events**: peaks of cheering + applause + crowd + shout + clapping above 0.6. The event time is the **onset** of the rise, roughly when the ball goes in, and the window is **onset − 3.0 s to onset + 1.6 s**: the attempt, the make and the first reaction;
- **laughter** peaks (humour moments), window onset − 1.5 s to + 2.5 s;
- optional motion energy per window (`--motion`) to rank busy windows.

These are candidates. Verify the picture before cutting on them: a cheer onset with a shot in frame is the practical make signal; a VLM asked for "scoring yes/no" on three frames around the onset was conservative, while sport type and "a child shooting" were reliable.

## 7. Sports and action montages

What worked in production, as a starting point rather than a formula:

- an **accelerating run** of makes, about 2.2 s per shot down to 1.3 s (`action_events.py --draft-run N` drafts it for `edit_build.py`, with each make landing 60 % into its shot);
- a **triptych** where three makes land in unison, then back to full frame;
- a **breathing** final make, held longer (about 2.8 s) with its reaction;
- the **natural cheer lifted** (+6 dB) under a **music dip** (−6 dB), so the room answers the make;
- a **natural-sound intro** (the gym, the whistle) before the cue enters;
- the **peak cap per shot** (`edit_build.py`) applied after any lift, then true peak checked in the export.

Keep the run short; one run per film is usually enough. The montage serves the person, not the sport.

## 8. Eyelines, cutaways and reaction shots

To find a shot that answers another (what the child is looking at, who is cheering, the trophy he is holding), search the **same event** first: clips within a short time window of the shot (the same date and roughly the same hour), then ask focused questions per frame with `vlm_client.py scan MEDIA T0 T1 STEP --question '... answer ONLY JSON ...'`, for example looking direction (left, right, camera), "trophy visible / held up", "people cheering". In production this found a coherent chain (shoulders → trophy → smile) whose answers stayed consistent across frames in two clips.

Present every such match as **"VLM-supported, director to confirm"**, with the clip and time, never as fact. Match eyelines by direction (a look to frame left is answered by a subject placed or moving to frame right), keep the cutaway short, and return to the subject.

## 9. Diptychs and triptychs

`edit_build.py` stacks build paper diptychs and triptychs: each tile is a clip on its own video track, scaled with `fit_h` (a fraction of the frame height) and placed at `x`, `y`; `delay` staggers a tile's reveal. Keep **one audible tile** (the script warns otherwise). Crop non-9:16 tiles left and right natively to a common width. Premiere's XML import shifts a delayed tile's source in-point by the delay to keep sync, so plan the visual rhythm with that in mind. Reveal tiles on phrases, hold the composition long enough to read, and leave it for a full-frame shot.

## 10. Natural sound and sound bridges

Let real sound carry the transitions around these moments: an **L-cut** keeps a shot's sound under the following card or shot; a **J-cut** (`a_lead` in `edit_build.py`) starts the next shot's sound early; a **delayed picture** (`v_delay`) holds the image back while its sound leads. Lift a natural reaction and dip the music around it, rather than raising everything. Details and measurement: `references/sound-design.md` and `references/audio-aware-editing.md`.

## 11. Local VLM: optional, shared politely

`vlm_client.py` needs an OpenAI-compatible llama.cpp `llama-server` on 127.0.0.1 with a vision model (validated: Qwen2.5-VL-7B Q4_K_M with its mmproj, about 5 GB; about 27 s per multi-frame item on an Apple-silicon laptop). Ask the director before installing llama.cpp or downloading weights; keep weights in `$FILM_EDITOR_HOME/models` and point the server at them explicitly so no second copy lands in another cache. Without a server the tools say so and everything else in this file still works.

A server may be shared with another session or production. The client is polite by default: it sends only when `/slots` shows no slot processing, **waits** while the server is unreachable or restarting, retries with backoff, and writes failures as errors that are retried on the next run, never cached as done (a server restart once turned 110 requests into cached failures). Use `--owned` only for a server this session started. Never stop, restart or reconfigure a server you did not start.

## 12. Operational lessons

- **Kill only what you started.** Never `pkill -f` or `pgrep -f` by pattern when other productions run the same tools: a pattern matched a sibling production's identical tool name, and a `pgrep -f` wait loop matched its own shell. Write a pid file for every background pipeline and wait on or stop that pid only, after checking it (`ps -p PID`, `lsof -p PID` for its working directory).
- **SQLite in WAL mode.** Copying only the `.sqlite` file of a catalogue in WAL mode loses the most recent rows (a scratch copy lacked durations and produced a false bug). Use `sqlite3 SRC ".backup DST"` or open the original read-only (`file:...?mode=ro`).
- **Sample once per clip.** `scripts/frame_sample.py` decodes each clip once on a time grid (2,041 frames from 158 clips in one pass each), instead of one seek per frame.
