# Creative quality gates for character performance

Technical checks say a file is valid. They never say a performance works. These gates make the creative judgements explicit, name who makes them, and record the evidence. Use `assets/templates/performance-quality-gate.md` to record each gate. The workflow behind the gates is in `references/voice-casting-direction.md` and `references/character-acting.md`; acting comparisons and delivery evidence in `references/animation-acting.md`; the independent export review in `references/creative-review.md`.

## Rules for every gate

- **Metrics never declare success.** Loudness, transcript match, pitch, timing and sync numbers can block a candidate (clipping, wrong words, a broken file). They cannot pass one. A gate passes only on a human decision recorded with the evidence that person saw and heard.
- **An agent cannot listen.** Any recommendation from an agent is labelled as proxy-based and cites the measurements behind it.
- **Decide on the exact candidate.** A gate's decision names the file and its SHA-256 (or the identity's reference hash). A changed file needs a new decision.
- **Record "not assessed"** when a reviewer could not see or hear something, rather than leaving it blank.
- **One next change.** A failed gate records the single most important change and who reviews it next.

## Review boards: every player must play

Before presenting a review page or board to the director, verify every audio and video player on it:

1. Each media URL answers an HTTP range request with `206 Partial Content` and a correct `Content-Range` (browsers need range support to seek and often to play at all). A `200` for a range request, a `404` or a wrong content type fails.
2. Each file decodes end to end (for example `ffmpeg -v error -i FILE -f null -` with no errors) and its duration matches the record.
3. The page's player elements point at those exact files.

A board with one silent player is not presented. Fix it or remove the item and say so.

## Casting gate

Question: is this the voice of this character?

- Evidence: three genuinely different candidates per role on identical sides, level-matched, blind-labelled; the proxy table with flags.
- Pass: the director picks one candidate per role after a blind listen and can say why in a sentence. The pick is recorded with `scripts/voice_identity.py approve`.
- Fail signals: candidates sound alike, the voice reads the wrong age, the dialect is off, the director "could live with" a voice but would not choose it.

## Chemistry gate

Question: do these characters sound like they are talking to each other?

- Evidence: a 20–45 second ensemble scene assembled with varied gaps and a few intentional overlaps, plus its cues.
- Pass: the director hears responsiveness and a point of view in each voice, and the scene's laugh or turn lands.
- Fail signals: evenly spaced lines (a table read), every reaction at the same speed, overlaps that blur words, a punchline with no room.

## Acting gate

Question: can you see each character think?

- Evidence: blocking or animation at delivery size with the final dialogue, viewed with and without sound.
- Pass: an independent reviewer can name each change of thought, identify each character in silhouette and by movement, and finds the listener's reactions as interesting as the lines.
- Fail signals: poses on every word, dead holds, listeners frozen while others talk, two characters moving at once, physicality that contradicts the voice.

## Lip-sync gate

Question: does the mouth sell the voice at the size people will watch?

- Evidence: the shot at delivery size, played at speed, plus frame inspection of accents.
- Pass: closures (m, b, p) and stressed vowels land on or one frame ahead of the sound, held syllables hold, the mouth set is the character's own, and nothing chatters.
- Fail signals: the mouth trails the sound, closures missed on accented words, an amplitude-driven flap passed off as final.

## Director gate: would an audience fall in love?

Question: would someone who has never seen this show want to watch these characters again?

- Evidence: the complete scene, picture and final mix, at delivery size, on the intended device.
- Pass: the director answers yes and names the moment that earned it. Ideally one or two people outside the production watch it cold and their reactions are recorded.
- Fail signals: "it's fine", praise only for technique, nobody quotes a line or imitates a character afterwards.

No measurement substitutes for this gate. A production that passes every technical check and fails this one is not done.
