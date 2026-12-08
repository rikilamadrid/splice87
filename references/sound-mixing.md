# Mixing, mastering and audio QA

Engineering for the sound world designed in `references/sound-design.md`. Numbers are starting values, not rules. Comfort beats numbers.

Audio-aware editing (cached source profiles, the focus map, transition engineering, local loudness monitoring, the measure-in-context loop, the pre-delivery gate and learning from the director's listening feedback) is in `references/audio-aware-editing.md`. Read `~/.splice87/sonic-profile.md` before any mix.

**Honesty rule.** None of us can listen. `audio_qa.py`, ebur128 and spectra describe a file; they do not hear it. Report measurements as measurements, mark perceptual claims as *inferred*, and ask the director to listen on headphones, speakers and a phone.

## 1. The sound identity

Unless `~/.splice87/sonic-profile.md` says otherwise, aim for **warm, soft, spacious and dynamic** sound: a beautifully produced independent travel documentary, not an aggressively mastered social media advertisement; a quieter, tasteful, emotionally engaging film.

- No loudness spikes, piercing brightness, harsh transients, aggressive effects, loud ambience, distorted sources, scene-to-scene jumps, over-compressed music, rumble, wind or layer build-up.
- Watch the 2–5 kHz region (harshness) and the top end (sibilance, hiss) per source, not with one blanket EQ.
- Keep quiet moments, silence and contrast. Do not confuse energy with loudness.
- Do not over-process. Noise reduction that makes a voice watery, EQ that makes a scene muddy, or compression that makes it lifeless is worse than the original problem.

## 2. Corrective processing per source

Process **local extracts** of each source (never the originals in the footage folder), full length so handles remain, under `<project>/.film-editor/audio-vNN/`. Record every choice per source in `processing-vNN.json` (source, problem, filter chain, reason). Typical ffmpeg tools, all present in the installed ffmpeg 8.1:

| Problem | Starting chain | Notes |
|---|---|---|
| Rumble, handling, wind thump | `highpass=f=70` (voices 80–100, ambience 40–70) | Higher only for wind; keep the body of a voice |
| Steady hiss or noise floor | `afftdn=nr=6:nf=-50` | 6–10 dB at most; more sounds watery |
| Clicks, crackle | `adeclick` | Check that transients survive |
| Clipped peaks in a source | `adeclip` | Cannot restore badly clipped audio; prefer another take or keep it low |
| Harsh 2–5 kHz | `equalizer=f=3500:t=q:w=1.4:g=-3` or `adynamicequalizer` (cuts only when the band is loud) | Per source, by measurement; −2 to −4 dB |
| Sibilance | `deesser` | Voices only |
| Spiky transients (cutlery, doors, claps) | clip-gain keyframes on the event, or a gentle `acompressor` (ratio 2–3, fast attack) on that source | Fix the event, not the whole bus |
| Noise-floor jumps between clips | bed continuity (sound-design §3) and room tone, not a gate | Gates chop ambience |

Speech-to-text and cloud processing are not allowed for personal audio: everything stays local.

## 3. Levels and automation

Starting values for a film mastered near −16 LUFS (shift with the target). They are where to start measuring, not presets: the focus map (`audio-aware-editing.md` §3) decides who leads, and the combined mix is judged in context.

- Voices and personal moments: short-term about −18 to −15 LUFS.
- Continuous ambience under voices: 10–18 dB below them; alone, about −26 to −20.
- Music: leads in montages at about −17 to −14 short-term; under location moments 8–12 dB down; under speech 12–18 dB down; absent where the place or the people lead.
- SFX: below the ambience peaks, except a designed accent.

Automation is gentle curves, never mechanical ducking: start a recession 0.3–0.6 s before the featured sound, recover over 0.5–1.5 s, and re-enter music on a phrase boundary. Use clip gain first, keyframes second, track level last.

## 4. Dynamic range

- Integrated LRA of about 6–12 LU suits a short travel film; much lower sounds flat, much higher loses quiet passages on a phone.
- Window crest factor: music that stays below about 8 dB while loud reads as over-compressed (`audio_qa.py` flags it).
- No master bus compression beyond 1–2 dB of gain reduction, no pumping, no maximising.

## 5. Mastering targets and the final step

| Deliverable | Integrated | Accepted | True peak |
|---|---|---|---|
| YouTube | **−16.5 LUFS** | −17 to −16 | **≤ −2 dBTP** |
| Instagram Reel | **−16 LUFS** | −17 to −15 | **≤ −2 dBTP** |

The reference is the director's approved reference mix, recorded in `~/.splice87/sonic-profile.md` (integrated loudness, LRA, true peak, limiter or not). Platforms turn loud masters down, so extra loudness buys nothing and costs dynamics. YouTube's playback reference (about −14) is widely reported but not published; these masters play a little quieter there, which suits the identity in §1. Keep mixing headroom: the mix peaks around −6 to −3 dBFS before the final gain. Check mono compatibility (`audio_qa.py` reports mono fold-down loss).

**Loudness is the last step and it is a gain change.** Aim the mix itself at the target, so that this step is small. This replaces the earlier practice of pushing gain through a limiter at 0.84.

1. Measure the Premiere master: `audio_qa.py MASTER --platform youtube|reel --out <project>/.film-editor/qa/audio/`.
2. Gain = target − integrated. If true peak + gain ≤ −2.5 dBTP (0.5 dB margin for AAC), apply gain only while remuxing (video stream copied):
   `ffmpeg -i MASTER -map 0:v -map 0:a -c:v copy -af "volume=<G>dB" -c:a aac -b:a 320k -ar 48000 FINAL.mp4`
3. If it would exceed, fix the peaks in the mix first (the problem list gives their times). Only when a few isolated overs of about 1 dB remain, add a **safety** true-peak limiter on 4× oversampled audio:
   `-af "aresample=192000,volume=<G>dB,alimiter=limit=0.708:attack=1:release=60:level=disabled,aresample=48000"`
   It must barely touch: if integrated loudness moves by more than 0.2 LU, or the problem list shows more than a handful of limited windows, go back to the mix.
4. Re-measure the final file with `verify_export.py` and `audio_qa.py`. Never overwrite an export.

### Finishing loudness natively (export, measure, offset, re-export)

When the mix lives in Premiere, the last step is gain only and is done there (`scripts/native_finish.py`,
`premiere.md` §6b): export the sequence, measure the file with ffmpeg `ebur128` (integrated loudness, loudness
range, true peak), apply **one** dB offset to every audio track's volume (relative to each track's current value,
so the balance is untouched), re-export and measure again; repeat until within tolerance (a few rounds at most).
The numbers reported are the delivered file's. If the offset would push true peak above the ceiling, reduce the
offset and report the shortfall instead of adding a limiter. A per-clip Hard Limiter placed at build time
(Maximum Amplitude is normalised: 1.0 = 0 dB, linear in dB to 0 = −100 dB, so −2.5 dB is 0.975) is a safety
ceiling only. Check the loudness range against the previous version: a sharp drop means something is limiting.

