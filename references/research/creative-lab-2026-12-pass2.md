# Creative Lab research record, second pass — 2026-12-05

A second pass through accessible sources (transcript mirrors, podcast transcripts, articles), after YouTube and Instagram were unreadable in the first pass (`creative-lab-2026-12.md`). Labels: **OBSERVED** (in the fetched text) and **INFERRED** (proposal or standard craft). A technique is attributed to a creator only where the source says it is theirs. Proposed numbers are starting values to tune by eye and ear.

## Inspected

| URL | What it gave | Accessible |
|---|---|---|
| https://rosetta.to/u/johnnyharris/how-i-make-my-maps | FULL auto-transcript of Harris "How I Make My Maps" (caption errors). Real workflow: AE + free Illustrator world map, null controller, GeoLayers + Mapbox Studio, camera lat/lon/zoom/bearing/pitch, mask draw-on, anchored 3D labels | YES (best source) |
| https://rosetta.to/u/johnnyharris/you-ask-i-answer-q-a | FULL transcript of Harris Q&A: collects old NatGeo maps, border = thick line + thinner feathered line (glow), Library of Congress / David Rumsey map sources, writes every word and visual direction on paper before editing | YES |
| https://rosetta.to/u/johnnyharris | Index of summaries only; no sound-design content | YES (thin) |
| https://schoolofmotion.com/podcast/ordinary-folk-interview | FULL podcast transcript (Ordinary Folk members): block big moves first, funnel, camera move on flat JPEG, thumbnails, faux-3D in AE, no "style frame transition style frame" | YES (strong, 102k chars; last 2k is boilerplate) |
| https://schoolofmotion.com/blog/kinetic-typography-after-effects-part-1 | School of Motion tutorial (not a target creator): audio-marker comp, 1-frame stagger, 2-3 frame sync nudge, easing rules, ghosting, textured wipe exit, camera nulls | YES |
| https://krotos.studio/blog/what-is-sound-design-in-video-editing | Layer stacks for whoosh/impact, 80 Hz low cut, music 6-10 dB under dialogue, foley layering, restraint rules (not Schiffer) | YES |
| https://sound.krotosaudio.com/?p=1555 | Whoosh construction by Esrever Audio's Tommy Bradly: base, automation, EQ, pitch, reverb, reverse cymbal, peak alignment (no numbers) | YES |
| https://sonilo.com/ai-music/whoosh-sound-effect-guide | Whoosh/impact envelope: 1.15 s fly-by peaks at 620 ms; 0.48 s title cue reserves last 80 ms for impact; prepare/cross/release markers; mono check | YES |
| https://www.filmeditingpro.com/a-video-editors-guide-to-sound-design/ | Riser 10-30 s, whoosh, hit, swell, reverse/suckback, drone definitions | YES |
| https://jonnyelwyn.co.uk/film-and-video-editing/better-editing-through-sound-design/ | 2-frame default audio transition, dialogue multiband -4.5 dB margin, silence contrast, layer-by-layer audition | YES |
| https://schoolofmotion.com/blog/ben-marriott | Writer's paraphrase only: "Your style is the choices you consistently make"; "half your workflow is based on superstitions"; curated, heavily edited tutorials. NO animation technique | YES (no technique) |
| https://www.everand.com/podcast/688915537/... (Minds Behind Maps #MBM56, Jason Boone) | Show notes + chapters only (Geo layers 21:30, Working with Johnny Harris 32:02); no technique text | YES (no technique) |
| https://www.schoolofmotion.com/blog/how-to-design-for-animation-with-ordinary-folk | Promo summary only | YES (empty) |
| https://nofilmschool.com/2018/07/essential-tips-will-help-you-master-speed-ramping-premiere-pro | Only: shoot 60/120/240 fps for slowdown, light compensation; steps live in a video | YES (thin) |
| https://www.adobe.com/creativecloud/video/hub/guides/premiere-pro-speed-ramp | Mechanics only: 2 keys, Pen tool P, drag Bezier halves; no values | YES (mechanics) |
| https://www.studiobinder.com/blog/how-to-speed-ramp-in-premiere/ | Same mechanics; stable footage, high fps | YES (thin) |
| https://www.premiumbeat.com/blog/wp-json/wp/v2/video_tutorial/51007 | Credits Tunnelvizion, NOT Kolder; no steps | YES (no technique) |
| https://motionarray.com/learn/premiere-pro/sam-kolder-transition-premiere-pro/ | HTTP 403 (search snippet only: transitions tied to shot content, travel-video style) | NO |
| https://aescripts.com/learn/how-johnny-harris-makes-maps | HTTP 403 | NO |
| https://danielschiffer.com | Only a tracking pixel; no content | NO |
| WebSearch "Daniel Schiffer interview ..." (2 queries) | Zero results about Schiffer | NO |
| WebSearch Ordinary Folk / Marriott interviews | Only School of Motion pages above; Motionographer pages not fetched (search said Q&A/video announcement only) | PARTIAL |
| https://www.youtube.com/watch?... (hl=en form) | Returned only footer boilerplate, no video text; stopped per instructions, nothing tried further | NO |

