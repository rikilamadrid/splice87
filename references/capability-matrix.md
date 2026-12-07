# Creative capability matrix

Updated after mixed-media studies in one production; an audit of editorial vocabulary and audio follows below. Status is specific to this workflow, not everything Premiere can do. Recheck exposed tools and source suitability; a documented recipe alone never upgrades a status.

- **D — Demonstrated:** a completed operation/export and cited readback or inspection prove the stated scope.
- **S — Supported, not demonstrated:** an existing method/tool can attempt it; the complete technique lacks reviewed production proof.
- **M — Manual assistance:** a documented Premiere/UI craft path exists, but this connector workflow has no demonstrated automated route.
- **A — Additional method:** the current renderer/connector lacks a necessary ingredient; do not install or invent a bypass.

Native cuts, clip timing, static Motion transforms and volume keyframes remain editable in Premiere. Rendered type/graphic movies are editable through their retained JSON/source assets, **not** as native text or individual graphic layers in Premiere. Capability does not establish artistic success, lawful asset access or source coverage.

## Evidence keys

| Key | Existing evidence |
|---|---|
| P | `references/premiere.md`: live Premiere 26.3 validation in a disposable sandbox project, with a recorded validation log. |
| K | `references/motion-kit.md`: kit tests (strict safe-area in both orientations, cue sheets, alpha hole, native_build package) and a gallery for director review; no production export yet. |
| G | `references/motion-design.md`: renderer alpha/colour/frame-accuracy tests and imported chapter card; one production's graphics manifest and opening-study exports/readouts. |
| S | One production's native timeline read-outs, independent review and screening QA: native cuts/framing, gaze/shape associations, mixed aspect ratios and checked H.264 exports. |
| H | One production's reference read-out, delivery record, corrected SDR reference export and creative review of opening studies: native HLG SDR Conform, not a final grade. |
| F | `references/footage-analysis.md`: metadata, cached analysis, duplicate candidates and local music/shot measurements; evidence limits documented there. |
| Y | Full films in one production: a YouTube cut (Cross Dissolve fade to black, Dip to White, player overlay, Play click), a YouTube audition (rendered photo sequences, collages, triptych, rotated roundel, rendered day speed ramps), a Reel (freeze on a downbeat). Exports passed `verify_export.py`; review used sampled frames and measurements. |
| X | Import tests in one production: agent-written FCP XML with exploded stereo tracks, Audio Levels keyframes, a Constant Power transition and pproTicks imported exactly; a re-imported Premiere picture XML kept Lumetri and Motion; SDR Conform was lost. |
| I | One long-form documentary production (private): a year of a Photos library catalogued from metadata, triaged from posters, fetched on demand from iCloud, probed, transcribed locally and deep-reviewed with the production versions of the media-intelligence scripts (osxphotos for discovery and export). The generalised scripts here are checked by `tests/test_media_intelligence.py` on synthetic fixtures, a fake PhotoKit helper and a fake `whisper-cli` only. |
| V | Two editorial studies in one production: a landscape study (22.2 s export) and a portrait study (17.4 s export), with native timeline evidence, sampled frames and local technical/audio measurements. Both passed technical QA with zero failures and warnings. Review used sampled frames and local measurements. Full-speed motion and heard sound quality were outside the review. |

Evidence keys describe proof held in that production; they are not required working directories for another harness. If proof is unavailable, retain the historical claim's scope and verify the wanted method on an authorised versioned study.

## Editing vocabulary