### Finishing loudness on the independent route

A Kdenlive/MLT master gets the same final step from `independent_build.py build --render --master --destination
youtube|reel` (or `audio_master.py master RENDER --out FINAL` on any rendered file): one static gain from the measured
render, reduced with the shortfall reported when true peak would pass the ceiling, the video stream copied bit-exact,
the delivered file measured again (`references/backends.md` § Independent adapters). A limiter only with `--limiter`,
reported, and refused if the loudness range moves by more than 1 LU. When the report's advice names a balance problem
(a hot event blocking the gain, an abrupt rise, music over a voice), fix it in the production (music and SFX `gain_db`,
fades, ducks) and rebuild; the master never fixes balance.
Measured is not heard: the director's listening verdict still decides.

## 6. Editable Premiere audio via FCP XML (verified in production)

`scripts/audio_xml.py PLAN.json OUT.xml` writes audio tracks in the structure Premiere itself exports. It was written during a production and imported into Premiere 26.3 with exact results. Reuse or extend it; do not invent another dialect.

- **Stereo as exploded tracks:** each stereo track is two `<track>` elements with `premiereTrackType="Stereo"`, `currentExplodedTrackIndex` 0/1, clipitems with `premiereChannelType="stereo"` and `sourcetrack` 1 and 2, linked to each other. Mono sources use source track 1 on both sides.
- **Audio Levels keyframes:** linear gain (1.0 = 0 dB, maximum 3.98 = +12 dB); `when` is in clip source frames. They imported at exact times and values.
- **Constant Power crossfades:** a centred `transitionitem` with effect id `KGAudioTransCrossFade3dB` on butt joins of the same track; both clips need handles.
- **pproTicks:** always write `pproTicksIn/Out` (254 016 000 000 per second) as well as frames. Frame-only in-points from 24 fps sources import at ×0.8 (seen in production); with ticks **and a clipitem timebase of 30** (the sequence rate), a 24 fps source landed at its exact in-point. A clipitem written with timebase 24 still lands at ×0.8 despite ticks (see `premiere.md`). Odd-rate sources (for example 600/19 fps) need ticks too.
- **Track names are ignored** by Premiere: keep the intended names (DIA, LOC, AMB, SFX, MUS) in `tracks-vNN.json` and rename after import.
- **Merging with picture:** add the generated audio `<track>` elements to the `<audio>` section of the picture XML exported from Premiere. Lumetri and Motion survive a Premiere picture XML round trip; SDR Conform does not and must be reapplied.
- After import, verify clip positions, levels (`get_clip_volume`) and transitions (`get_transitions`) before trusting it.

