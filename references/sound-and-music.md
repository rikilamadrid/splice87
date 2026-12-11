# Sound and music

Extends sections 5 and 7 of `references/craft.md` and section 4 of `references/advanced-craft.md`. Use it at stage 5 (soundtrack), stage 7 onward (cutting) and stage 10 (music supervision). Sound design and mixing have their own references (§5). Sources and evidence levels: `~/.splice87/research/music-sound.md`.

You cannot hear. Every judgement of sync, level and feel is the director's. Your part is to prepare a correct map, place things precisely, measure what can be measured, and say which is which. Numbers are starting values at 30 fps.

## 1. The music map, confirmed by ear

`scripts/music_analysis.py` gives a reliable tempo and beat grid on steady, produced music. Its bar 1, metre (assumed 4/4), phrase starts and sections are assumptions. They drive the whole structure, so confirm them before cutting:

```
python3 scripts/click_track.py TRACK <project>/.film-editor/music/TRACK.music.json OUT.wav [--shift-beats N]
```

This writes the song with clicks on it: a high click on each assumed bar start, a double click on each phrase start, a soft click on other beats. The director listens for a minute and says "right", "the bar starts one beat later" (`--shift-beats 1`), or "it is in three". Record the confirmed map in `editing/decisions.md`. Until then, call the map provisional in everything you write.

If the track is live, acoustic or rubato, the grid will drift: say so, and work from markers the director places by ear. A neural beat tracker (beat_this) is an optional extra that needs their approval to install; it is not needed for steady tracks.

## 2. Cutting to music

- **Plan by phrase.** One visual idea per four- or eight-bar phrase; changes of place or energy on section boundaries. Choose the shots inside a phrase from the picture, not from the grid.
- **Do not cut every bar.** In a study of 548 official music videos (Prétet et al., 2021) the average shot was 4.76 s against an average bar of 2.30 s; the commonest shot length matched the beat in about two thirds of the clips and the bar in about one fifth. That cuts met bar lines only a minority of the time is our inference from those figures, not a result. Cutting every bar line is more mechanical than a music video.
- **Vary shot length inside every phrase.** Never more than three consecutive cuts on the same beat position.
- **Keep exact downbeat cuts for structure:** a section entry, a drop, the title, the first shot after a rest. One or two per sequence.
- **Hit with an action, not a cut.** A step, a door, a turn or a splash peaking on the accent is stronger than a cut there. Slip the shot so the event lands on or just before the beat.
- **Early, never late.** When a cut must hit a beat, put the new shot's first frame one or two frames before it. Snap each cut to the frame nearest its own beat time; never step by a rounded frames-per-beat value.
- **Build and release.** Shorten shots across a phrase (two bars, one bar, two beats), for one phrase at most and no shorter than about 8 frames. Follow a peak with a hold of at least two bars.
- **Rests are events.** Put the key image, a location sound or black in the music's own gaps.
- **Check yourself.** After a cut, run `reference_fingerprint.py` on the export and report the share of cuts on the beat and on bar starts, section by section.

## 3. Editing the music

- Lock the track's real ending to the end of the film and its real start to the beginning; join in the middle at matching bars (same kind of section, same bar position), removing whole multiples of four or eight bars.
- Join just before a downbeat with a very short fade, or with a 0.5–2 s crossfade centred on the bar line for sustained material. Never inside a held note, a reverb tail or a sung word, and never across different keys.
- End on the composed ending and let it ring 2–5 s. A fade-out is the last resort; say when an ending was manufactured.
- The director auditions every join.

## 4. Selective music supervision

Music is one voice among several, not wallpaper. Read the sound designer's foreground map first.

- **Introduce it deliberately:** an entrance on a gesture, a cut or a phrase start, never a fade-in from nothing at a random point.
- **Let it breathe:** dominant in montages and graphic sequences; receding for conversations, intimate moments and interesting ambience; absent in some passages.
- **Re-enter on phrase boundaries,** and leave on phrase endings or a composed rest. No start-stop without a reason.
- **No mechanical ducking:** recessions are gentle curves with reasons (`sound-mixing.md` §3). Prefer music as editable segments with keyframes. Final-level stems are an allowed delivery route when the NLE cannot host the automation (see `sound-mixing.md` §9): deliver the stem together with the envelope as a keyframe list, and mute the originals.
- **Make a commercial track feel edited into the film:** splices on matching bars (§3), crossfades on bar lines, its own ending at the film's end.
- The music editor writes `music-vNN.json`: segments (src_in, rec_in, rec_out), crossfades and volume curves in dB, each with a one-line reason.
- **Audition openers per format before the build:** cut 15–20 s auditions of two or three candidates on the real opening picture, for each format separately. A landscape teaser cue rarely works unchanged as a vertical opener, and a candidate whose recorded risk matches a known sensitivity in `~/.splice87/sonic-profile.md` (for example harsh, loud, aggressive) is not shipped. "Bold" and "energetic" are not "aggressive".
- **Replace music by slot.** Tie each music note to one slot; keep approved cues and move them as blocks with their picture. Separate unrelated cues with a passage of location sound and J/L handles rather than crossfading cue into cue. After a replacement, re-check what depends on the cue: reprises, credits and the rights list.
- **Room bed before effects.** Give soundless footage (stills, silent clips, graphics) a room or place bed first, then add only the effects that have a job; group repeated gestures instead of sounding each one.