## Honest summary of what remains unverifiable

Johnny Harris is the only target creator whose process I actually read in his own words (two full transcripts via a transcript mirror of his YouTube videos). That transcript contains no texture, pin, string, parallax, scale-comparison or glitch technique; those candidates in the brief are NOT sourced and are marked INFERRED below. Daniel Schiffer: nothing readable at all (no interview, site, or article found), so every sound-layering recipe here comes from generic, non-Schiffer sources and must not be attributed to him. Sam Kolder: the one tutorial page was blocked (403) and the others do not mention him; ramp values (speed %, timings, curves) are not documented in any accessible source, so numbers below are my own proposals. Ben Marriott: only a paraphrased career interview; no organic line work, squash-stretch or easing values from him. Ordinary Folk: one strong transcript with workflow principles (attributed), but no character/illustrative motion principles. YouTube itself stayed unreadable. Parameters labelled "proposed" are starting values to be tuned by eye and ear, not facts about any creator.

## Techniques (14)

Common fields per item: Purpose / Effect / Fit / Not-fit / Sources+conditions / Construction / Native route / Independent route / Parameters / Limits / Quality / URLs / Label+attribution.

### 1. Controller-null map rig (single parent drives all map elements)
- Purpose: keep country fills, borders, labels and pins locked while the camera moves.
- Effect: one move (scale/position or lat/lon/zoom) carries everything; elements added later inherit it.
- Fit: any animated map sequence. Not-fit: static stills.
- Sources: a base map (vector or tiles) plus overlay layers.
- Construction: base at bottom, overlays parented to one controller; camera keys only on controller.
- Native AE: null "controller" parenting (Harris original method) or GeoLayers anchor layer. Premiere: nested sequence with one Motion transform; overlays inside the nest.
- Independent: our renderer applies one affine/camera transform to a scene graph, overlays in map coordinates not screen coordinates.
- Params: camera properties lat, lon, zoom, bearing, pitch (OBSERVED names). Holds: keyframe at each stop, view sits "a few seconds" (OBSERVED, approximate; ~4 s).
- Limits: parenting rotation drifts perspective of text unless text is 3D-anchored.
- Quality: no overlay slides relative to the map under any move.
- URL: rosetta.to/u/johnnyharris/how-i-make-my-maps
- Label: OBSERVED; Harris says this is his method. We likely already have equivalent; use as a check on map windows.

### 2. Delayed-bearing orbit
- Purpose: add dimensionality to a place reveal without a hard cut.
- Effect: camera orbits as zoom completes.
- Fit: arrival at a place, landmark framing. Not-fit: long routes (disorienting).
- Construction: keyframe bearing with a later start than zoom/position so rotation "brings it out a little bit" (OBSERVED phrasing).
- Params (proposed): bearing change 15-35 degrees, start 25-40 percent after zoom start, ease-in-out, pitch 20-45.
- Independent: our map camera adds bearing track offset in time from zoom track.
- Limits: needs pitch/bearing capable renderer; flat maps need a faux-3D skew.
- Quality: no label rotating upside-down; labels stay readable (billboard or 3D-anchored).
- URL: same Harris transcript.
- Label: OBSERVED technique (Harris describes it); numbers INFERRED.

