# Voice Lab: authorised narration voices

Voice Lab turns a real person's consented recordings into a reusable narration voice, then narrates approved scripts
with it, scene by scene, for the edit. It is a permanent SPLICE87 capability, not tied to any production. Casting
designed or performed voices for animated characters is a different job: `references/voice-casting-direction.md`.

One command does everything: `python3 scripts/voice_lab.py <verb>` (stdlib + ffmpeg). The speech engines run in
their own pinned environment through a worker process (`assets/voice-lab/worker_mlx.py`); callers never configure
an engine. Whisper transcription reuses `scripts/whisper_local.py`; profile records reuse the voice identity
registry (`scripts/voice_identity.py`); take measurements reuse `scripts/voice_screen.py`.

## Rules that do not bend

- **Consent first.** A voice is registered only with its owner's explicit consent statement (`register --consent
  self` for your own voice; `--consent written --consent-record REF` for anyone else). Never clone a voice from
  public audio, a film, an interview or a dataset. Never imitate a real person who has not consented.
- **Private stays private.** Recordings, transcripts, consent records, reference clips, profiles and generated
  audio live only in the configured library and session folders (production and archive drives). Nothing goes into
  this repository (`init` refuses a path inside it) or to any online service. Engines load models offline.
- **A human approves a voice, after listening.** WER, loudness and speed are proxies. `approve` records the owner's
  or director's decision, bound to the exact reference bytes; nothing approves itself.
- **Say what is real.** Do not claim a clone works until its audio was generated and heard. Narration from an
  unapproved profile is an audition, not a deliverable. Exports carry `synthetic_voice: true` in their metadata.

## Engine selection (checked 2026-12-18)

| Engine | Role | Licences (code / weights) | Languages | Clone input | Style control | Fine-tune here |
|---|---|---|---|---|---|---|
| Qwen3-TTS 1.7B Base via MLX Audio | **primary** | Apache-2.0 + MIT / Apache-2.0 | en, es (+8) | reference clip + exact transcript | reference performance only | no (CUDA-only upstream) |
| Qwen3-TTS 0.6B Base via MLX Audio | speed benchmark | Apache-2.0 + MIT / Apache-2.0 | en, es (+8) | reference clip + exact transcript | reference performance only | no |
| Chatterbox Multilingual V3 via MLX Audio | challenger | MIT (retired upstream) / MIT | en, es (+21) | reference clip | `exaggeration`, `cfg_weight` | no |
| Voicebox (jamiepine) | not used | MIT source, GPL-3.0 binaries | — | — | — | — |

Why: Qwen3-TTS Base clones from a short reference with its transcript, speaks English and Spanish in one model,
has permissive code and weight licences, and runs natively on Apple Silicon through MLX Audio (maintained,
v0.6.12). Chatterbox is a different architecture with real expressiveness controls on cloned voices, so it is a
useful A/B, but its upstream is retired. Voicebox is a desktop app wrapping these same engines; Voice Lab drives
them directly. The Qwen fine-tuning scripts target CUDA with flash-attn, so `train` is refused on this host until a
benchmark on suitable hardware shows fine-tuning clearly beats zero-shot. Exact model repositories, immutable
revisions, sizes, memory and capabilities: `assets/voice-lab/engines.json`; the tested environment:
`assets/voice-lab/requirements-mlx.lock.txt`. Sources: [Qwen3-TTS](https://github.com/QwenLM/Qwen3-TTS),
[MLX Audio](https://github.com/Blaizzy/mlx-audio), [Chatterbox](https://github.com/resemble-ai/chatterbox),
[Voicebox](https://github.com/jamiepine/voicebox).

Known engine behaviour: Qwen3-TTS quality drops on long single generations (skips, drift), so Voice Lab sends
sentence groups of at most about 38 words and joins them with natural gaps. Base models take no style instruction:
the register comes from the reference clip, which is why the recording kit records each register.

## Storage

| What | Where | Why |
|---|---|---|
| Engine environment and model weights | APFS volume (`init --engine-home`), models in the shared Hugging Face cache | venvs need symlinks; exFAT AppleDouble files break model loading; one cache means no duplicate downloads |
| Voice library (sources, clean takes, segments, references, profiles, consent, lexicon) | production drive (`init --library`) | private working data |
| Narration sessions, auditions | production folder or `init --sessions` | renders |
| Approved voice backups | archive drive (`init --archive`, `archive --id`) | copy-first, SHA-256 verified |

Admission runs before every write: an internal path keeps 8 GiB free after the job and reports when the internal
disk is under the 100 GiB preventive mark; an external path keeps its storage root's floor (`storage-roots.json`,
otherwise 25 GiB). A path on an unmounted volume is refused, never created. Voice data on the internal disk is
refused unless the configuration allows it.

## Resources

One engine process at a time across every agent (a lock in the engine home), started with `nice`. A model load is
admitted like every other heavy job on the host, by the resource broker (`scripts/resource_broker.py`): Qwen 1.7B
reserves its measured peak of 17 GB (`start_peak_gb` in `engines.json`; the other engines reserve their declared
`memory_gb`, which is not a measured peak), and waits for normal memory pressure, no active
swapping out and enough free memory. **No production sets its own swap limit**: swap left over from earlier work is not a
reason to wait.

**What the 17 GB reservation means for a host:** Qwen 1.7B needs a 24 GB machine or larger, and under 48 GB the
Adobe apps closed, because the broker protects memory for them while they run. Smaller hosts use another engine. After
three deferrals within two hours the broker refuses further tries under the same job name (`resource_broker.py status`
shows them); `preflight` does not check this. A voice job started inside a smaller outer reservation (`run`,
`scratch.py run`) uses that reservation instead of its own, so do not wrap voice jobs. The drive is checked first (room for the audio, never the internal disk), and the model must still fit in
the memory that is available (Qwen 1.7B settles at about 9.2 GB on a 24 GB M5, Qwen 0.6B about 7 GB, Chatterbox about
4.9 GB). Memory grows with the
longest single clip: clips up to about 40 s peaked near 10 GB, one of 64 s took 15.6 GB in one step, so a longer one is
refused (`max_item_words`). A job that peaks above what its engine declares says so. The worker
reads every weight file completely before the GPU uses it: weights read on demand from a slow or busy drive end in
a GPU timeout, which used to surface only as "speech tokenizer not loaded". It exits after each job, which returns the
model memory. Measured on that machine with synthetic reference voices (`docs/evidence/voice-lab.json`):
cold loads of 50–117 s from the external cache, generation at 1.75–2.8 s of wall time per second of audio.

## Workflow

```bash
# once per machine
python3 scripts/voice_lab.py init --library "<production drive>/Voice Lab/Library" \
    --engine-home "<APFS volume>/voice-lab" --sessions "<production drive>/Voice Lab/Sessions" \
    --archive "<archive drive>/Voice Lab"
