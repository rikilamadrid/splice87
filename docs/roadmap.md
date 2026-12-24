# Roadmap

No dates. Things move up when they have been used in a real production, generalised, tested and documented.

## Available today

Everything in [Capabilities](capabilities.md): the 13-stage workflow, native Premiere editing through prmcp, footage and music analysis, motion graphics on macOS, sound mixing with the audio gate, platform versions and verified exports.

SPLICE87 Studio, the local visual catalogue (`scripts/studio.py`), is released in 1.14.0.

## Next: Adobe applications

Premiere stays the main production environment. The [Illustrator plate builder](../references/creative-lab/film-school/motion-lab.md#illustrator-plates) is experimental. The following ambitions still need end-to-end production evidence.

- **After Effects, Illustrator and Photoshop**: native creative assets (map and title templates, cover and thumbnail
  layouts, photo treatments) produced from the same per-film art direction the motion kit uses, through the simplest supported adapter and a per-application single-operator lease.
  The [Phase 3 candidate](adobe-continuation.md) has typed AE/PS packages and a native verified synthetic PSD;
  AE rendering and automatic AME queue control remain unverified/incomplete.
- **Cross-application workflows**: a graphic designed in Illustrator or animated in After Effects placed in the
  Premiere edit, with its editable source counted as a required dependency by `cleanup.py`.

## Future creative ambitions (moved from issues on 2026-12-11)

These are directions, not open work. Each becomes concrete work only when a production needs it or the director starts it.

- **Animation Studio (from #102).** Phase 2 is an editable six-second two-shot Blender study (model sheet, pose and expression library, prop and contact, clean-copy revision, three brief-blind viewers). It waits on the director's go/no-go and choice of art treatment (Transit Ink, Paper Weather or Blue Hour). Later phases: human-recorded dialogue and casting (3), a 24–30 s cinematic short (4), a second short with the same character and a native reopen after an asset upgrade (5), live Pathfinder delegation once production is repeatable (6), and the "Wind-Up Seed" creative benchmark. The software gates for all of these already ship: `animation_gates.py`, `commission.py`, voice casting and `performance2d`.
- **After Effects equivalents of the kit recipes (from #50).** Native AE versions of the dissolve exit, orbit and double stroke, plus AE GUI reopen and edit-after-reopen of the text exits and photo compositions. The AE GUI reopen of the fade composition crashed After Effects 2027 natively (campaign evidence). Revisit when a production needs AE-editable deliverables.
- **Creative Lab looks leaving experimental (from #50).** The riso, pixel, CRT, glyph, light-table and pop-up looks, the backdrops and the comic page stay `experimental` until the director accepts them in a production. Founder acceptance is tracked in #112.

## Deferred by founder decision (#112, 2026-12-12)

- **Independent-route pilot film.** One real film on Kdenlive/MLT or FableCut. Kdenlive 26.08.3 works with SPLICE87 1.32.0 and later (`references/backends/kdenlive-mlt.json`). Start it when a short, low-stakes film suits it.
- **Director-run guided hand-off.** Run the next suitable new production end to end through `splice.py run` / `approve`. The native route already passed with a synthetic operator (#63).
- **Animation Studio Phase 2.** Deferred (see Future creative ambitions). Existing animation productions continue.
- **Comedic audiovisual beat (Lab study S9).** Flagged in the founder's ear check; the setup–silence–smash-cut treatment is not accepted yet. Revisit when a production needs a comedic beat. The gesture whoosh and visual lead, and studies S5, S6 and S8, were accepted.

Also decided in #112: sound acceptance and Creative Lab acceptance through approved, delivered films; the occluded place-name title moves clear of the landmark; the new looks, backdrops and comic page stay experimental.

## Released in 1.14.0

SPLICE87 Studio. See [1.14.0](releases/1.14.0.md).

## Released in 1.13.0

Media intelligence (one Apple Photos subsystem, catalogue, triage, transcription) and final-products archiving. See [1.13.0](releases/1.13.0.md).

## Released in 1.12.0

SPLICE87 identity, safe production cleanup (version approval, closeout with three retention profiles, verify and
recover) and a short README. See [1.12.0](releases/1.12.0.md).

## Released in 1.1.0

Production capabilities from two personal productions: per-window subject verdicts with protected director corrections and a subject QA for whole cuts, whole-shot visibility and subject-aware reframing, sound-event discovery of moments, action montages, eyeline and cutaway search with a polite local VLM client, the intent-to-XML builder with source-duration validation, and shot-by-shot render matching with an edge scan. See the [changelog](../CHANGELOG.md).

## Released in 1.2.0

YouTube Archive & Creative Remastering: archive discovery, search and recommendations, source recovery by
fingerprint, authorised acquisition with provenance, measured assessment, faithful / creative / director's-cut plans,
FFmpeg previews, Premiere packages and social editions. See [YouTube Archive & Creative Remastering](youtube-archive.md).

Next for it: live verification of the remaster apply list in Premiere (and a helper that applies it step by step),
subject-aware vertical recomposition by default on macOS, chapter cards rendered automatically, caption download into
dialogue search once local transcription lands, and audio fingerprints robust to re-mixes.

## Released in 1.3.0

Film Vault: registered external archive volumes with UUID and marker checks, copy-first archive, SHA-256 verify and
restore, offline `.prproj` relinking of restored copies, verified local reclamation through the Trash, an operations
journal, and incremental multi-part Takeout ingestion into vault envelopes. See [Film Vault](film-vault.md).

Next for it: a schema-2 library page across all collections with a local mirror, a live Premiere reopen check of
relinked projects, and a non-hard-link publication fallback for drives without hard links.

## Released in 1.10.0

The mandatory delivery package (`delivery.py check`, required for Approved), frame candidates ranked by
sharpness, cover and thumbnail composition with safe-area sidecars and previews, and contact sheets.

Next for it: face-aware candidate scoring from the reframing detections, and text measurement from the renderer
instead of declared text boxes.

## Released in 1.9.0

Multi-person selfie and subject-aware 16:9 ↔ 9:16 reframing (hold, split, cut on beats, punch-in, letterbox; no
subject out of frame beyond a limit, no pans) in the native-builder plan format, and a concert continuity advisory.

Next for it: shot labels (performer, audience, reaction) proposed from the detections, and the reframe plan merged
into a deliverable's plan automatically.

## Released in 1.8.0

Evidence-based song identification (a validated song manifest with status, confidence and typed evidence; local
whisper.cpp lyric matching against caller-supplied lyrics) and a song-title consistency check across sequences that
`native_finish.py` runs before export.

Next for it: melody and audio-fingerprint evidence helpers, so a second evidence type can also be measured.

## Released in 1.7.0

The production lifecycle (Active → Editing → Review → Approved → Local cleanup → Archived) with vault-verified guards,
cleanup exceptions, protected productions and a startup note for finished productions still on local storage; the
whole test suite passing in one process.

Next for it: a reclaim plan generated from the lifecycle guard's comparison, so Local cleanup proposes exactly the
files it verified.

## Released in 1.6.0

Storage management: the mandatory storage preflight, configurable tiers with a gate on every disk-intensive entry
point, vault-first placement and verified relocation, inventory and hygiene reports.

Next for it: a live relocation of a finished production from the skill's copy, and a vault-side cleanup of
relocated intermediates once their productions are archived.

## Released in 1.5.0

The mandatory production startup (`session.py startup`: active project named, deny-list refusal, exclusive Premiere
lease verified), the native builder's package photos, stills, crop keyframes and per-clip safety limiter, and the
concert-first editing principle.

Next for it: a live re-run of the skill's `native_build.py` in production (its behaviours were verified with the
production builder it generalises), and read-back of transforms, crops and effect values.

## Released in 1.4.0

Connector preflight as a mandatory production-startup step (`session.py preflight`: live `get_status`, denied-tool
refusal check, modal-dialog timeout diagnosis), the single-operator stdio client `scripts/premiere_client.py`, and the
creative structures, layouts, window search and typography techniques from two productions.

Next for it: photocopier, editorial grid and split-flap techniques (reserved in `references/creative-structures.md`
§7), once validated in production.

## Next (deferred from 1.1.0)

- An intent language for paper edits (lengths in bars of each chapter's cue, fixed structural anchors, date order between anchors, laugh in-points from sound events), generating `edit_build.py` intents.
- Reverse-mapping an existing edit to its sources (feature-print vote plus a fine correlation refine), so "keep the best of the previous cut" becomes a measured retention number.
- Shared originals between sibling productions: APFS clones (`cp -c`) of originals another project already fetched, read-only, and importing that production's subject roles for overlapping assets read-only.
- Placeholder-safe matching of a Finder selection to a photo library by metadata only, so cloud placeholders are never read.
- An `arc` layer for `motion_render.swift` (progressive circles without line-segment workarounds).
- An as-applied manifest written by `edit_build.py`: builder positions, `frame_track.py` reframes and band crops merged into one apply list that `render_match.py` reads directly.
- Session status that shows holder activity and lease age, warns about a Premiere lease held while Premiere is closed, names the connector's listener and client, records handoff requests and per-project consent scopes, and notices a session started outside the project root.

## In development (planned for the next minor release)

These are being built in a long-form documentary production (a personal film that grows over a year, with long and short companion films):

- **Media-source adapters**: Apple Photos discovery by place and person beyond the osxphotos enrichment, and retrieving only the originals a finished cut uses.
- **Dialogue discovery**: a dedicated search over transcripts for moments (laughter, a phrase, a name) that jumps to the timecode (today: `media_catalog.py query` on `segments`).
- **Deep-review import**: a small importer for deep-review notes and moments, instead of hand-written rows.
- **Deleted-asset detection** and re-keying after a Photos library moves.

Released in the media-intelligence update (Unreleased): the persistent media catalogue with stable ids and incremental ingestion, on-demand iCloud originals through the one PhotoKit helper, adaptive deep sheets and labelled contact sheets with visual-note caching, local multilingual transcription with whisper.cpp (uncertain words flagged, transcripts cached per asset), and the processing policy with privacy holds (`references/media-sources.md`, `references/media-intelligence.md`).

## Planned from the 2026 family-film production (documented in references, not yet code)

- `scripts/ink_pool.py`: render the local ink pool, contour and optical-weight layers from a glyph alpha with ffmpeg.
- `scripts/readability.py`: un-composite, phone-scale APCA/WCAG, per-frame worst case and Vision OCR proxy, plus a union alpha bounding-box tool.
- `scripts/count_reveal.py`: panel-synchronised counting graphics and accents JSON from a timing table, with a face-zone tabulation helper.
- `scripts/mix_envelope.py` and `scripts/stem_mix.py`: the duck and carve envelope, harvested accents, stems that sum exactly, the gain step and the linked 4×-oversampled safety limiter, with a keyframe export.
- `scripts/music_source.py`: offline checksum verification and source records for licensed recordings.
Each needs synthetic-fixture tests before merging.

## Experimental

- Codex as the editing harness (adapters exist; not yet exercised end to end).
- Planned `scripts/cover_render`: generic cover generation (candidate-frame scoring with Vision face quality, face-region sharpness and aesthetics; typography overlay in the film's type; readability check with clearance, WCAG/APCA contrast and OCR at phone and grid-tile size; grid-safe zones), generalised from a production generator. Needs synthetic-fixture tests.
- `thumb_render.swift` for thumbnails from the publication spec (the spec exists; the renderer does not).

## Follow-ups from review

- Lifecycle: an Archived transition when the local folder is missing (an unplugged drive).
- `relink_mount`: backups of the vault-side manifests and lifecycle records, and an atomic apply.
- `_protected_checker` in `vault.py` catches a broad `Exception`; narrow it.
- `vault.py` and `lifecycle.py` import each other lazily and so carry a second `VaultError` class; untangle.
- Delivery: `not_applicable` accepts any string; require a reason from a short list.
- Delivery: `creative_review` independence is self-declared, not verified.

## Future exploration

- Other editing applications through their own connectors (e.g. DaVinci Resolve, Final Cut Pro via FCPXML).
- Windows support for the Premiere workflow.

## How a capability moves from a production into a release

1. It is built and used in a real production, under that production's permissions.
2. It is generalised: private paths, names, media and permissions are removed, and options replace assumptions.
3. It gets tests that run on synthetic fixtures, documented installation, dependency detection and a graceful fallback when absent.
4. It arrives as a pull request that updates the compatibility matrix, the integrations page, this roadmap and the changelog.
5. It ships in a release whose notes say what was verified and how.


## After 1.11 (visual intelligence)
- Run the demonstration's Premiere build (`native_build.py` from its plan) once the connector panel is open, and upgrade the capability-matrix rows from S to D with that evidence.
- Rotated maps (journeys that run east–west in vertical), Web Mercator for city-scale maps, and lawful vector data below 1:50m.
- A "pull-quote" component for documents in vertical (a typed excerpt instead of a page crop).
- Kit: photo-card frames that differ more across families; the scrim still reads as a soft block on some titles.
- Creative pulse: an optional scheduled `creative_pulse.py status` reminder (only if the director asks).