### 3. 3D-anchored map labels with fade on opacity only
- Purpose: labels that live in the map and react to camera, not float on screen.
- Construction: text layer anchored to map anchor, 3D enabled; fades with opacity (OBSERVED: "T" key), scaling with map via label tool.
- Params (proposed): fade in 8-12 frames, label visible >= 1.0 s per word group; hide Mapbox default place labels so only authored labels exist (OBSERVED: turn off place labels, settlements, subdivisions, admin boundaries).
- Independent: authored label layer drawn over a label-free base style.
- Quality: only story-relevant names visible; no competing base labels.
- URL: Harris transcript. Label: OBSERVED (Harris).

### 4. Label-free "clean base" style then authored emphasis
- Purpose: control the viewer's eye; tell one geographic idea per beat.
- Construction: strip base to land/water; add country fill via recolour or mask over solid with white strokes (OBSERVED options).
- Params (proposed): max 2 highlighted regions per beat; fill 60-80 percent opacity; stroke white 2-4 px at 1080p.
- Independent: treat as a style preset in our map treatments.
- Label: OBSERVED (method); thresholds INFERRED. Probably overlaps existing "region highlight".

### 5. Border double-stroke glow (heavy line + thin feathered companion)
- Purpose: archival cartographic feel for borders.
- OBSERVED: Harris says old National Geographic maps use "a thick line with a feathered, thinner line beside it for a glowing effect" - he describes them as maps he collects/studies, NOT as his own technique.
- Construction: duplicate border path; stroke A 3 px solid; stroke B 1 px offset 3-6 px inside the country, blur 2-4 px, 50 percent opacity (proposed).
- Native: AE Stroke + Gaussian blur on duplicate, or Offset Paths; Premiere: two-layer in Essential Graphics shape.
- Independent: render outline twice with inner offset (shapely buffer negative) and blur.
- Limits: tiny countries get double-line mush; scale offset by zoom.
- Quality: reads as one border at distance, glow only visible when close.
- Reference sources named for archival texture: Library of Congress map room, David Rumsey collection (OBSERVED names; check licences per image; do not copy maps blindly).
- URL: rosetta.to/u/johnnyharris/you-ask-i-answer-q-a
- Label: border style OBSERVED as an observation by Harris; implementation INFERRED. Partial answer to the "archival map texture" candidate.

### 6. Mask draw-on for outlines (0 to 100 left-to-right reveal)
- Purpose: reveal a shape or country outline in a directed way.
- OBSERVED: keyframe a shape mask 0 to 100 for left-to-right reveal; draw feature for outlines already anchored to the map.
- Params (proposed): 0.6-1.2 s, ease-out; direction follows narrative direction (west to east for movement east).
- Independent: wipe mask in map space, or Trim Paths for outlines (we already have route draw-on; this extends to filled regions).
- Label: OBSERVED (Harris). Likely partly built; the new idea is directional reveal of FILLED regions.

### 7. Funnel / block-big-moves-first build order for motion graphics
- Purpose: keep timing editable; avoid hundreds of keys before timing is right.
- OBSERVED (Ordinary Folk members, podcast): "really important to block in your big movements first"; timing change is painful with hundreds of keys, easy with four or five; creative process is "a funnel"; mock up camera move first to learn how long each element is on screen; animate camera on a flat JPEG before the layered piece; thumbnails first; in-betweens must flow, not "style frame transition style frame".
- Construction for SPLICE87: build stage 1 = camera and element in/out times only; stage 2 = eases; stage 3 = secondary; lock timing against narration/music before detail.
- Independent: a build-order contract in our builder: timing pass renders cheap preview before detailed layers.
- Params: none stated; proposed gate: timing approved before more than 5 keyframes per property.
- Quality: every style-frame hold has motion or purposeful stillness; no pop between frames.
- URL: schoolofmotion.com/podcast/ordinary-folk-interview
- Label: OBSERVED, attributed to Ordinary Folk members as their stated working method.