## 5. Sound design and mix

In their own references: `references/sound-design.md` (roles, functional timeline, continuous ambience, J/L practice, SFX restraint, silence) and `references/sound-mixing.md` (corrective processing, levels, dynamic range, mastering targets, the gain-only loudness step, matched-loudness A/B, the FCP XML audio route, audio QA). Targets: YouTube −16.5 LUFS (−17 to −16), Reels −16 (−17 to −15), true peak ≤ −2 dBTP. Audio-aware music entries, exits and transitions: `references/audio-aware-editing.md`.

## 6. Rights

General information, not legal advice. Do not place a track in a final cut without a licence record in `editing/decisions.md`: track, artist, source URL, licence and version or plan, date, proof, credit line, permitted use.

- Creative Commons treats syncing music to picture as an adaptation, so **NoDerivatives (ND) tracks cannot be used** in a published film. Flag ShareAlike and NonCommercial.
- YouTube Audio Library clearance is stated for YouTube only. Instagram's library covers music added inside the app.
- For a commercial song, say plainly that the result on upload (claim, mute, block) cannot be known in advance. The decision is the director's.

### Selective score, one instrument world, accents (intimate documentaries)

For a personal film where laughter, speech and play lead and a small acoustic score is glue. Not for montage films where music leads (use the levels in `sound-mixing.md` §3).

- **Selective score:** music share is a design number (about 40 % on screen for a 7-minute family film; about 80 % for a 90-second reel). Leave whole moments to family sound: an opening laugh, in-source music, speech chapters, a birthday song. Separate cues by natural-sound chapters rather than crossfading them. Measured: music RMS median 19 dB under dialogue in voice and laugh passages.
- **One piano world across recordings:** one static gain per recording to a nominal window level; gentle shelves at about 150 Hz and 4 kHz, at most ±2 dB, toward the set's median balance (a much brighter recording gets −2 dB above 4 kHz); narrow the side to about 3 dB under the mid for spaced-pair recordings (L/R correlation below 0.2) so they match and survive mono; no compression or limiting on music. Keep each piece's own dynamics. Measure loudness, band balance, correlation, side level and noise floor before and after.
- **Entries and exits:** start on the recording's first note (measured lead silence); exit on measured breaths from its 1 s RMS contour, real rests or decays; use a piece's own rest for a held breath (a candle stop) and land a final chord on the end card. Rubato pieces have no usable grid (tempo confidence below about 2): cut on breaths. Steady 2/4 dances give grids for counting. Limit the momentary rise caused by music at an entry to +4 LU over the median of the preceding 4 s; measure rises caused by dialogue on the dialogue stem alone.
- **No piano over in-source music:** run the on-device classifier (`scripts/sound_events.swift`) over the dialogue stem; where it hears music (confidence above about 0.5) keep the score out or flag the phrase for the director.
- **Counting accents from the score itself:** one soft real note per number cut from the recording that is playing (same room, instrument, key), no pitch ladder, no pitch shifting. Each 0.5–0.55 s with a 180 ms fade-out and the cue's EQ; alternate two attacks; +2.5 to +4 dB over the music RMS made audible by a 3 dB music dip (0.05 s before to 0.30 s after), capped at dialogue −4 dB (drop the note if a voice leads). A rising ladder was rejected as too much like children's television.

### Rights per recording

General information, not legal advice. A recording has two rights: the **composition** and the **recording**; a public-domain composition does not free a recording. Accept public domain mark, CC0, CC BY (credit mandatory: title, performer, source, licence, "edited"); flag NC, SA and refuse ND. A third-party tag that conflicts with the producer's own statement does not control: the producer does, and a credit that satisfies the stricter reading closes the conflict.

Keep per recording, with the film: the licence statement verbatim and its page saved as retrieved (a snapshot or screenshot where the page needs scripts); performer, composer and dates; URL and retrieval date; size, md5, sha1 and sha256 of our copy against source-published checksums; for a re-upload, an independent identity check (FLAC audio MD5 or envelope correlation near 1.0); a verdict (CLEARED, CLEARED WITH ATTRIBUTION, RISK, REJECT). Never substitute another take of the same piece without re-checking: the same catalogue page can hold other performers under NC or BY. Have an agent independent of the sourcing audit the set and reconcile the selection document, licences file and decisions log (an audit found stale credits and a wrong performer attribution).

**Undocumented-instrument risk:** a clearly licensed recording by an artist whose catalogue includes synthesised or sampled work, with no statement of the instrument, can sound artificial, and meters cannot tell a studio take from a good sample library. Reject it where the brief is "real, organic", accept lossy but documented real-instrument takes, and record the reasoning (an earlier more restrictive release of the same works is a further mixed signal, even though a later CC BY grant is irrevocable).

**Content ID:** public-domain recordings are sometimes claimed by third parties, more often for famous pieces. Upload private or unlisted first and wait for the platform's copyright check; if claimed, dispute as public domain (or "I have a licence" for CC BY) citing source URL, licence URL and sha256, and keep credits in the description (30-day response on YouTube; Instagram Rights Manager mutes can be disputed in-app). The outcome cannot be known in advance; publishing is the director's decision.