python3 scripts/voice_lab.py doctor
python3 scripts/voice_lab.py setup --engines qwen3-1.7b,chatterbox-mtl          # dry run: sizes and space
python3 scripts/voice_lab.py setup --engines qwen3-1.7b,chatterbox-mtl --yes    # environment + pinned models

# once per voice
python3 scripts/voice_lab.py register --id NARRATOR-001 --owner "<name>" --consent self \
    --consent-statement "<the owner's own words>" --languages en,es
python3 scripts/voice_lab.py ingest --id NARRATOR-001 takes/en_documentary_*.wav --lang en --register documentary
python3 scripts/voice_lab.py clone --id NARRATOR-001 --profile documentary --lang en          # primary engine
python3 scripts/voice_lab.py clone --id NARRATOR-001 --profile documentary --lang en --engine chatterbox-mtl
python3 scripts/voice_lab.py audition --id NARRATOR-001 --profiles documentary,reflective \
    --engines qwen3-1.7b,chatterbox-mtl --lang en --takes 2
#   -> the owner listens blind (index.html), writes notes, then:
python3 scripts/voice_lab.py approve --id NARRATOR-001 --profile documentary --lang en \
    --by "<owner>" --scope "narration, all productions"
python3 scripts/voice_lab.py archive --id NARRATOR-001

# per production
python3 scripts/voice_lab.py narrate --id NARRATOR-001 --profile documentary --script script.md \
    --out "<production>/audio/narration/v01" --takes 2 [--lexicon pronunciations.json]