| Technique | Status | What is proved or still needed |
|---|---|---|
| Cut on motion; cut on action | S | P proves frame-addressed cuts; inspect action phase, direction and velocity at the actual join before claiming continuity. |
| Graphic/shape matches; visual motifs | D | S: architectural shape and gaze associations read in sampled frames; exact geometric seamlessness is not claimed. |
| Colour match cuts | S | P has measured Lumetri temperature adjustment; an intentional colour-to-colour cut requires its own frame pair. |
| Composition/perspective matches | S | Static position/scale is D under P; exact perspective transformation is not proved. |
| Eyeline matches | S | Gaze motifs in S are not proof of continuous eyeline geography; verify direction and subject. |
| Sound-driven cuts | S | Native placement/levels D under P; causal timing and audible quality still need the specific sound and review. |
| J-cuts; L-cuts; sound bridges | D | P verifies independent audio trimming. V adds original audio under photo boundaries with L/J bridges, supported by timeline readback and local audio measurements. |
| Foreground occlusion transitions; invisible cuts | M | Manual mask/continuity workflow; a genuinely full-frame occluder may permit a plain cut, but prove the actual boundary. |
| Motivated masks/reveals, rectangular graphic | D | G proves title mask/reveal and alpha composite; this does not prove tracked subject masking. |
| Tracked subject masks/reveals | M | Manual Premiere masking/roto path; connector automation not demonstrated. |
| Rhythmic jump cuts; parallel montage; contrast/juxtaposition | S | P proves rearrangement; S proves editorial juxtaposition, not every listed device or music timing. |
| Visual callbacks | D | V: the opening photograph returns beside a later photograph in the landscape study's keepsake ending. |
| Freeze frames | D | Y: Reel freeze on the downbeat (rendered). A native video→held-frame→video route remains unproved. |
| Selective speed ramps | D (rendered) / M (native) | Y: rendered day ramps in the YouTube audition. Constant `set_clip_speed` exists but is unverified live (P); native Time Remapping is manual. |

## Photography and mixed media

| Technique | Status | What is proved or still needed |
|---|---|---|
| Video-to-photograph; shutter photo sequence | D | V: the landscape study cuts from live action to its corresponding original photograph. The export and audio readback establish the photographed beat and mechanical accent placement. |
| Animated contact sheets; editorial layouts; layered photos | D | V: the portrait study builds a three-photo layout through staggered native placements. Continuous photo animation has separate evidence requirements. |
| Diptychs; triptychs | D | V: two-photo callback composition in the landscape study and an accumulating three-photo layout in the portrait study. |
| Polaroid/photographic borders; scrapbook/postcard treatment | D | V: bordered photographs and rendered type plates in the two exported compositions. |
| Animated cutouts | M | Supplied alpha cutout can be placed; creating a subject matte requires manual extraction unless another approved method exists. |
| Intentional portrait/landscape combinations | D | S verifies fit-height/crop choices and mixed aspect sources; this proves placement, not simultaneous collage. |
| Subtle photographic movement | S | Renderer image animation supported; native transform keyframes exist (`set_clip_transform time`, `add_keyframe`, `set_keyframe_interpolation`) but are unproved in an export. |
| Tactile paper/film textures | S | Lawful static/animated texture overlays can be placed; texture asset, subtlety and export need proof. |
| Incremental original-photo catalogue and video relationships | S | F supplies reusable metadata/cache principles; photo formats, IDs, EXIF and near-duplicate workflow require actual photo validation. |
| New photographic/mixed-media study | D | V: five selected original photographs were placed as individual editable Premiere clips across the two studies. Static placement and compositing are demonstrated. |

## Typography and motion design

| Technique | Status | What is proved or still needed |
|---|---|---|
| Cinematic titles; chapter/location labels | D | G: versioned rendered titles composited in landscape and portrait exports, with readable exit checks. |
| Expressive editorial type; kinetic typography | S | G supports stagger/scale/tracking/reveals; complex kinetic passage and its legibility are not yet proved. |
| Typewriter animation | D | V: sampled frames of the landscape study show stepped character reveal through the finished title. Timeline readback and local measurements support the timed original typing accents. |
| Handwritten annotations | S | K: the kit draws wobbling pen strokes, arrows, circles, underlines, brackets and boxes with a handwriting-style font (`annotate`, `document`); production proof and the look of the font on real footage pending. Supplied handwriting as image can still be placed. |
| Text integrated into scene | M | Simple negative-space placement is D via G; tracked depth, perspective and subject occlusion need manual compositing. |
| Type synchronized with movement/music/sound | S | Frame-accurate G and P volume/markers exist; actual chosen cue/gesture alignment must be reviewed. |
| Motivated graphical transitions | S | Graphic reveal is D, but a complete scene-to-scene graphic bridge needs its own export proof. |
| Animated route and journey maps (symbolic or actual routes) | S | K: `route_map` (base, highlight, markers, route, labels; relief graded per family). Production proof pending; routes are symbolic unless the path is given. |
| Globe-to-region zoom; region and border highlight | S | K: `globe_zoom`, `region_highlight` on Natural Earth. Production proof pending; borders are Natural Earth's. |
| Map window onto footage (animated transparent hole) | S | K: `map_window` movie with alpha hole, verified by alpha readback at small size; export over real footage pending. |
| Document focus: zoom to the sentence, highlighter, pen circle | S | K: `document`. Production proof pending. |
| Photo cards and stacks with settle and slow push | S | K: `photo_card`, `photo_stack` (print, polaroid, taped frames). Production proof pending. |
| Lower thirds, location cards, date ticker, chapter cards, counters | S | K: `lower_third`, `location`, `date_ticker`, `chapter`, `counter` in six style families. Production proof pending; legibility on real footage needs review. |

