# Shared audiovisual timeline

One list of timed events that every picture and sound tool in SPLICE87 can write into and read from, so a graphic
hit, a cut, a beat and a designed sound are planned against the same clock. Module: `scripts/av_timeline.py`
(standard library; ffmpeg only for `verify`).

## Format

```json
{"version": 1, "fps": 30, "duration": 11.5,
 "events": [
  {"t": 0.0,  "kind": "graphic-in", "id": "grid",    "source": "web:kinetic-swiss"},
  {"t": 3.84, "kind": "cut",        "id": "field-2", "source": "web:kinetic-swiss", "label": "hard-cut colour field"},
  {"t": 4.0,  "kind": "beat",       "id": "b9",      "source": "music:track.music.json", "accent": true},
  {"t": 6.2,  "kind": "dialogue",   "id": "d1",      "source": "dialogue:dia.json", "t1": 8.9}
 ]}
```

| Field | Meaning |
|---|---|
| `t` | timeline seconds (>= 0) |
| `kind` | `visual-hit`, `beat`, `graphic-in`, `graphic-out`, `cut`, `transition`, `dialogue`, `silence`, `sfx`, `music-cue` |
| `id` | unique in the timeline |
| `source` | where it came from: `web:<page>`, `kit:<file>`, `joins:<file>`, `music:<file>`, `plan:<file>`, `dialogue:<file>` |
| `t1` | end of a region (dialogue, silence, music sections) |
| `strength` | `strong`, `normal`, `weak` (a weak hit is felt, not heard) |
| `accent` | a beat worth a cue (bars; phrases are `strong`) |
| `protect` | a designed cue may sit over dialogue, ducking 6 dB under the voice |
| `cue`, `transition`, `label`, `data` | a synth category for `sfx`, a transition name, free text, the source's own fields |
| `from` | added by `merge`: every source that reported this same event |

`av_timeline.py validate TL.json` checks it.

## Into the timeline

| Source | How it maps |
|---|---|
| Web pages (`window.EV`, `web_render.py events`) | `kind` kept; aliases (`in`, `exit`, `impact`, ...) mapped; unknown types become `sfx` with `cue` set to the type |
| Motion kit `cues.json` | reveal-start and draw-start → `graphic-in`; exit → `graphic-out`; land, marker → `visual-hit`; draw-end and camera moves → weak `visual-hit` |
| `transition_select.py plan` | a cut → `cut`; anything else → `transition` with its name and audio hint |
| `music_analysis.py` `.music.json` | every beat → `beat` (bars `accent`, phrases `strong`); sections → `music-cue` regions |
| `sound_plan.py` plan | its typed events (cut, title-in/out, impact, reveal, transition) and each placed cue at its onset (`sfx`, `silence`) |
| Dialogue regions | `dialogue` regions |

`av_timeline.py merge [type:]FILE ...` combines them sorted. A point event of the same kind from two different
sources within `--dedupe-ms` (10 ms) is one event, and its `from` lists both; `sfx` fold only with the same `cue` and
transitions only with the same `transition`. Overlapping or touching regions (dialogue, silence, music-cue) become
their union (earliest `t`, latest `t1`), so no speech is lost. Clashing ids are prefixed with their source.

## Out of the timeline

`av_timeline.py to-cues TL.json --palette paper` proposes a `sound_plan` plan; each cue is anchored to its timeline
event and says why:

- `graphic-in` → a designed in-sound only when the palette maps one (paper and digital-minimal: a tap); silent: none.
- `visual-hit` → an impact in sync; weak hits get nothing; a hit within one frame of a beat is marked `hits-beat`
  with that beat's time, so `sound_plan.py check` holds the cue to the beat.
- `beat` → only accented beats, a quiet tick that hits the beat; plain beats are information, not cues.
- `transition` → air leading 6 frames, only for whip, speed-ramp and camera-motion joins (the same rule as
  `sound_plan.py from-events`); other joins are carried by the cut.
- `silence` → a deliberate silence; `sfx` → its synth category, or left for a library or location sound by hand.
- Same-purpose cues closer than `sound_plan` spacing are left out with the reason (the earlier one stays).
- Dialogue blocks designed cues unless the event says `protect: true` (the cue then ducks 6 dB); voices and
  reactions are never synthesized.

The plan then goes through `sound_plan.py check` and `render` like any other. `export --to ev|sound-events|markers|
dialogue` writes the timeline back out for pages, `sound_plan --events`, Premiere markers or dialogue regions.

## Verify placement

Verify stems only: the designed-sound stem `sound_plan.py render` writes, never the full mix, where a music or
speech transient would pass for the cue.

`av_timeline.py verify --planned PLAN_OR_TL.json --actual stem.wav --tolerance-ms 20` decodes the rendered audio,
finds onsets (2 ms energy envelope, a 12 dB rise over the previous 20 ms, refined to the sample) and reports each
planned sound's error. From a plan the planned sounds are its placed designed cues; from a timeline, the `--kinds`
(default `sfx`). When more than one onset lies within `--window-ms` (150 ms) of a planned sound the match is
reported as ambiguous and that sound fails. Exit 0 when all are found, unambiguous, within the tolerance. Sharp attacks measure to about a millisecond; a slow
swell or a sound under a loud bed can be missed or read late, so the report is evidence for the ear, not a verdict.

## Picture ahead of sound (visual lead)

Picture keyed exactly on its sound reads as late at full speed. In a sound-first passage (music, a designed stem),
`av_timeline.py lead TL.json --frames 2` returns, for each sound anchor (every `sfx`, accented or strong `beat`, the
start of each `music-cue`), the frame its visual hit should land on: 2 to 3 frames before the sound, rounded down so
the lead is never less than asked. Key the kit's land times or the edit on those frames.

`av_timeline.py lead-check TL.json` pairs each `visual-hit` with the nearest sound anchor within 150 ms and reports it
`in-sync` (leads 2-3 frames), `late` (less, or after the sound), `early` (more) or `unpaired`; exit 1 when any is late
or early. Dialogue lip sync is exact and is not led.

Gesture sounds are planned from the picture side: `sound_plan.py gesture GESTURES.json` turns moves into a whoosh whose
loudest point (54 % in) sits on the visual speed peak, with `prepare`, `cross` and `release` markers, and a separate
impact only where the motion visibly stops; tails are shortened to clear the next sound and a title leaves 80 ms
before its own impact (`sound_plan.py check` refuses a tail that overruns and a whoosh that peaks on an impact frame).