python3 scripts/voice_lab.py regenerate --session "<...>/v01" --para S03.P2 --takes 3
python3 scripts/voice_lab.py regenerate --session "<...>/v01" --para S03.P2 --select t2
python3 scripts/voice_lab.py export --session "<...>/v01" --to "<production>/audio/narration/premiere-v01"
```

`ingest` validates each recording (length, sample rate, clipping, room noise as speech-to-noise, level; lossy
sources are warned), rejects what would damage the voice, copies the original, makes a gently cleaned 48 kHz 24-bit
copy (70 Hz high-pass and one static gain; light FFT denoise only with `--denoise light`; never compression or
gating), transcribes it locally with whisper.cpp and cuts 4–14 second utterances at sentence boundaries. `--force` only
re-ingests a recording already in the library; it never overrides a rejection. `--accept-rejected` stores a
rejected recording for preview drafts only: `clone` labels its profiles DRAFT and `approve` refuses them until the
take is re-recorded. A spinning external drive on the same desk shows up as a steady rumble around 90 Hz; move it
off the desk before recording. `clone`
picks a 5–14 s segment in the profile's register (falling back to natural and saying so), stores it as the
profile's reference with its transcript, and registers the profile with engine, model revision, licence,
parameters and consent pointer. `list` shows recorded minutes per language and register and each profile's
approval state.

## Storage safety

Voice Lab never writes temporary or generated media to the internal disk. Libraries, sessions and its own
scratch folder (`init --scratch`) live on the production drive. If that drive is missing, heavy commands refuse
and never fall back to an internal path. Every command runs under one guard:

- every subprocess has a time limit, and a watchdog stops it when the job's folders outgrow `job_budget_gib`
  (default 20) or the internal disk falls below `internal_min_free_gib` (default 100, the studio's permanent
  minimum);
- heavy commands do not start while the internal disk is below that minimum;
- scratch folders carry an owner marker and are removed on success, failure and SIGTERM, and the next command
  sweeps those of a killed process;
- engines get a per-chunk audio ceiling, so a model that never stops is cut off.

Background: `docs/incidents/2026-12-18-voice-lab-runaway-test-wav.md`.

## Room, accent and listening notes

- **Room check before a session.** `voice_lab.py mic-check --mode quiet --device "<input name>"` measures 15 s of
  silence by band (rumble below 150 Hz, voice band, hiss); `--mode speech` measures peaks and the speech-to-noise
  margin ingest will see, against the last quiet run. The capture is deleted at once. Go when speech-to-noise is
  30 dB or more and peaks sit between -12 and -6 dBFS. A steady rumble usually means a spinning drive, a fan or
  desk vibration; fix the source, because filtering it away is not enough (ingest measures the whole band).
- **Identity is the yardstick.** `voice_lab.py note --kind identity [--lang L] --text "..."` records how the person
  actually speaks (origin, accent, cadence) in the private voice record. Audition pages show it at the top, so
  listeners judge against the person and not against a neutral accent. Never normalise a regional accent:
  references are chosen from that person's natural speech, unscripted takes weigh most, transcripts keep what was
  said, and the lexicon is for names, not for "correcting" pronunciation.
- **Listening verdicts are data.** `voice_lab.py note --kind review --lang L --engine E --verdict
  preferred|close|less-like|rejected --session DIR --text "..."` keeps each listening judgement with the voice.
  Keep the first audition folder unchanged as the baseline for every later comparison.
- **Storytelling sessions.** For a narrator, record by register (conversational, documentary, curious questions,
  humour, reflective, intimate, dramatic) plus unscripted speech in each language, one file per block named
  `<lang>_<register>_<nn>.wav` (ingest reads language and register from the name). Count only takes that pass the
  checks; about 20 clean minutes per language is enough for a zero-shot comparison, 30+ before any fine-tuning pilot.

## Performance profiles

natural, documentary, reflective, energetic, intimate, dramatic, curious. A profile is a reference performance in
that register plus engine parameters (`assets/voice-lab/engines.json`, `profiles`): the reference carries the
register for every engine; Chatterbox also gets `exaggeration` and `cfg_weight`; Qwen gets only sampling
temperature. A script paragraph whose `direction` names a profile the voice has (for example `[direction:
reflective]`) is generated with that profile; directions without a profile fall back to the session's profile, and
`narrate` lists them.

## Scripts

Markdown: `## S01 Title` starts a scene, blank lines separate paragraphs, and a line `[direction: reflective]` or
`[pause: 1.5]` right after a paragraph applies to it; `language: es` before the first scene sets the language.
JSON: `{"title", "language", "scenes": [{"id", "title", "paragraphs": [{"id", "text", "direction",
"pause_after_s"}]}]}`, or a paragraph with `"sentences"` instead of `"text"` (a performance script, below). Paragraph ids (`S03.P2`) are stable: they name takes, files, transcript lines and the
`regenerate` target. Example: `assets/templates/narration-script.md`.