## Colour and sound

| Technique | Status | What is proved or still needed |
|---|---|---|
| Per-shot exposure/white balance and neighbour matching | D | V: basic per-shot Lumetri Exposure, Shadows, Temperature, Highlights, Contrast, Blacks and Saturation were read back and sampled export frames reviewed. Calibrated skin matching and selective HSL retain their own requirements. |
| HLG-to-Rec.709 technical conform | D | H: native SDR Conform on specified HLG sources; source-specific settings, no universal grade claim. |
| Skin preservation; intentional palette; film-inspired colour | S | Native correction ingredients; subjective skin/palette and cross-camera consistency need shot-level and export review. |
| Selective colour adjustments | M | Lumetri UI path exists; repeated property names/index changes and qualifiers require manual verification. |
| Controlled grain | S | Lawful texture overlay/effect route possible; neither renderer support nor aesthetic outcome assumed without proof. |
| Halation | A | Existing renderer lacks glow/blur; requires a separately approved/demonstrated method or manual effect stack. |
| Environmental sound; room tone; natural dialogue | D | P/S: sync and separate location audio preserved/placed; no semantic transcription or listening-quality claim. |
| Shutter/film advance; typing/clicks; footsteps; paper/page turns; transport | S | Native audio placement D; each effect's identity/licence, causal sync and mix require asset-specific proof. |
| Original mechanical accents for photographs and type | D | V: self-generated mechanical cues placed at selected photo and typing beats. Export measurements and timeline readback establish placement and levels. Listening review remains open. |
| Motivated whooshes; rhythmic accents; layered Foley | S | Placement/fades/keyframes D under P; physical plausibility and designed mix are not proved by tool success. |
| Music synchronization and musical breaks | S | P verifies phrase markers and volume keyframes; accurate beat estimate is not a heard musical interpretation. |
| Intentional silence | S | P verifies a measured deep volume dip; complete digital silence and its narrative effect require their own choice/test. |

## Audit — editorial vocabulary and audio

Checked against the connector's real tool schemas (`add_keyframe`, `set_keyframe_interpolation` with linear/hold/bezier/ease, `set_clip_transform` with `time`, crop, opacity and blend mode, `set_clip_speed` with `reverse`, `apply_transition` with alignment, `apply_effect`, `set_effect_property`, `get_keyframes`), the evidence keys above, `motion_render.swift` and the installed ffmpeg 8.1 (`xfade` with 50+ transitions, `minterpolate`, `gblur`, `noise`, `reverse`, `tpad`, `zoompan`, `adynamicequalizer`, `deesser`, `afftdn`). Premiere was not touched for this audit, so the video transition list (`get_effects_list`) was not re-read. Routes are defined in `editorial-vocabulary.md`.

**Headline:** cuts, dissolves, dips, static framing, rendered compositions, photo sequences, freezes, rendered ramps and editable per-clip audio (levels keyframes, crossfades) are demonstrated. Eased Motion keyframes (push-ins, pull-outs, reframes) and native speed are supported by real tools but not yet proved in an export. Grain, halation, shape and blur transitions are renderable but unused. Tracked masks, subject mattes, depth parallax and optical-flow retiming are unavailable.

