# Audio-aware editing and intelligent mixing

This file covers how sound decisions are made during the cut and checked before delivery. `sound-design.md` covers the sound world and roles, `sound-mixing.md` covers processing, levels and mastering, and `sound-and-music.md` covers music. Every number here is a starting value to measure against. None of them is a preset.

## 1. Honesty rules (read first)

No agent can hear. Every report keeps three kinds of statement apart:

| Kind | Example | How to write it |
|---|---|---|
| **Verified measurement** | "M max −14.2 LUFS at 1:12.4, +6.8 LU over the preceding 4 s" | the number, the tool and the time |
| **Inferred perception** | "probably reads as harsh: 2–5 kHz share +4 dB over its context" | mark it *inferred* and give the measurement it rests on |
| **Needs a human ear** | "is the stairs hit at 2:34 too much?" | a question for the director, with its timecode |

Never write "sounds", "I heard" or "listening confirms". A mix is "measured, not heard" until the director has listened.

## 2. Audio intelligence before editing

Profile sources and music once, then reuse the profiles:

```bash
python3 -I "$SKILL_DIR/scripts/audio_profile.py" "<project>/01 - Footage" <music files> --project <project>
python3 -I "$SKILL_DIR/scripts/audio_profile.py" --show FILE --project <project>
```

- Profiles are cached in `<project>/.film-editor/audio-profiles/`, keyed by path, size and mtime, so unchanged files are never measured again (`--force` re-measures). There is an `_index.json` with one line per file. A 5 s clip takes about 0.15 s and a 4 min track about 4 s.
- Each profile holds loudness (integrated, LRA, true peak, plus 1 s short-term, momentary-max, sample-peak and true-peak series), crest, noise floor, band shares (low, low-mid, presence 2–5 kHz, air) and L/R phase. It also holds ranges: quiet and energetic passages, possible wind (gusty or decorrelated low end), possible rumble (steady low end, never in music), clipping and overs, harsh bands, timbre or instrumentation shifts (band balance moving ≥ 4 dB between 4 s blocks), and the `audio_qa` problem list. Music also gets tempo, beat grid, bars, phrases and loudness sections from `music_analysis.py`. Meter and downbeat are assumed, so confirm them by ear.
- Use the profiles to choose takes and beds (quiet, steady stretches with a low floor, no wind), music entry and exit points (phrases, quiet passages, timbre shifts), and the corrective processing each source needs (`sound-mixing.md` §2).

## 3. The focus map

Before mixing a passage, name its **principal focus** in the foreground map (`foreground-vNN.json`, `sound-design.md` §1). It is one of:

| Focus | The other layers… |
|---|---|
| **Music** | ambience a little under, a texture rather than a bed; location sound only where it accents; no competing SFX |
| **Personal moment** (voice, laughter, a reaction) | music receded 12–18 dB under speech, or absent; the bed 10–18 dB under the voice; nothing new enters in the voice band |
| **Atmosphere** (the place) | music absent or a distant tail; the bed itself is the subject, continuous across cuts |
| **Meaningful physical sound** (steps, a door, the métro) | room for its transient: music dips or rests on a phrase end; bed steady |
| **Designed SFX** | below the ambience peaks unless it is a deliberate accent; one at a time |
| **Deliberate quiet** | room tone, never digital zero; the next entry is designed (§5) |

Judge the **combined** mix at each moment: whether the focus leads and whether the passage still sits in its surroundings. Track levels on their own do not answer that. The focus changes at story beats, not at every cut.

## 4. Audio-aware editorial decisions

Before inserting, moving or changing any sound, measure the context (`audio_qa.py FILE --start A --end B`, §6) and answer:

- **Music entry and exit:** on a phrase or bar boundary from the profile, never just at the visual cut. Is the incoming passage much louder or brighter than the one it replaces? If the passage reads +4 LU or more against its context, enter earlier and lower, take a quieter phrase, or ramp it.
- **Crossfade length:** set it from the material (§5 table), not from a default.
- **Ambience overlaps:** the next place is heard early (J) or the old place trails (L). The noise floor stays continuous unless the place changes on purpose.
- **Is an SFX needed?** Only with a job (`sound-design.md` §5). If one is needed, set its level against the bed and focus around it: transient ≤ about 24 dB over the surrounding RMS, and below the ambience peaks unless it is an accent.
- **Receding under conversation:** start 0.3–0.6 s before the voice, recover over 0.5–1.5 s, return on a phrase. With stems, `--stems` checks the voice-band margin (§7).
- **Combined energy:** music, ambience, location sound and SFX building up together. Watch short-term rising over a whole passage and low-mid build-up, and remove a layer rather than lowering everything.
- **When silence helps:** before a reveal, after a peak, at a time jump. Quiet means room tone or a decaying tail, never digital zero (the gate flags that).