### 8. Audio-marker comp ("sound map") before animating
- Purpose: sync graphics to sound by data, not by ear alone.
- OBSERVED (School of Motion tutorial, not a target creator): audio in its own comp, labelled markers on the comp (not the audio layer) for each sound/word; stagger pieces by one frame; shift whole animation 2-3 frames early so it reads as in sync; tighten motion by pulling keys closer.
- Params: 1 frame stagger, 2-3 frame early nudge (OBSERVED); 24 or 25 fps basis (INFERRED).
- Native: AE markers; Premiere: sequence markers with names, snap clips to markers.
- Independent: our anchored sound cues emit cue timestamps; visual keyframes read them with a global visual lead of 2-3 frames (on a 24-30 fps base).
- Quality: check at full speed, not scrubbing.
- URL: schoolofmotion.com/blog/kinetic-typography-after-effects-part-1
- Label: OBSERVED; no creator attribution to target list.

### 9. Easing rules for clean motion
- OBSERVED (same tutorial): start with Easy Ease, then pull the last Bezier handle out so the tail lingers; do not mix linear and eased keys on one property; match speeds across X/Y/Z to avoid wobble; trim camera-move keys to start and end; one-node camera with moves on separate parent nulls and overlapped ranges.
- Params proposed: ease-in influence 33 percent, ease-out 70-85 percent for arrivals.
- Independent: our easing library defaults to asymmetric ease-out for arrivals; validator warns on mixed linear/eased keys.
- Label: OBSERVED (generic). Not Marriott: his page gave no easing values.

### 10. Ghost-trail build and textured dissolve exit
- Purpose: organic, hand-made feel for element in/out.
- OBSERVED: build a shape in about three frames by stacking duplicates at 50 percent opacity offset 1-2 frames with final copy at 100 percent; exit via gradient wipe driven by a texture, transition completion to 100 percent over about 8 frames with extended ease tail; subtle low-opacity seamless texture so camera motion reads.
- Fit: titles on paper-like or archival maps, photo labels. Not-fit: clean corporate looks.
- Independent: noise-threshold alpha dissolve with animated threshold; grain overlay at 4-8 percent opacity (proposed).
- Quality: texture must not visibly repeat; remnants clear before the next beat.
- URL: same tutorial. Label: OBSERVED; applying it to titles/maps INFERRED. Fits "organic motion" desired from Marriott but is NOT attributed to him.

### 11. Whoosh and impact as separate jobs, with envelope markers
- Purpose: audible motion that sells a transition without noise.
- OBSERVED (Sonilo): marker points prepare / cross / release; put impact only where the object visibly stops, attaches or appears; whoosh and impact do separate jobs; tail must clear next line/beat; example 1.15 s fly-by with fastest point at 620 ms (about 54 percent); 0.48 s title cue reserves final 80 ms empty for separate impact; small gesture crossing 10 percent of screen in 180 ms needs shorter envelope; larger movement gets widest cue; align transient to visual hit ("tens of milliseconds matter", Krotos); mono check; pan only when picture supports it.
- Construction recipe (OBSERVED stacks): whoosh = low sweep + mid whoosh + top transient; impact = sub + mid punch + high transient (Krotos); lows cut under ~80 Hz on whoosh body.
- Params proposed: cross point at visual speed peak; impact at stop frame; tail <= gap to next sound.
- Native: Premiere audio clips cut to markers, keyframe volume and pan; Essential Sound. Independent: our anchored cues schedule per marker with envelope templates by gesture size.
- Quality: level-match variants before judging.
- URLs: sonilo.com/ai-music/whoosh-sound-effect-guide, krotos.studio/blog/what-is-sound-design-in-video-editing
- Label: OBSERVED; NOT Schiffer (nothing from him was readable).