| Level | Techniques |
|---|---|
| **Demonstrated** | hard cuts, match and graphic cuts, J/L-cuts, Cross Dissolve, Dip to Black, Dip to White (Y); static scale/position/crop (P, S); photo sequences, diptychs/triptychs, collages, animated postcards, contact-sheet layouts, interface graphic, typewriter (V, Y, G); freeze on a downbeat (Y); rendered speed ramps (Y); Audio Levels keyframes, Constant Power crossfades and pproTicks through agent-written XML (X); connector volume keyframes and J/L trims (P); Lumetri and Motion surviving a Premiere XML round trip (X) |
| **Supported, unused** | `set_keyframe_interpolation` (ease/bezier) on Motion and Opacity; `set_clip_speed` constant speed and `reverse`; opacity and blend modes for double exposure; Lumetri saturation 0 for black-and-white; crop for aspect-ratio shifts; Gaussian Blur keyframes via `set_effect_property`; `alignment: start|end` transitions |
| **Needs composition or keyframes** (method exists, needs a planned build and export proof) | push-ins, pull-out reveals, digital pans and animated reframing, punch-ins, motion matching across a cut, frame expansion to full screen, zoom transitions between compositions, evolving triptychs with staggered zooms, Motion keyframes written into XML (import of keyframed Basic Motion from an agent-written XML was under test at the time of the audit) |
| **Renderable** (R route, not yet used) | xfade shape wipes (circle, rect, radial), blur/luma/exposure transitions, grain, halation and restrained leaks, `zoompan` moves on stills, reverse and stutter, static hand-made masks for text behind a fixed occluder, black-bar aspect mattes |
| **Unavailable** (say so) | tracked masks and rotoscoping, subject mattes (text behind moving people), true depth parallax from a single image, Premiere optical-flow time interpolation and Time Remapping ramps through the connector (Time Remapping stays manual, M), audio plug-in parameter automation through the connector (do corrective processing on local extracts instead) |

Audio route notes: corrective EQ, de-essing, noise reduction and transient control are done in ffmpeg on local extracts (R), then placed as editable clips with levels and crossfades (X/N). Premiere audio effects (`apply_effect` on audio clips) are callable but their parameter names and results are unverified.

## Subject, framing and action tools (1.1.0)

Validated in two personal productions (Premiere 26.3, macOS). The scripts and their logic are covered by synthetic tests (`tests/test_production.py`); the production evidence stays with those productions.

| Capability | Status | Evidence and limits |
|---|---|---|
| Intent → plan → FCP XML with stack tiles, J-led sound, delayed picture, peak cap, music ducking (`edit_build.py`) | **Demonstrated** | full YouTube (about 100 shots) and Reel builds imported and exported; positions applied natively because XML centre is unreliable |
| Shot-by-shot render match and edge scan (`render_match.py`) | **Demonstrated** | caught a sideways clip that `verify_export.py` passed (r −0.09 against 0.96–0.99); asymmetric crops and keyframed positions modelled |
| Source-duration validation (`edit_build.py --validate`) | **Demonstrated** | an out-point past the media end had rendered black |
| Keyframed Position with ease (`set_clip_transform time` + `set_keyframe_interpolation ease`) | **Demonstrated** | reframes with at most four keys; read back with `get_keyframes` |
| Subject-aware reframing and whole-shot coverage (`frame_track.py`, `vision_dense.swift`) | **Demonstrated** | 16 of 46 portrait-in-landscape crops recomposed after the coverage check |
| Per-window subject verdicts and cut QA (`subject_qa.py`, `vlm_client.py attrs`) | **Demonstrated** for attributes | identity recognition by VLM or embeddings is **unreliable** and not offered |
| Audio-event discovery (`sound_events.swift`, `action_events.py`) | **Demonstrated** | hundreds of cheer events in a season of sports clips; events are candidates, verified by picture |
| Sports montage run, triptych on makes, cheer lift with music dip | **Demonstrated** (craft) | one production; `action_events.py --draft-run` drafts the run |
| Eyeline and cutaway search (`vlm_client.py scan`) | **Supported** | answers consistent across frames in two clips; always "VLM-supported, director to confirm" |
| Polite shared VLM client | **Demonstrated** | two productions on one server; error answers retried |
| `motion_render.swift` arc layer | **Unavailable** | a progressive circle was drawn from many line segments; an `arc` layer is deferred |

## YouTube archive and remastering (1.2.0)

