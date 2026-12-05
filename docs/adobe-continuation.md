# Phase 3 Adobe continuation

Owner: Phase 3 engineering harness. Primary harness owns integration, releases, Studio, PhotoKit, archival policy and global installation. Baseline v1.12.1. Branch `feat/adobe-core`; isolated worktree. Shared private coordination is authoritative for application access.

## Implemented candidate

- Typed AE recipe packages: kinetic type, masked lower third, symbolic route path, text/camera depth. Native save and queue code plus measured readback callback; no overwrite, no active-project replacement, regenerate-before-run.
- Typed PS editorial cover: six authored editable layers (seven total with the transparent base), save/reopen, PNG, independently checked file headers, C2 dependency sidecar. One synthetic native cover successfully verified and visually inspected.
- Shared application operation lock and persistent uncertain lease; uses registered session identity. Root operator only. `session.application_lease_path` preserves Premiere path.
- Native AE queue renderer with source/project binding, forced output, conservative storage reservation, metadata/alpha-format/full-decode QA. Not natively demonstrated yet.
- Durable delivery journal for externally observed AME jobs, independent QA and interruption/freshness handling. No automatic AME submission or progress control.
- Studio registry entries and palette/display-font mapping from existing art direction.

## Resume order

1. Read private coordination and root application lease(s). Do not clear an uncertain lease by age/PID. AE's initial synthetic request timed out; inspect actual app/project/dialog before any follow-up. Never replay that package blindly; its generated source has since received review fixes.
2. Once the director confirms AE ready and previous request is resolved, build a **fresh** synthetic version. Record the diagnosed outcome when releasing the old operation lease. Test native creation/readback, native reopen (still missing), aerender, frame content, alpha content and motion across the full duration.
3. Exercise remaining AE recipes one at a time; don't replace the active AEP automatically. Coordinate manual project closure or implement a separately reviewed own-fixture lifecycle before switching.
4. Extend PS into actual masked photo assets/treatments and demonstrate output. Current geometric cover does not establish those capabilities.
5. AME automation needs a host adapter with durable async lease ownership, event IDs, callbacks, reconciliation and real failures. Official AME 27 UXP API is public beta and developer-mode activation needs director permission. Installed Premiere 26 vs AE/AME 27 blocks assuming Dynamic Link compatibility; application upgrades need coordination/approval.
6. Obtain/verify production startup lease before Venice; initial candidate has not used it. No personal production or archive-volume access.
7. Upgrade registry/matrix rows only with scoped observed evidence. Primary harness integrates dependency handling, Studio display, release and global install.

## Independent review

Specialists independently reviewed other workstreams. Fixed findings: regenerate trusted AE script before execution, bound all route label timing, validate full PS package before app call, execute native verification inside lease, invalidate missing/changed delivery outputs, bind AEP bytes before render and force output path, estimate render storage conservatively on target and internal scratch. Final test/PR results are recorded in the PR and private handoff; do not infer them from this list.

## Status update (recovered evidence, 2026-12-02)

Native evidence recovered from the Codex session (private fixtures; no personal media):
- **After Effects 27.0x78**: kinetic type, lower third, symbolic route and parallax recipes each saved as `.aep`, rendered by `aerender` to 640x360@24, 72 frames, qtrle with alpha, decoded and hashed (`render-evidence.json`, `native-verification.json`). Original native-readback error on the lower third (premature file check) is preserved; the project and queue were then observed correct. **Reopen/close of the saved `.aep` is not evidenced in the fixtures.**
- **Photoshop 28.0**: editorial cover (7 layers) and masked collage (6 layers, layer mask) saved as `.psd` and exported to PNG with C2 sidecars. The collage input is a generated stand-in, not a photograph.
- **Creative quality**: pipelines work; output is competent template level. Lower third and parallax read as plain animated titles (no visible mask reveal or camera depth). Needs a creative pass before they are described as such.
- **Not done**: Media Encoder native validation, Premiere/Venice round trip, Dynamic Link (Premiere 26 vs AE/AME 27).
- **Tests**: 89 Adobe tests pass. The branch is pushed as `feat/adobe-core`.
- Local showcase (outside the repo): `~/.splice87/adobe-showcase/index.html`. Private checkpoints: `~/.splice87/recovery/`.

## Milestone 2: designed recipes (2026-12-02, after director approval)