- **The camera's own sound is the memory.** Explore it before choosing music: transcripts (`transcribe.py`) and sound events (`media_catalog.py sound`) say where people speak, laugh, call out or sing, and where the place itself is heard. Each placed clip records what happened to its camera sound (`source_audio`: included, ducked, suppressed, replaced or removed, with a reason for the last three; the independent backends keep camera sound unless a decision says otherwise). `archive_coverage.py sound CATALOG --project ROOT --plan|--production ...` audits every placed clip: meaningful sound that is silent without a recorded reason fails, and a range that was never analysed is reported unknown, never quiet. When the director asks for the real sound (`intent.py add --kind sound --hard`), the cut must carry it. Never generate, imitate or "restore" a voice or a memory that is not in the recording.

**An audio transition is designed, not placed at the visual cut.**

## 5. Transition engineering

Inspect both sides first: loudness difference, noise floor, frequency balance, phrasing, acoustic environment, transient density and stereo width. The passage report from `--start/--end` puts these side by side (before, passage, after). Then choose:

| Situation (measure first) | Technique | Typical length, curve |
|---|---|---|
| Two unrelated sources, similar level (< 3 LU apart) | equal-power (Constant Power) crossfade | 0.5–2 s beds; 10–40 ms for a hard cut that only needs de-clicking |
| Correlated material (two parts of one recording, the same bed, a music splice on the same take) | linear or −6 dB crossfade (equal-power bumps about +3 dB in the middle) | 20–200 ms at a music splice just before a transient; 0.3–1 s on a bed |
| A new place, story continuing | J-cut: the incoming bed 0.3–1 s early (1–3 s for a scene bridge), 6–10 dB under until the cut | gradual ramp, eased |
| The old place still matters emotionally | L-cut: the outgoing sound trails under the new picture, then fades | 0.5–3 s fade-out |
| Level step ≥ 4 LU across the join | gradual gain automation on the louder side, or a quieter phrase | 1–4 s ramp (in dB, eased), ends on a phrase |
| Noise-floor step ≥ 10 dB between beds | ambience bridge: extend the steadier bed under both, or room tone from the same source | the overlap covers the cut by ≥ 1 s |
| Music section change | phrase transition: cut or crossfade at a bar line, onset ±80 ms (`music_measure` method) | at a downbeat; 20–60 ms fade at the splice |
| Peak → reveal, or a time jump | deliberate silence (room tone), then a designed entry | 0.3–1.5 s of quiet; the entry is not a hard hit unless designed |
| Incoming material much brighter (presence or air +3 dB) | selective EQ automation: a 2–5 kHz or shelf cut that relaxes over the first seconds | −2 to −4 dB, 1–3 s release |
| Clip ends abruptly (gate: "abrupt cut-off") | a short fade-out, or extend into a handle and crossfade | 10–40 ms minimum |
| A music cue enters after natural sound or silence | never cold on its accent: bring in the cue's own preceding bars from far below (about −25 dB), rising to a few dB under the accent | 2–6 s, eased; an entry flagged over the +4 LU limit is a defect to fix, not a note for the director |

Never use the same duration and curve everywhere. If two adjacent transitions in a passage end up identical, check that the material calls for it.

## 6. The loop: analyse → decide → construct → measure → correct → verify

For every sound decision of consequence (a music entry, a transition, an SFX, a recession):

1. **Analyse** the sources (cached profiles, §2) and the passage in its current context.
2. **Decide** the focus and the technique (§3–5). Write one line of reason in the sound or music plan.
3. **Construct** it in the plan or XML, or in Premiere (`sound-mixing.md` §6).
4. **Measure the affected passage in context** with a short local render rather than a full intermediate master. Render the reference mixdown for a window with `mix_render.py`, or export just that range, then run:
   `audio_qa.py PASSAGE_OR_MIX --start A --end B [--context 8] [--stems DIR] --out <project>/.film-editor/qa/audio/`
   It analyses the passage plus 8 s either side (at least 9 s before a moment is needed for the short-term check) and reports only the passage. Times stay on the file's timeline. The report includes a before / passage / after table (loudness, M max, S max, true peak, floor, crest and bands) with the deltas.
5. **Correct** what the numbers contradict in the decision: a rise larger than designed, a floor step, a masked voice, an overlong ramp.
6. **Verify** with a re-measure, and log the before and after numbers next to the decision.

## 7. Safety envelope and local thresholds

| | Value |
|---|---|
| Reference | the director's approved reference mix, recorded in `~/.splice87/sonic-profile.md` (integrated loudness, LRA, true peak, limiter or not) |
| YouTube | target −16.5, accepted **−17 to −16** LUFS |
| Instagram Reel | target −16, accepted **−17 to −15** LUFS |
| True peak (final) | **≤ −2 dBTP** |
| Mixing headroom | the mix bus peaks around −6 to −3 dBFS before the final gain; no unnecessary limiting or compression (safety limiter only, `sound-mixing.md` §5) |
| LRA | about 6–13 LU for a travel film. An LRA near the top of that range in an approved reference is not a fault |

