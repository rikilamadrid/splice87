# Creative Lab research record — 2026-12-05

What was actually inspected for the Creative Lab, what it established, and what it did not. Labels: **observed**
(seen on a fetched page, document or LICENSE file), **inferred** (standard craft or deduction, not a claim about a
creator). Timing numbers in the implementations are inferred starting points, tuned by eye on rendered frames.

## Access, stated plainly

| Reference | What was inspected | Result |
|---|---|---|
| Ben Marriott (YouTube) | Channel page | Consent wall: no video, chapter or transcript readable. Nothing is attributed to him. |
| Johnny Harris (YouTube) | Channel page; a third-party transcript digest of "How I Make My Maps" (2020); an Adobe community thread | Channel blocked. The digest is a chapter outline only; the forum thread is speculation. |
| Daniel Schiffer (YouTube) | Channel page; searches | Blocked; no reachable source named his work. Sound techniques come from generic sources. |
| Sam Kolder | samkolder.com | Shop and presets only; no technique content. Transition conditions come from a generic whip-pan article (Fstoppers). |
| Ordinary Folk | Instagram; ordinaryfolk.co; one interview page | Instagram unreadable; the site lists projects only. Coverage is thin. |
| ILLO | illo.tv and four case studies | Readable, but the site states its content is not permitted for AI use. Nothing from it is recorded or used here. |
| Motion Canvas | Repository, LICENSE, docs (rendering, tweening, flow, signals, layouts) | MIT (observed). Rendering is editor- and browser-driven; no official headless CLI found. |
| MapLibre GL JS / Native | Repositories, LICENSE files, flyTo and terrain docs | GL JS BSD-3-Clause, Native BSD-2-Clause (observed). |
| Spotify Pedalboard | Repository, LICENSE, README dependency notes | GPL-3.0 (observed), bundling GPL or dual-licensed JUCE, VST3 SDK, Rubber Band, FFTW, LAME. |
| Data licences | Natural Earth terms; OSM copyright; OpenFreeMap; Protomaps docs; Tilezen terrain attribution; AWS Copernicus DEM registry | See licensing below. |
| Sound construction | Krotos article on whoosh construction | Layering, volume curves, filter sweeps, peak alignment (observed). |

Instagram, YouTube video pages and several tutorial sites (403) could not be read. A future pass through the official
player, by a person, could verify the creator-specific claims; until then none are made.

## Principles extracted (all generic craft; implemented originally)

- **A title is one contract: in, hold, out.** The exit answers the entrance — mirror for closure, pass-through for
  momentum, soft for memory — and layers leave in a deliberate order. Implemented: `scripts/motion_lifecycle.py`.
- **Stagger is a spread, not a delay per item.** Cap the total spread so the last unit still moves (inferred;
  Motion Canvas `sequence()` semantics observed). Implemented in `stagger_for`.
- **Easing discipline:** expo/quart out for arrivals, cubic in for exits, springs only for settles (inferred).
  The kit already carries per-family eases; the lifecycle adds tone-specific exit eases.
- **Maps: one camera moves everything** (anchor transform), reveal order base → highlight → markers → route → labels,
  geography carries the story and routes are never invented (digest outline and existing SPLICE87 research).
- **Transitions have source conditions.** A whip needs a real pan or tilt in the same direction on both sides, fast
  movement, natural motion blur and similar brightness (observed, Fstoppers); a speed ramp needs continuous motion and
  no speech; a match cut needs a real match. Implemented: `scripts/transition_select.py`.
- **Sound leads picture:** a whoosh starts 4–8 frames before the cut and peaks on it; impacts land on the frame;
  silence before a hit makes it land (generic sources, inferred timing). Implemented: `scripts/sound_plan.py`.

## Licensing decisions

- **Pedalboard: not a dependency.** GPL-3.0 cannot be imported into this MIT skill without GPL terms applying to the
  combined work. ffmpeg filters (equalizer, highpass/lowpass, afir with generated impulse responses, aecho,
  acompressor, alimiter) and the existing `sfx_synth.py` cover the needs.
- **Motion Canvas: not a dependency.** MIT, but it would add Node, Vite and a browser for what the JSON renderer
  already does. Its ideas (easing set, springs, sequence semantics) are ported, not its code.
- **MapLibre: not now.** BSD-licensed and acceptable as an optional backend later, but only justified for deep-zoom
  OSM tiles or lit 3D terrain. Natural Earth (public domain) stays the default; OSM-derived data needs ODbL attribution
  on screen or in the credits; terrain tiles need per-source credit; Copernicus DEM is free under its own licence.
- No creator's templates, presets, compositions, palettes or assets are copied. No sound or image assets are bundled.
