# Voice casting and direction

Cast voices for an animated production the way a casting director would: from a written character, through auditions that are comparable, to a decision a human makes after listening. Synthetic voices make auditions cheap. They do not make the decision. An agent cannot hear: everything it measures is a proxy, and every recommendation it gives says so. The director decides.

This reference covers the workflow from brief to approved voice, the tools that record and check it (`scripts/voice_identity.py`, `scripts/voice_screen.py`, `scripts/dialogue_assemble.py`), consent and licensing, resources, known failure modes and when to go professional. Acting the picture to the voice is in `references/character-acting.md`; the gates that close each step are in `references/creative-quality-gates.md`; voice identity across episodes and blind A/B practice are also in `references/animation-acting.md`. Static research on candidate engines lives in `voice-tool-research.md` where that review has been merged.

## The workflow at a glance

| Step | Output | Who decides |
| --- | --- | --- |
| 1. Brief | Show tone, audience, language and dialect, delivery size, rights scope | Director |
| 2. Character voice descriptions | One paragraph per role with explicit age, pitch, pace, attitude and exclusions | Director approves |
| 3. Design three genuinely different candidates per role | Three reference clips and their identity records | Agent proposes |
| 4. Identical sides | Same three-beat audition for every candidate of a role | Agent generates |
| 5. Identity lock | Each candidate's reference cloned back into a stable identity | Agent records |
| 6. Directed per-line sessions | Several takes per line with a written direction each | Agent generates |
| 7. Proxy screening | Measurement table, flags, a short list | Agent measures |
| 8. Blind director listening | Ranked preferences with reasons | Director |
| 9. Approval record | Approval bound to the exact reference bytes | Director |

## 1. Brief

Write down before generating anything: who the show is for, the comic register (dry, warm, slapstick, deadpan), the language and dialect the audience expects, how the voices sit against music and effects, and the rights scope (platforms, territory, term, commercial use). The dialect is a casting requirement, not a post-process. A neutral accent that the audience hears as foreign breaks the show.

## 2. Character voice descriptions

A voice description is a casting breakdown that a model can read. Write it in full sentences and make every axis explicit:

- **Age and body:** "adult woman in her early thirties", never just "young". Unstated age drifts young.
- **Pitch and register:** "medium-low", "natural chest voice", "not squeaky", "not childish". State the register even when it feels obvious.
- **Pace:** "brisk conversational pace, speeds up when excited", or "unhurried, lets pauses sit".
- **Attitude and comic engine:** what the character finds funny, how they react to being wrong, where the warmth is.
- **Language and dialect:** the exact variety, with one or two audible markers to listen for.
- **Exclusions:** "not a narrator, not an announcer, not elderly, not robotic".

Example (placeholder): *Character A, a nervous inventor. Man in his late thirties, medium-low pitch in natural chest voice, quick when explaining, stalls on the word he is unsure of. Warm, self-deprecating, delighted by small mechanisms. Not a narrator, not childish, not elderly.*

Keep one description per role in the production's voice bible and keep revisions: when a round fails, the fix is usually a sentence in the description.

## 3. Design three genuinely different candidates

Design three candidates per role that differ in kind, not by a few hertz: for example a warmer, lower read; a quicker, brighter read; a drier, more restrained read. Write each as its own description variant, generate several seeds of one neutral self-introduction line, and keep the seed whose reference best matches the description.

"Genuinely different" is a listening judgement. Speaker-similarity embeddings tend to score every pair from one model as near-identical (cosines around 0.93–0.99 in practice): use them to order takes of one candidate, never to prove two candidates differ. If two candidates sound alike to the director, replace one.

Local design route that has worked: a text-to-voice-design model (for example Qwen3-TTS 1.7B VoiceDesign, Apache-2.0, run through mlx-audio on Apple Silicon) produces each candidate's reference clip from its description. Each design call invents a new voice, so a reference must be frozen before it is reused (step 5).

## 4. Identical sides

Every candidate of a role reads the same sides at the same loudness, so the comparison is about the voice:

1. **Explanation:** a short factual passage with one technical term or name. Tests clarity and warmth.
2. **Excitement:** the same character discovering something. Tests range: the pitch should rise and the tempo should not drop.
3. **Comic reaction:** a short deadpan or flustered reply with a hesitation. Tests timing.

Keep each side within 5–8 seconds of speech; a full three-beat audition runs 20–35 seconds at natural pace. Write hesitations as punctuation (an ellipsis, a dash), not as stage directions inside the line.

## 5. Identity lock

Clone each designed reference with a voice-cloning model conditioned on the reference audio and its exact transcript (for example Qwen3-TTS Base). This turns an exploratory design into a repeatable identity. Record it:

```bash
python3 scripts/voice_identity.py add --registry voice/identities.json --id char-a-B --role "Character A" \
  --origin designed --engine qwen3-tts-voicedesign --model-repo <repo> --model-revision <commit> \
  --licence Apache-2.0 --reference voice/refs/char-a-B.wav --transcript-file voice/refs/char-a-B.txt \
  --design-prompt-file voice/descriptions/char-a-B.txt --seed 52 --param temperature=0.8 --param language=english
python3 scripts/voice_identity.py verify --registry voice/identities.json
```

The registry keeps the model repository and immutable revision, licence, design prompt, seed, reference path, SHA-256 and transcript, generation parameters, and the approval history. Paths inside the registry's folder are stored relative to it, so the production can move. Keep the reference bytes: a rerender is not the same performance. `verify` fails when a reference is missing or its bytes changed; `approve` refuses in the same case.

## 6. Directed per-line sessions

Give every line its own direction: the intention, what the character just heard, tempo and where the pitch goes. "Relieved, quick, drops at the end" works better than "happy".

- Use the cloned identity for steady lines.
- For livelier emotional lines, an expressive engine prompted with the same reference can help: Chatterbox Multilingual v3 (MIT) with `exaggeration` around 0.55 for explanation and up to 0.85 for excitement, `cfg_weight` around 0.35. Higher values add energy and add risk of off-script words.
- Generate 3–7 takes for each key comic line, 2–3 for the rest. Keep every take with its seed, engine and direction; mark the chosen one rather than deleting the others.
- Laughter written as text ("ha, ha") is read as words, not laughed. Record or design laughter separately, or direct the line around it.
- Put acting pauses between lines in the timing plan (see Dialogue assembly), not in the text.

## 7. Proxy screening

```bash
python3 scripts/voice_screen.py --manifest voice/scene-03/takes.json --json voice/scene-03/screen.json
```

`scripts/voice_screen.py` measures duration, integrated loudness and true peak (ebur128), the silence structure (leading, trailing, internal pauses), an approximate syllable rate, and, given a transcript from a local ASR, the word error rate against the script with the changed words listed. It prints "MEASUREMENTS, NOT LISTENING" first and never ranks or picks.

Useful proxies, and what they cannot tell you:

| Proxy | Use it to | It cannot tell you |
| --- | --- | --- |
| Transcript match (WER) | Reject takes with hallucinated, dropped or swapped words. Always check every take. | Accent, emphasis, whether the line is funny |
| Pitch (F0) median and range | Catch a voice that reads too young or too old; check that excitement rises 1.5–7 semitones over explanation | Whether the voice suits the character |
| Syllable rate | Compare pace against the description | Whether the pace serves the joke |
| Hesitation count and longest pause | Find takes where the reaction actually stalls | Whether the stall reads as comic or as an error |
| True peak, loudness | Catch clipping and level problems | Anything about performance |

F0 is not measured by the stdlib tool. To add it, compute pitch in a project environment (for example `praat-parselmouth`) and pass the numbers through the manifest's `external` field; they are carried into the results, labelled as supplied. Set the pitch floor and ceiling by voice type, or the tracker will report octave errors.

A short list is the output: two or three takes per line with their flags, for the director to hear.

## 8. Blind director listening

Present candidates level-matched, under neutral labels, in a different order per role, with the script visible. Ask: which voice is this character, which would you watch for twenty episodes, which line made you smile, and what bothers you. Record preferences and reasons verbatim. A measurement never overrides a listening note. Before presenting, verify that every player on the review page actually plays (`references/creative-quality-gates.md`, review boards).

## 9. Approval record

```bash
python3 scripts/voice_identity.py approve --registry voice/identities.json --id char-a-B --by "<director>" --scope "casting, season 1"
```

An approval is bound to the reference's SHA-256 and to a scope. Replacing a reference (`add --replace`) keeps the old entry in history, and its approvals do not carry over to new bytes.

## Dialogue assembly: chemistry

Characters who talk to each other overlap, interrupt and leave room for reactions. Evenly spaced lines sound like a table read. Assemble from a timing plan:

```bash
python3 scripts/dialogue_assemble.py voice/scene-03/plan.json --out voice/scene-03/mix.wav --cues voice/scene-03/cues.json
```

- Vary reaction gaps between about 0.22 and 0.60 seconds. Shorter for a quick comeback, longer when the listener is processing.
- Use overlaps of about 0.20–0.35 seconds where a character interrupts or finishes another's thought. Fewer than one in four lines; more turns to mush.
- Give the payoff room: the line after a punchline often needs the longest gap in the scene.
- Keep 1 second of head and 1–1.5 seconds of tail so animation can anticipate and settle.
- Trim takes to their signal before placing them, so gaps are gaps.
- The mix is an unnormalised sum. Set loudness with the mastering step (`scripts/audio_master.py`).

The tool places what the plan says. Whether a pause lands is judged by listening, with picture when it exists.

## Cues for animation