**Local loudness monitoring.** This is diagnostic, not automatic compression, and designed dynamics stay allowed. `audio_qa.py` compares each moment with its own recent past:

- momentary loudness held for 0.3 s against the median momentary of the preceding 4 s (excluding the last 0.5 s);
- short-term (3 s) against the median short-term of the 3 s before it;
- **notice** at a rise of ≥ 3 LU (low severity): check that it is designed;
- **investigate** at ≥ 6 LU (medium): justify it in the plan or correct it.

Each rise carries a likely cause from the bands: transient event, low-end entry, 2–5 kHz content, top-end entry, low-mid build-up, or a broadband level step. It also gives the level against the integrated loudness, because a +7 LU rise that stays 10 LU under the programme is less urgent than one that ends above it. Calibration: on a 5 min travel-film YouTube export (−17.1 LUFS) the tool reported 21 rises (13 investigate, 8 notice). Most were designed music entries, which is expected. The list is for checking, not for flattening.

## 8. The pre-delivery audio gate

Run on the reference mixdown during mixing and on every export before delivery:

```bash
python3 -I "$SKILL_DIR/scripts/audio_qa.py" EXPORT --platform youtube|reel --out <project>/.film-editor/qa/audio/ [--stems DIR]
```

Each finding is timestamped and has a severity, a likely cause, a recommended correction and a class:

| Check | Kind (in the report) | Class |
|---|---|---|
| true peak over the limit, clipping, near full scale | `true peak over limit`, `clipping`, `near full scale` | technical |
| unexpected loudness jumps | `local loudness rise` (notice / investigate), `abrupt rise`, `abrupt drop`, `loudness spike` | judgement |
| loud SFX, uncomfortable transients | `transient spike vs context` (≥ 24 dB over the surrounding RMS; ≥ 30 medium) | judgement |
| noise-floor steps | `noise-floor step` (≥ 10 dB; medium when loudness stays steady: the bed broke) | judgement |
| harshness | `presence build-up`, `top-end build-up` | judgement |
| masking between layers | `masking (voice band)`: with `--stems`, DIA/LOC voice band (300–3400 Hz) leads the rest by < 6 dB for ≥ 1 s | judgement |
| excessive processing | `dense / over-compressed`, low PLR, narrow LRA | judgement |
| phase cancellation | `negative phase correlation`, `mono fold-down loss` | technical |
| accidental silence | `digital silence` (digital zero ≥ 0.2 s), `near-digital silence` | technical / judgement |
| discontinuous fades | `abrupt cut-off (no fade-out?)` (≥ 24 dB fall within 40 ms that stays down), `hard entry (no fade-in?)` | technical / judgement |

- **Technical** findings are straightforward defects: correct them automatically at the source (add a fade at the clip edge, fill a digital gap with room tone, Fill Left with Right on a phasey bed, lower a clipping event), then re-measure.
- **Judgement** findings need a decision: correct them, or mark them `designed` with a one-line reason in the QA notes (for example "2:34 stairs hit, designed"). Put the ambiguous ones to the director with timecodes.
- Delivery also needs `verify_export.py` PASS, a matched-loudness A/B against the previous version (`sound-mixing.md` §7), an independent audio review and, finally, the director's ears.

## 9. Learning from the director's listening feedback

When the director calls a passage painful, distracting, too loud, too quiet, choppy, harsh or unnatural (or good):

1. Find the passage's time in the file they watched, and ask if it is unclear.
2. Record it with its measurements and context:
   `audio_qa.py feedback FILE --start A --end B --note "their exact words" --version "<version label>" --project <root>`
   This appends one JSON line to `~/.splice87/listening-feedback.jsonl`. The line holds their words, auto-detected categories, the file key, the passage, the before and after context, deltas (loudness, M max, S max, true peak, floor, crest, transient, bands) and the flags inside the passage. Its `interpretation` field starts empty.
3. Compare the passage with its surroundings and fill in `interpretation` with the relationship you infer: for example, "+5.8 LU momentary over a quiet bed, presence +3 dB: a bright music entry after a quiet scene." Edit that one line; never rewrite other entries.
4. When a relationship repeats (two or more entries pointing the same way) or the director states it as a rule, add or adjust a line in `~/.splice87/sonic-profile.md` with the dates and entries it rests on. Then apply it as a personal threshold (for example, "music entries after quiet scenes ≤ +4 LU momentary"). The sonic profile overrides generic streaming targets wherever they disagree.
5. Feedback is about the director's taste. Note the project, but do not treat one film's choice as universal until it repeats.

Read `sonic-profile.md` at the start of any sound work.