| Capability | Status | Evidence and limits |
|---|---|---|
| Google Takeout ZIP preflight and local import (`takeout_import.py`) | **Implemented; synthetic fixtures** | ZIP structure/CRC, path safety, storage budget, checksums, byte deduplication, metadata and resume tests in `tests/test_takeout.py`; actual production inventory and unresolved assets must be reported separately |
| Standalone visual film library (`archive_catalogue.py`) | **Implemented; local HTML** | `tests/test_catalogue.py` covers generation and safety; local previews depend on browser codec support; collections derive from available metadata |
| URL discovery/search/recommendations (`yt_archive.py`) | **Tested offline** | Mock yt-dlp and Data API; cached metadata and ranking proxies; not emotional/story assessment |
| Authorised acquisition/source recovery (`yt_acquire.py`) | **Implemented; synthetic tests and historical smoke record** | Channel-scoped acquisition authorisation, provenance, fingerprints and verification; no browser cookies or sign-in bypass |
| Technical assessment, three-mode plans, FFmpeg previews (`remaster.py`) | **Tested on synthetic media** | Measured proposals and labelled previews; full original analysis and human creative judgement still required for a chosen film |
| Premiere remaster package | **Generated, not live-verified end to end** | FCP XML/apply lists validated offline; connector application needs project identity, leases, checkpoints and readbacks |
| Original/edition relationship | **Manifest fields and documented workflow** | `editions` and `production_status` preserved on import; verified edition registration is deliberate, not an automatic approval command |
| Publishing package | **Documented production gate** | Master, editable project, real-frame covers, text, rights and QA; no automatic upload |
| Official OAuth account access/upload | **Not implemented** | Optional API-key public discovery is separate; Takeout requires no account connection |
| Browser-only archive proxies (`scripts/archive_previews.py`) | Tested on synthetic media | Source-hash-verified H.264/AAC navigation copies, cached; original unchanged. No live browser guarantee. |

## Film Vault (1.3.0)

| Capability | Status | Evidence and limits |
|---|---|---|
| UUID/mount/marker registration and disconnect protection (`vault.py`) | Implemented; synthetic failure tests | Real volume identity and write checks must be recorded in each local migration report; no substitute mount directory |
| Copy-first archive, SHA-256 verification, conflict-safe resume and restore | Implemented; synthetic round trip | Relative payload tree, internal links and explicit exclusions; archive/verify/restore never delete or rewrite projects |
| Offline Premiere dependency report | Implemented; read-only XML/gzip scan | Finds stored paths; does not prove final-sequence closure, external dependency consolidation, relinking or live reopening |
| Incremental Takeout (`takeout_batch.py`) | Implemented; focused test scope | Stable completed parts, integrity checks, cross-part metadata and expected-part accounting; partial downloads remain untouched |
| Unified local vault portal (`vault_catalogue.py`) | Implemented; generated local HTML | Production and historical-film links; codec/browser playback and visual QA reported separately |
| Offline Premiere relink of a restored copy (`vault.py relink`) | Implemented; synthetic gzip/plain XML fixtures | Rewrites path prefixes in a new `.prproj` copy only; reports rewritten/unmatched/relative references; **not reopened in Premiere** |
| Local storage reclamation (`vault.py reclaim-plan` / `reclaim-apply`) | Implemented; synthetic tests | Plan lists only files byte-identical (size + SHA-256) to a verified envelope; excludes `.prproj` files, auto-saves and media referenced by scanned projects unless `--include-project-media`; apply needs the keyed plan token, re-verifies the vault copy then the local file and its stat immediately before each move, moves to the source volume's Trash (`--trash-dir` to choose), skips cross-device files, deletes only with an explicit `--permanent`, journals every action. Not yet run on a real production |
| Operations journal and resume (`vault.py ops`) | Implemented; synthetic tests | `vault-operations.jsonl` beside the vault config; lists interrupted and failed operations |
| Incremental Takeout into a vault envelope, cross-part metadata, persistent part tracker | Implemented; synthetic multi-part ZIPs | Later metadata-only parts reconcile earlier films; conflicting values are recorded and not applied, and a record whose video ID or filename conflicts contributes nothing; checksum duplicates across parts; resumes after interruption |
| Local-space recovery | Deliberate approval gate | Exact logical candidate bytes; physical APFS recovery is an estimate until measured; removal only through `reclaim-apply` after approval (Trash by default) |
| Independent backup and live Premiere recovery | Separate work | A vault on one external drive is not an independent backup; reopening must be tested in the intended editing environment |