## Performance scripts: written for the ear

A storyteller is recognised by the shape of each sentence as much as by timbre: how a thought is grouped into
phrases, which word carries the stress, how a sentence closes (the pitch falls and settles) and how the next one
resets (it starts higher, a new thought). Measured on the first voice, long multi-sentence chunks with a mid-thought
reference clip lost exactly that: phrases twice as long as the owner's, shallow closures, run-on resets. So a script
can be a performance script, sentence by sentence (JSON):

```json
{"id": "S04.P4c", "sentences": [
  {"text": "Either way, the face never moves.", "pause_after_s": 0.7},
  {"text": "*You* do.", "direction": "intimate", "reference": "2743108cda-006", "pause_after_s": 1.3}]}
```

- One unit per sentence (`S04.P4c.s1`, `.s2`): the paragraph ID, files and `regenerate` target stay the same.
- `*word*` marks the word meant to carry the stress. Subtitles and checks read plain text; the engine reads the
  mark as capitals (`narrate --emphasis caps`, the default) or not at all (`--emphasis none`). Whether capitals
  move the stress depends on the engine: listen, and measure with `prosody`.
- `direction` per sentence picks a register profile; `reference` picks one library segment (an utterance from the
  owner's own recordings, never a rejected take) as the reference for that sentence, for a closure or an attack the
  register clip does not have. It is a one-off reference, never an approved profile on its own.
- `pause_after_s` is the silence after that sentence.
- Shorter thought units are an observed tendency of a narrator (3–5 words for the first voice), not a rule to
  generate by: split a sentence only where the ear asks for it.

Write for the ear first: short sentences, the stressed word where a speaker would put it, one idea per sentence,
then mark only the stresses that are not obvious.

## Measuring prosody (not listening)

`prosody --session DIR` (every scene) or `prosody --audio F --script S [--scene ID]` (the owner's own recording, or
any take) aligns a local word transcription (whisper.cpp) to the script and measures, per sentence: closure (pitch
of the last word's tail against the sentence median, in semitones; ≤ −1 counts as closed), reset (the next
sentence's start against this one's tail; ≥ +1 counts as a reset), the gap, the rank of the marked word by
prominence (pitch peak, level and lengthening), and per take: words and seconds per phrase, pitch spread, and every
join where two generated pieces meet inside speech (level and pitch step). The analysis runs in the engine
environment (`assets/voice-lab/prosody_worker.py`, numpy). Run it on the owner's recording of the same text first:
the comparison is the point, never an absolute target. A measurement can point to a sentence to listen to; it never
approves or rejects a take.

## Listening comparisons

`review --spec S --out DIR [--serve]` builds a comparison page: identical text, every version matched to −23 LUFS,
instant A/B (switching keeps the sentence you are on; keys 1–9, space, G for the owner's recording), the owner's
recording as reference, the prosody reading per version, ratings per criterion, a preferred version and free
notes. `--serve` serves it on 127.0.0.1 only and appends notes to `DIR/feedback.jsonl`; `--serve-only` reopens it.
Spec: `{"title", "subtitle", "criteria": [...], "passages": [{"id", "title", "text", "genuine": {"audio",
"report"}, "variants": [{"key", "label", "description", "audio", "report", "report_item"}]}]}`. The page and its
audio stay in the private session folder.

## One performance: continuity

A narration made of separate clips can sound like a voice that keeps starting again. `scripts/voice_continuity.py` finds
out, for one voice and one script, which way of generating it does not, and lets the director decide by ear:

```bash
python3 scripts/voice_continuity.py preflight --probe                 # environment, model, drive, memory; the tokenizer alone
python3 scripts/voice_continuity.py generate --spec SPEC.json --out DIR --dry-run   # what it will cost
python3 scripts/voice_continuity.py generate --spec SPEC.json --out DIR             # every strategy, one model load
python3 scripts/voice_continuity.py measure --out DIR                 # words, joins, drift, identity, cost
python3 scripts/voice_continuity.py blind --out DIR                   # DIR/LISTEN/index.html, and the key in its own folder
python3 scripts/voice_continuity.py reveal --out DIR --answers voice-listening-answers.json
```

- **Strategies**: `film` (a clip per paragraph, a reference per direction, each clip levelled alone: how paragraph narration works),
  `one-reference`, `chained` (the engine continues from its own previous sentences) and `continuous` (the passage in one go).
  None is assumed better. A repair of one paragraph is compared with and without the sentences before it.
- **Context** is a job option of the engine worker (`context`, Qwen only): earlier audio and its exact words follow the
  reference in the prompt, and the voice identity still comes from the genuine recording alone.
- **The ruler** compares the voice at paragraph joins with the same reading's own sentence boundaries; `recording --audio F`
  measures a genuine recording. **Not validated:** on 2026-12-25 its limits failed a film's joins, and the narrator's genuine
  recordings too, so restarts, steps and drift are reported and decide nothing. The word check admits a reading to the
  test; the identity check is reported per strategy and filters nothing, so read `report.json` before handing the page
  over.
- **The blind test** has one loudness, one room tone, shuffled letters and neutral file names. Take 1 is heard unless its
  words are wrong; no take is chosen for measuring well. The page works offline and never refers to the key.
- A clip recorded as finished is kept with its request: running `generate` again makes only what is missing or changed.
  Clips are recorded when the engine job returns, so a run that is interrupted or times out makes them all again.

Measurements decide what is worth hearing. They never decide what sounds like one person speaking.

## Pronunciation

Consistent names come from a lexicon of respellings applied only to the text sent to the engine (subtitles and
transcripts keep the script's spelling): the voice's own (`lexicon --id ID --lang en --set "Reykjavík=RAKE-ya-veek"`)
overlaid by a production's (`narrate --lexicon F`, `{"en": {"Term": "respelling"}}`). Check names in the audition
sides and fix them in the lexicon, not in the script.

## Outputs of a narration session

```
session.json                       every chunk, take, seed, profile, reference hash, engine/model/revision, runs, QA
takes/raw/<chunk>.<take>.wav       engine output as generated (24 kHz)
takes/processed/<chunk>.<take>.wav 60 Hz high-pass, edges trimmed to the signal (80 ms kept, breaths stay), 48 kHz
paragraphs/{raw,processed}/<P>.wav
scenes/{raw,processed}/<S>.wav     processed: one static gain to -20 LUFS, true peak <= -2 dBTP; plus <S>.srt/.vtt
master/<name>_narration_{processed,raw}.wav, <name>_narration.{srt,vtt}
transcript.json / transcript.txt   chunk times in the processed master
```

`export` copies scene WAVs, the master, raw versions, subtitles, transcript and metadata into a delivery folder,
verifies every WAV is PCM 24-bit 48 kHz mono, and writes `PREMIERE-IMPORT.md`. Levels are dialogue-stem levels for
the edit; the final mix sets programme loudness (`references/sound-mixing.md`).

QA after each run: `voice_screen` measurements per paragraph and, with whisper.cpp present, the word error rate of a
local transcription against the script; flagged paragraphs are the first to listen to. Listen to every paragraph
before delivery anyway.

## Auditions and engine comparison

`audition` generates the same original sides (`assets/voice-lab/audition-sides.json`: explanation, real question,
pause, warmth, difficult names; English and Spanish) for every engine and profile, level-matches them, hides real
recordings of the voice among them as controls, shuffles everything under neutral letters and writes `index.html`
(play, note, score, save notes), `metrics.json` (load time, real-time factor, peak memory per engine) and
`screen.json`; the key is in `.key.json`. Judge speaker similarity, naturalness, accent, emotion, pronunciation and
consistency by ear, blind, then unblind. For long-form consistency, narrate a 2–3 minute script with each finalist.

## Agent use

Another SPLICE87 agent that needs narration calls, in order: `list --json` (is there an approved profile for this
language?), `narrate` with that profile, `export` into the production. If no approved profile exists, it stops and
asks for the voice owner's recordings and approval; it never substitutes another voice under the owner's name.
Temporary narration for an animatic is labelled as temporary and kept apart from Voice Lab sessions.