Build an **offline reference mixdown** from the same plan with ffmpeg (`mix-reference-vNN.wav`) and run `audio_qa.py` on it before anything goes to Premiere.

**Measure the Premiere mix before the picture render (production).** `export_audio` (WAV) of the sequence takes seconds where a picture export takes minutes. Run `audio_qa.py` on it: integrated loudness, true peak, and the oversampled peak windows (0.5 s or shorter) locate the exact clips over −2 dBTP. Trim those clips' Level keys natively (the Level scale and the duplicate-key quirk are in `premiere.md`, "Audio levels"), export the audio again, and render the picture only when the audio passes. The final gain step (§5) is then small or unnecessary.

## 7. Matched-loudness A/B

Never judge a new mix against an old one at different levels: louder always seems better.

- Measurement: `audio_qa.py NEW --compare OLD --platform youtube --sections sections.json` gain-matches both to the target and lists the differences per section (loudness, peaks, crest, band balance).
- Listening: render both gain-matched with `volume=<G>dB` to the same integrated loudness, and give the director the pair with neutral names.
- If the edit was retimed, give sections in each file's own time (`--b-offset` for a constant shift) or compare section by section.

## 8. Audio QA gate

Before a film is called finished (see `workflow.md`, stage 10 and 12; the full check table is in `audio-aware-editing.md` §8):

1. `audio_qa.py` on the reference mix (with `--stems` when stems exist) and on the export. Correct technical findings automatically at the source. Fix each judgement finding, or mark it `designed` with its reason.
2. A matched-loudness A/B against the previous version.

**Simulating a mix never renders stems.** To try gains, offsets, trims or limiter settings, measure the mix in one
streaming pass: `audio_qa.py mix --source DIA.wav --gain -2 --source MUS.wav --gain -9 --offset 1.5 --limit -6
--master-limit -2`, or `--spec variants.json` for many variants (`{"variants": [{"name", "sources": [{"path",
"gain_db", "offset_s", "start_s", "duration_s", "limit_db", "label", "mono_dup"}], "master": {"gain_db",
"limit_db"}}]}`). It reports integrated LUFS, LRA and true peak and writes nothing (`audio_qa.measure_mix` from
Python). Mono sources take ffmpeg's −3 dB upmix unless `mono_dup`. Only `--keep-stems DIR` writes files, as 16-bit
FLAC stems and mix, in a `scratch.py` job folder unless they are deliverables (`storage.md`, "Job scratch").
3. An independent audio reviewer (sound-design §1), who challenges creative decisions as well as compliance and states that it cannot listen.
4. The director listens. Until they have, the mix is "measured, not heard".