Native evidence in After Effects 27.0x78 and Photoshop 28.0 (all synthetic, private work root under the data home):
- `lower_third_reveal`, `type_stagger`, `parallax_depth` (generator 4, `adobe_ae_craft.py`): created natively, rendered by `aerender` (1280x720, 24 fps, 96 frames, alpha), fully decoded, and measured on screen by `adobe_qa.py` (mask reveal widens then closes; words arrive progressively; foreground moves 25 px vs 2.9 px for the sun). `parallax_depth` was also closed and reopened natively with layers and render queue intact. Reopen/close was not run for the other two.
- `adobe_ps_editorial.py`: layered editorial photo cover (photograph on a layer mask, clipped soft-light wash, bracket, tracked label, two-level headline, credit); 16:9 and 4:5; saved and reopened natively with mask, clip and four text layers read back. Photograph: Library of Congress Photochrom print, public domain (provenance kept outside the repository).
- Lease handling: three own leases ended uncertain during development (a preflight refusal, a lifecycle item-count guard, a verifier layer count). Each was resolved with its evidence in `~/.splice87/coordination/*recovery.json`; no replay.
- Not done: Premiere round trip, route diagram upgrade, Media Encoder native run (blocked on Developer Mode; AME job folder, shipped H.264 system preset and panel candidate are prepared), independent review of AME (in progress).
- Registry: four new entries (`ae-lower-third-reveal`, `ae-type-stagger`, `ae-parallax-depth`, `ps-editorial-photo-cover`) carry creative guidance in their summaries; filmstrip stills under 140 KB. Older template entries now say they are superseded.

## Milestone 3 (2026-12-02): Venice assets, AME route, Premiere pending

- Venice assets (native AE 27 / PS 28, synthetic-free public-domain material, with C2 sidecars under the demo project's `graphics/`): `lower_rialto_v01` (mask-reveal lower third with a legibility plate, 1080p30, Venice fonts and palette), `chapter_depth_v01` (parallax chapter card), `cover_end_v02` (editorial photo cover). New options: `plate` style for the lower third; `focus_y` for the cover.
- AME: UXP panel stays experimental (host never connects in AME 27.0.0.72). Delivery validation moves to Premiere `queue_export` or a watch folder. Output QA (`adobe_ame.py qa`) and journal binding (`--ame-folder`) are implemented and unit-tested only.
- Premiere: **not yet validated.** Premiere 26.5.3 was running with only a personal production open; B took no lease, opened nothing and logged the limitation for Harness A (single-document sessions need dirty-state reading and a queue-the-request rule). The Venice interoperability block (import three assets, build ~16 s sequence, export, `queue_export` to AME, QA) waits for a free Premiere.
- Everything marked verified in the registry has native evidence for After Effects or Photoshop alone; no capability claims Premiere or Media Encoder.

## Venice interoperability runbook (one short Premiere session, ~15 min)

Prerequisites (no Premiere needed, all done): Venice assets under the demo project's `graphics/`: `chapter_depth_v01` (4 s parallax card), `lower_rialto_v01` (5 s alpha lower third), `cover_end_v05` (1920x1080 PNG end card). Backup of the project in `~/.splice87/adobe-work/backups/`.
1. Log a Premiere claim; `scripts/session.py startup --project <Venice root> --expect-project "The Same Canal.prproj"` (A's `app_lifecycle ensure` opens the project and the connector panel). Refuse if any other project is open.
2. `import_media` the three files under fresh names; place chapter card on V1 (0 to 4 s), a Rialto photograph on V1 (4 to 9 s) with the lower third on V2 at 4.5 s, the end card on V1 (9 to 12 s). `get_timeline_clips` after each mutation; read audio placement.
3. `export_sequence` with preset `YouTube 1080p HD` to a fresh path under the project's `exports/`; then `queue_export` (unverified) to AME; if it fails, record the failure and stop.
4. `scripts/verify_export.py` on the file; `export_frame` at 5.5 s to confirm the lower third composites with alpha; check frame-accurate start. Record in `adobe_delivery.py`.
5. Save nothing on the main project without asking; release the lease and log "Premiere free".
Result so far: not executed; Premiere was in use by production sessions.

## Milestone 4 (2026-12-03): photo and footage compositing, subject isolation, smart objects

Built from a production's generalised notes (no private media), offline only; nothing run in an Adobe application.
- AE `adobe_ae_composite.py` (generator 5, dispatched by `adobe_ae.py`): `photo_collage`, `registered_pair`,
  `mask_reveal`, `track_matte`, `footage_window`. Media are production-relative paths; images copied and hashed,
  video hashed in place; regenerate-and-rebind before run, verify and render; recipe facts in native readback.
  Frame checks in `adobe_qa.py`; `adobe_handoff.py` checks a decoded render against the Premiere sequence.
- PS `adobe_ps_subject.py` (Select Subject or an external Vision mask into an editable layer mask, RGBA cutout at
  source size) and `adobe_ps_layout.py` (embedded Smart Objects, clipped Gradient Map / Levels, Color Halftone Smart
  Filter, 1280x720, 1080x1350, 1080x1920).
- `adobe_demo.py --compositing` makes the synthetic fixture (procedural textured photo, drawn figure, cutout,
  mask, ffmpeg test pattern) and every package.
- Registry: eight `experimental` entries. Next: the root operator runs the runbook in `adobe-validation.md`
  (AE and PS leases, storage floor), then promotes only the recipes that pass every row.
- Storage: a flat 60 GiB floor refused every Adobe operation on a nearly full internal disk. It is replaced by a
  requirement sized to the declared workload (about 22 GiB for scripted AE/PS jobs and a 16 s alpha render; see
  `docs/storage.md`). Jobs that declare no workload keep 60 GiB. An environment override was proposed and dropped:
  a raw variable is a weak place for a safety floor and contradicted the 20 GiB headroom.