`dialogue_assemble.py` writes a cues JSON: per line its id, character, text, start and end in scene time, the gap or overlap before it, stem SHA-256, and word timestamps offset into scene time (stem times kept). Word timestamps come from a local ASR with word timing, run on each clean stem. Snap word edges to the signal so a pause is not absorbed into the word before it. These cues drive key poses, eye darts, blinks and mouth shapes (`references/character-acting.md`). The cue file records the plan digest and the mix's SHA-256, so animation can check it is timed to the audio it describes.

## Consent and licensing

- **Designed synthetic voices:** record the model, revision and licence (code and weights separately). Confirm the weights allow commercial use. A designed voice must not imitate a real, identifiable person.
- **Cloning:** clone only a designed reference made for the production, or a human who has given written, specific consent for synthetic reuse. A public dataset licence is not a speaker's consent for a recurring character.
- **Human performers:** the session agreement covers the recording. A synthetic voice built from it needs a separate licence: purpose (this production), exclusivity, term, territory, excluded uses, compensation, the right to withdraw, and traceability. Check the applicable collective agreements and performer associations' positions on AI before proposing terms.
- **Records:** keep consent records private and point to them from the registry (`--consent-record`), never copy them into it. Treat cloning, hosted inference and commercial use as distinct permissions.
- **Hosted services:** sending a reference or script to a provider is a transfer. It needs authorisation and the provider's data and commercial terms recorded.

## Resources

- One model loaded at a time. On a 24 GB Apple Silicon machine, voice design and cloning peaked at roughly 9–18 GB including GPU memory; two models together risk swapping the whole machine. Run generation at low priority (`nice`) and check memory pressure between phases.
- Expect generation at about 1.3–3 seconds of wall time per second of audio for 1–2B models on that class of machine; record your own measurements per phase.
- Keep model weights and virtual environments on a filesystem that supports symlinks and has no metadata side files. exFAT volumes create `._*` AppleDouble files that break model loading and cannot hold a working venv: keep the venv on an APFS scratch volume, and remove `._*` files only inside the weights folder you own.
- Pin the environment (package versions, model revisions) and record it in the identity registry; quantisation and backend can change a performance even with the same seed.
- Never install into the global Python.

## Known failure modes

| Symptom | Cause | Fix |
| --- | --- | --- |
| Adult characters sound like children; pitch medians far above the role (for example 300–480 Hz for adult women) | Description left pitch and age implicit | Rewrite with explicit age, "medium-low", "chest voice", "not squeaky", pace; regenerate the round |
| Candidates of one role sound alike | Descriptions differ in adjectives only | Vary the axes that matter: register, tempo, attitude. Confirm by listening, not by embedding similarity |
| A take says words that are not in the script | Expressive engines occasionally hallucinate | Transcript-check every take; reject on word changes |
| Laughter is read out as "ha ha" | Written laughter is text to the model | Record or design laughter separately; direct the line around it |
| Same seed, different voice | Each design call invents a voice; quantisation or backend changed | Freeze a reference and clone from it; pin revisions |
| Model fails to load from an external drive | `._*` metadata files among the weights | Use an APFS volume for weights and venvs, or clean `._*` inside the weights folder |
| Timbre shifts between beats of one audition | Beats generated with different engines | Note engines per beat; prefer one engine per comparison |
| Auditions run longer than planned | Natural pace is 4–7 syllables per second | Cut the sides, not the pace |

## When local is not enough

Go beyond local models when the director's blind listening rejects every local candidate for a lead role, when the dialect cannot be reached, when a role needs a range (singing, crying, sustained shouting) the engines cannot perform, or when the production needs a performer's name and craft.

Options, roughly in increasing cost and control:

1. **Hosted voice design and expressive TTS.** Several commercial services offer voice design from a description, performance tags or style prompts, multi-speaker dialogue and professional cloning. Test each with the same sides and the same blind protocol as local candidates.
2. **Human performers for auditions.** Casting marketplaces or a casting director, three performers per lead role, with paid auditions where expected.
3. **Studio sessions with professional voice actors.** Paid per session under local collective agreements, plus a usage buyout per medium, term and territory.
4. **Hybrid.** A consenting performer records a dataset, and a professional clone with a separate synthetic-voice licence gives a consistent identity with human-grounded acting.

Compare costs neutrally:

- Estimate volume first: minutes of finished dialogue per episode, characters per minute, and a retake factor (three to five times for synthetic, lower for directed human sessions).
- For each option record, with the date and source URL: price per unit (characters, credits, minutes or sessions), what a credit buys for the model you would use, the plan tier that grants commercial rights, whether voice design and cloning are included, data-handling terms, and taxes.
- Add the human time: direction, selection, retakes and approvals cost more than generation.
- Mark anything taken from a secondary source or not confirmed on the provider's own page as unverified.
- Verify dialect quality by listening, never from a language list.
- Before spending, get the director's authorisation; before sending any reference or script, confirm data terms.

Pilot the most promising route on the most important role before committing the cast.