## Media sources

| Capability | Status | Evidence and limits |
|---|---|---|
| Apple Photos import (`photos_import.py`, optional osxphotos) | **Implemented; mocked osxphotos** | Selection, window guard, iCloud download flags, size check against the library, SHA-256 manifest, read-only files, no overwrite and idempotent re-runs in `tests/test_photos.py`. The same command sequence was run by hand in one production (osxphotos 0.78.1); the script itself has not yet run against a real library |

## Creative structures and finishing (unreleased)

From one personal production (Premiere 26.3, macOS), director-approved; the code is covered by synthetic tests.

| Capability | Status | Evidence and limits |
|---|---|---|
| Counting structure in a vertical film (1 single → 2 bands → 3 bands → 2 × 2 tiles, one cell each, looping) | **Demonstrated** (craft) | one Reel; `layouts.py count_structure` lays it out against cue markers |
| Motivated collages (complements, same gesture months apart, anticipation → action → reaction, event triptych, four seasons) | **Demonstrated** (craft) | replaced isolated vertical plates in a 16:9 film; `layouts.py` |
| Seasonal grounds and a ring-of-the-year motif, small-capital dates | **Demonstrated** (craft) | grounds via chapter `paper`; the ring was drawn from line segments (no `arc` layer yet) |
| Track allocation for overlapping cards and sound (`edit_build.py`) | **Tested** | the overlap problem was observed after import and fixed natively; the allocator is tested on synthetic XML, not yet imported |
| Eased-key margin (`frame_track.py --key-margin`) | **Demonstrated** | black rows from an eased overshoot disappeared with keys ≥ 25 px inside the limit |
| Offset scan (`render_match.py --offset-scan`) | **Tested** | the manual procedure separated motion from framing in production; the option is tested on synthetic media |
| Clip Level scale (linear × 10^(−15/20)), duplicate keys with `set_effect_property` | **Verified** | read back in production |
| Connector preflight and single-operator stdio client (`session.py preflight`, `premiere_client.py`) | **Tested** | fake MCP server in CI; the client is generalised from the operator client used in production |
| Storage preflight, policy tiers and gate, vault-first placement, relocation, inventory and hygiene (`storage.py`, `storage_relocate.py`) | **Tested** | synthetic files in CI; the relocation procedure is generalised from a production run that moved 115 files (37 GB) to the vault with verified links and no SHA-256 mismatch |
| Mandatory production startup (`session.py startup`): active project named, deny-list refusal, exclusive Premiere lease verified | **Tested** | fake MCP server in CI; the lease step is tested in-process with the harness identity stubbed (no harness in CI); the same three checks were run by hand at every production start |
| Native build: package photos, `freeze_at` stills, crop keyframes, motion re-basing, track-name sanitising, per-clip safety limiter | **Tested** (behaviours **verified** in production on 26.3) | generalised from the production builder; tested against the fake server |
| Native plan build (`native_build.py`): linked-half removal, cover-fit from Premiere's dimensions, Lumetri by index, tiered track allocation, readback | **Tested** (behaviours **verified** in production on 26.3) | generalised from a production builder; the skill's script is tested against a fake server, not yet re-run live |
| Native gain-only finish (`native_finish.py`), Hard Limiter and Level scales (`premiere_levels.py`) | **Tested** (scales **verified** in production) | conversions tested; export/measure/offset loop tested with a fake export |
| Required export audio measurements (`verify_export.py`, `native_finish.py`) | **Tested offline** | synthetic export QA and failure injection; native gain and publication guards exercised with the fake Premiere connector |
| Native sequence retention at validated checkpoints (`native_retention.py`, issue #67) and the file hold that follows it (`retention.py checkpoint`) | **Fake-connector-tested** (not verified, not native-tested) | fake MCP server in CI: per-film and per-format keep rule, ambiguous, nested, active, approved and interrupted cases, storage guards, journal, readback and recovery from the pre-retention copy; no real Premiere run yet (`references/native-acceptance-plan.md`, step 15) |
| HLG through XML import needs SDR Conform | **Verified** | measured on the export before and after |
| Independent final audio master (`independent_build.py --master`, `audio_master.py`) | **Tested offline**, one synthetic end-to-end run | static gain, true-peak shortfall, opt-in limiter, refusals and bit-exact video on ffmpeg fixtures; one 16 s melt render mastered −26.6 → −16.6 LUFS; never on a real film yet |
| Audio-only pre-mix measurement (`export_audio` + `audio_qa.py`) | **Demonstrated** | located the clips over −2 dBTP before the picture render |

## Media intelligence

Scripts and methods from `references/media-sources.md` and `references/media-intelligence.md`. **D** means the production version did the job under I and the generalised copy passes its synthetic tests; **S** means synthetic tests only.

| Capability | Status | What is proved or still needed |
|---|---|---|
| Persistent catalogue: stable ids, rediscovery, change detection, run log, `probe` | D | I; synthetic tests for ids, idempotent rediscovery, change resets. Deleted assets are not detected. |
| Apple Photos metadata (osxphotos query: people, albums, labels, sound labels, previews) | D | I. Optional enrichment now; needs Full Disk Access. |
| Photos discovery from the shared PhotoKit index (no osxphotos) | S | New on integration; fake helper only. Dates in this Mac's time zone unless enriched. |
| On-demand iCloud originals as read-only managed copies | D (osxphotos PhotoKit export) / S (`photos_kit export`) | I used osxphotos' export. The unified `photos_kit export` path (temporary name, size check, 0444, atomic rename, gate, floor, resume) is tested with a fake helper; its refusals are tested on the compiled helper; never run against a real library yet. |
| Folder source, `posters`, manual holds and releases, `evidence`, `dupes` | S | Synthetic tests only. |
| Poster triage sheets, codes, triage notes and fetch priority | D | I; synthetic tests for codes, privacy filter, priority, idempotent re-import. One frame per asset: hints, not selections. |
| Subject roles, recording window, event exclusions, coverage report | D | I; synthetic tests. Roles from posters are hints; identity needs deep review or the director. |
| Local multilingual transcription (whisper.cpp) | D | I on real speech; parsing, flags, caching and the shared model discovery tested with a fake `whisper-cli`. Confirm lines by ear. |
| Labelled contact sheets, adaptive deep sheets, visual-note caching | D | I; renders on macOS in tests. Deep review is sampled frames, not motion or sound. |
| Local status dashboard | D | I with production paths; configurable title and paths synthetic-tested. |
| Reference conformance gate (`reference_gate.py`, `--self-check` against a blueprint) | S | Synthetic fingerprints and ffmpeg colour-bar clips with known cuts only; not yet run on a production export. Intent brief (declared divergence, undeclared MISS), TOO-CLOSE copy guard and grammar extraction are interpretations of timing and level numbers. Measures resemblance to a reference, never quality (`references/creative-reference.md`). |
| Local visual search: Vision taxonomy labels, multi-concept ranking, feature-print similarity and duplicates, scene-change keyframes, a library index across productions (`visual_search.py`) | D (public-domain and synthetic images) / S (a personal library) | Run for real on macOS with one public-domain photograph, its crops and re-encodes, and synthetic clips in a folder and a synthetic production. `boat`, `water`, `building` and "boats on the water near buildings" ranked the right frames, one keyframe was kept per shot, a byte copy grouped as exact, a re-encode as near (0.42), and a move and a disappearance were tracked (`docs/evidence/visual-search.json`). Label-vocabulary search, not open-vocabulary. Confidences are low. Words with no label fall back to contact sheets. Incremental update, holds, dedup and ranking are tested with a fake helper. |
| Dialogue search, deep-review importer, face or person recognition | A | Not provided. Photos People names are metadata only; identity comes from visual evidence or the director. |

## Promotion rule

Upgrade only the demonstrated scope: record project, sequence ID/version, export, source/spec paths, readback, relevant frame/audio measurement, and reviewer limitations. A pristine export can prove technical execution while leaving motion smoothness, sound quality or emotional effect unassessed. Preserve unsuccessful tests and prior previews in the archive; never advertise documentation as an operational technique.

