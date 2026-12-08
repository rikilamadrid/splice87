# Benchmark 001: scoring and architecture decision (Harness C)

Weights: creative 39, autonomy 30, reliability 21, efficiency 10, editability 10, resources 5, cost 5 (total 120, normalized to 100 %). Scores are 0–10 and come from the wave reports. **P** marks a provisional score where a capability is untested.

| Criterion (weight → %) | FableCut | Kdenlive/MLT | Evidence |
|---|---|---|---|
| Creative quality (39 → 32.5 %) | 6.3 | 5.5 | Blind independent review (wave05). Same edit list, so the gap is finishing, not direction |
| Agent autonomy (30 → 25 %) | 8.0 | 7.5 | Both: one-write project, headless render, 0 human interventions. FableCut editor save goes through CDP into app internals (no CLI). Kdenlive GUI save needs Accessibility keystrokes |
| Reliability (21 → 17.5 %) | 8.0 | 6.0 P | FableCut: UI round trip byte-identical, verify_export 0 warn, renders near-identical (56/1350 frames, PSNR 74 dB). Kdenlive: bit-reproducible renders, but the GUI segfaulted on 3/5 opens in wave02; benchmark GUI untested (screen locked) |
| Speed and token efficiency (10 → 8.3 %) | 8.0 | 6.5 | Measured wall: 17.9/20.0 s vs 36.3/41.8 s. The historical rubric also listed approximate, different kinds of call counts. Token use was unmeasured. |
| Project editability (10 → 8.3 %) | 8.0 | 5.0 P | FableCut: native titles, shapes, transitions, reframes and audio, verified by reopening in the editor. Kdenlive: all elements native in the XML, opening untested in the GUI |
| Resource consumption (5 → 4.2 %) | 7.0 | 6.5 | Peak tree RSS 2.9 GB vs 2.7 GB (FableCut figure includes headless Chrome), 0 swap delta. Install 39 MB vs 601 MB |
| Financial cost (5 → 4.2 %) | 10 | 10 | Both €0. MIT; GPL app and LGPL MLT, run as separate processes. No paid AI or services |
| **Weighted total** | **7.49** | **6.36 P** | |

Kdenlive's total rises to about 6.9 if its GUI reopens reliably (reliability 7.5, editability 7.5).

## Measurement gaps

- **Calls.** Wave 03 estimated about 85 FableCut REST requests, including polling, and separately reported six CDP
  sessions. The Kdenlive report estimated about 70 tool calls across its work. The estimates have different scopes
  and give no comparable count of agent calls or tokens. [FableCut build](wave03-fablecut.md)
  · [Kdenlive build](wave03-kdenlive.md).
- **Render passes.** Each timed Wave 04 job recorded one outer FableCut export job or one `melt` invocation.
  Internal engine pass counts were unavailable. The logs support the observed job or invocation count, and the timed
  comparisons use wall time, sampled process-tree RSS, swap delta, output size and export QA.
  The earlier receipt compatibility check reproduced wall time, process-tree RSS and swap change for all six runs.
  [Wave 04 measurements](wave04-measurements.md)
  · [Receipt comparison record](https://github.com/rikilamadrid/splice87/issues/72#issuecomment-7443182508).
- **Effect on the decision.** Dropping the entire speed and token efficiency row and normalizing the other weights to
  110 gives FableCut **7.44** and Kdenlive/MLT **6.35** (provisional). The Kdenlive/MLT score becomes **6.86** under
  the same hypothetical GUI improvement. The route decision still rests on FableCut's editable reopen, MLT's
  reproducible headless renders and the demonstrated zero-purchase workflow. The later disposable hybrid acceptance
  used actual proxy and original-media timings, reopened projects, relinked assets and verified timing and audio.
  `scripts/backend_plan.py` uses installed dependencies, the recorded or requested backend, and the operations and
  capability levels the production needs. The historical estimates and internal pass counts are outside that contract.
  [220-second hybrid acceptance](https://github.com/rikilamadrid/splice87/issues/72#issuecomment-7445979612).

`scripts/build_receipt.py` records missing counts as `null` with reasons. A future call-efficiency comparison would
need matching job boundaries and comparable host-side counts. A future internal-pass comparison would need evidence
from the engines. A controlled personal pilot still needs separate authorization.

## Decision: outcome D, an open-source hybrid, with no purchase
- **Primary editable backend: FableCut.** It has a direct project.json, the editable round trip is proven, and it is the fastest.
- **Deterministic headless render and mature fallback: Kdenlive/MLT.** Its renders are bit-reproducible and it is a long-lived open-source project. Native editability waits on the GUI reopen fix, which needs an unlocked screen.
- **Adobe stays** the backend for existing productions. No production is migrated.
- **DaVinci Resolve Studio is not needed.** Resolve Free was *researched*, not tested: no Resolve build was installed or run. The routes investigated were these.
  - External and in-app Python scripting: removed from Free in 21.1 (Blackmagic readme and Puget). External scripting and the official AI assistant/MCP are Studio-only.
  - Lua in the Console or Workspace > Scripts: still present in Free 21.1.x. Whether it can reach the Resolve API is contradicted between community bridges (yes: kingjamesch, emircbngl via Accessibility typing; no: Aedelon, on 21.1.2). Not tested here.
  - FCPXML/OTIO/EDL timeline import: available in Free, but needs a manual File > Import and Deliver.
  - Fusion `.comp`/`.setting` text: can be generated, but loading is GUI-driven.

  Verdict: no *supported, stable* route lets an agent build and render a Resolve Free project without UI automation. Free stays an optional manual import target. Studio (USD 295) would add official scripting, but no capability the benchmark shows is missing. Revisit only on real-production evidence of an unmet need.
- **The creative gap is SPLICE 87's to close.** Both films are the same edit, so the next creative gains come from the creative layer, through recipes and the edit plan. The reviewer's priorities: paper-object title motion instead of fades, a collage paced to the beat, the planned silence before the impact, attribution kept on screen, and visible texture.

## Risks
- FableCut is young, with a single maintainer. Mitigation: SPLICE 87 owns the production model, and the Kdenlive/MLT adapter is kept live. Pin the upstream commit (26a0c21) and re-validate on every upgrade.
- FableCut renders are not bit-deterministic. Use Kdenlive/MLT where exact reproducibility is needed.
- 45 s of illustrated synthetic media proves feasibility, not long-form, real-footage reliability. Wave 07 is the pilot.

Status: FableCut and Kdenlive/MLT are **render-validated** on synthetic media. FableCut editability is **synthetic-tested** (editor round trip). None is **native-tested** on real footage or **production-proven**.