### 12. Riser to silence to hit
- OBSERVED (filmeditingpro): riser builds roughly 10-30 s then stops abruptly or rings out; let rise peak then drop into silence for a sudden event; reverse/suckback leads into new cue or cut; reverb ring-out, cymbal or impact to end music cue (Elwyn: "works more often than you think"); "If in doubt, add some silence" (Elwyn page quoting McCaleb); keep quiet moments so loud ones land.
- Params proposed for short films: riser 2-6 s, 80-250 ms of true silence before hit (INFERRED, no source value).
- Fit: reveal/title card/chapter break. Not-fit: reflective documentary scenes.
- Quality: hit must land exactly on cut or visual stop; no riser on consecutive beats.
- Label: OBSERVED parts (concepts, 10-30 s riser); silence timing INFERRED.

### 13. Foley emphasis with layered, varied spots
- OBSERVED (Krotos): footsteps = contact thud + surface texture + optional cloth; spot heel/toe clicks and nudge to motion; vary timing and velocity so repeats do not reveal looping; pan and EQ to screen position; low-cut ~80 Hz.
- Elwyn: audition each layer in isolation to check contribution (observed from a film example).
- For product/action shots (INFERRED): per action, 2 layers: tactile contact + air/cloth; level lower than the music hit.
- Quality: no identical sample twice in a row; foley hidden under voice.
- Label: OBSERVED generic; nothing from Schiffer. Fit for photo/travel films: ambience-plus-footstep bed under montage.

### 14. Mix floors and voice protection recipe
- OBSERVED (Krotos/Elwyn): music 6-10 dB under dialogue and EQ-carved; dialogue high-pass ~80 Hz and subtractive EQ 100-300 Hz; crowd beds dip 1-3 kHz; ambience low-passed; default audio transition ~2 frames to remove clicks; multiband compressor margin -4.5 dB to keep voice above music.
- Independent: our mix checker can assert these as default checks (caveat: LUFS statement in source is ambiguous; use as relative level, not absolute).
- Label: OBSERVED; generic.

## Ramp curves (Kolder-style) - what is and is not known
- OBSERVED mechanics only: Time Remapping > Speed, two keys, Pen tool, drag the Bezier half to widen the ramp; no speed values published in any accessible source; audio does not follow time remap (secondary snippet from search results, not verified); high fps source improves slow motion; stable footage needed (speed magnifies shake).
- NOT sourced (INFERRED proposal, tune by eye): ramp 100 percent -> 25-40 percent over 8-12 frames, hold 0.5-1.0 s, ramp to 250-400 percent over 6-10 frames into cut; cut at max speed with motion blur (directional) peak; sound whoosh peak at the cut; optical flow only for slow part, frame blend off for fast part.
- No Kolder attribution possible; Motion Array page (403) not read. A Premiere page credited to Tunnelvizion, not Kolder.

## Not found / do not implement as "sourced"
- Pins/strings/photos on maps, scale-comparison overlays, paper-cut parallax maps, glitch/data overlays, one-idea-per-card rule: no accessible source. Original designs only; mark INFERRED.
- Marriott boiling lines / squash-stretch: nothing read. Standard route would be Wiggle/Roughen Edges/Turbulent Displace on a 8-12 fps step (INFERRED, common AE practice, unverified here).
- Ordinary Folk character/illustrative principles: transcript explicitly does not cover them; only process principles (item 7) and faux-3D/2.5D (Jorge: ~30 percent of the Webflow shots in Cinema 4D, rest AE gradients + faux-3D; Greg: 2.5D with Element for a few) were stated.
- Harris scripting: writes every word and visual direction on paper before editing (OBSERVED, Q&A) - candidate for "visual direction per script line" in the SPLICE87 treatment.

## Suggested priority for implementation
1. Funnel build order gate (7). 2. Sound-envelope cue templates with markers and tail clearance (11). 3. Marker-driven visual lead of 2-3 frames (8). 4. Delayed-bearing orbit (2). 5. Border double-stroke (5). 6. Textured-threshold dissolve exit (10). Then riser/silence/hit (12), foley layering (13), mix floors (14).