## 9. Ducking by situation, and final-level stems with a linked safety limiter

**Envelope model** (a starting point, measured in context): gain(t) = region level + entry trim − duck − SFX carve, all raised-cosine in dB. Duck depth 4–8 dB for voice, laughter, squeals and singing, 0–5 dB for low-level play; if the needed depth is larger, lower that region instead of ducking deeper. Attack starts 0.45 s before the onset and reaches depth 0.1 s before it; hold 0.35 s; release 1.0 s for voice and 1.5 s for laughter. Merge foreground ranges closer than 1.5 s so music does not pump. Overlaps combine by max. Margins under the dialogue short-term level: voice 12, laugh 10, squeal 10, sing 12, play 8 dB. An SFX gets a 3 dB music dip from 0.05 s before to 0.30 s after.

**Final-level stems (allowed route).** When the NLE cannot host this automation, render full-length stems from 0.0 at one format (for example 48 kHz / 24-bit): dialogue, music (edited, matched, ducked), SFX and any bridge stem, so that placing them at 0 dB reproduces the measured reference mix exactly. Ship the reference mix at mix scale and after the final step. Keep the originals' own audio muted in the NLE so nothing doubles, and ship the ducks as a keyframe list too so the director can retune. The final step is a gain, then a 4×-oversampled safety limiter at about −3 dBFS whose envelope is **linked to the summed mix** (so applying it to the master reproduces the measured result). Accept it only when it moves integrated loudness by at most 0.2 LU (observed: 0.9 dB of limiting, 0.1 LU); offer a strictly gain-only fallback (about −1 dB). Handle dialogue transients with clip-gain dips on the dialogue clips (for example 128 transients in 75 ops, at most 5.9 dB) so the loudness step stays gain-only. Bridges (J/L tails, room-tone carries) are either native ops or a baked ambience stem, never both.

**When dialogue limits the integrated level.** Laughing and shouting give a high peak-to-loudness ratio (observed 18.8 dB: −21.4 LUFS at −2.6 dBTP). With a selective score adding little loudness, reaching −16.5 LUFS would need 7–8 dB of transient reduction, against "no aggressive compression". Accept the bottom of the range (−17.0 LUFS) and say why in the mix report (PLR, stem loudnesses, gain step, limiter need) rather than flatten the laughter.

## 10. Dialogue-driven ducking automation (`scripts/audio_duck.py`, EXPERIMENTAL)

`scripts/audio_duck.py` is the canonical home for rendering a dialogue-driven duck in this skill. Everything else calls it: `scripts/study_compose.py` (short studies only) uses its functions and does not duplicate them, and `sfx_cues.py` only plans ducks. Status: experimental, render-validated by the creative studies at most; no native editor claim, and it is not routed by `backend_plan`.

`audio_duck.py regions DIALOGUE` finds voice regions (short-time RMS with a floor plus margin and hysteresis); `envelope` builds a raised-cosine gain envelope from them (`--depth-db`, `--attack`, `--release`, `--hold`, `--lead`, `--hold-through`) as a 48 kHz int16 WAV; `apply` multiplies a music or ambience stem by it and keeps the stem's full length; `measure` reports the depth actually achieved (RMS before and after inside each voice region, and unity outside the dips). Report the measured depth, not the requested one: `measure --depth-db` fails a stem that was not ducked or was ducked more than 1.5 dB shallower than asked.

Details that matter:

- The noise floor is taken from live frames only (above -100 dBFS), never from digital-silence padding. A stem with no noise floor, or no frame that rises the margin above it, yields no regions and a warning instead of a guessed duck; pass `--floor-db` when a clean stem really is that quiet.
- `--hold-through SECONDS` holds the duck through pauses shorter than that (try 1.5) so the music does not pump back to unity between phrases. The ramps are reported in the record.
- The lead (`--lead`) is not part of the clear zone that measurement requires to be at unity; only the span before the lead ramp and after the release counts as outside.
- Voice detection is level-based: it cannot tell speech from other loud sound, so check the regions against the transcript or the dialogue. Whether the result sounds right is a listening judgement for the director.
