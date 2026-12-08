# Upstream provenance: Lemo-Opuscar

SPLICE87 studies [Lemo-Opuscar](https://github.com/lemomo-ai/lemo-opuscar) by Lemomo (LemoLab), a library of film styles for coding agents. This page records what was inspected, what its licences allow, and the rule SPLICE87 follows when it learns from or reuses it. It was checked on 2026-12-05 against the repository's `LICENSE`, `REUSE.toml` and `LICENSES/`, and against its history.

## Licences by version

| Version | Code (`core/`, `tools/`, `styleboard/`, `plugin/`, demo code) | Docs (`*.md`, style prompts) | Films, posters, stills |
|---|---|---|---|
| up to commit `8814b84` (2026-10-29, the last before v2.0.0; 69 styles) | MIT ("Copyright (c) 2026 LemoLab") | MIT: the single licence covered "software and associated documentation files" | MIT |
| v2.0.0 (`2ef41cc`, 2026-11-12) and later (99 styles) | MIT (copyright SecondFirst Pty Ltd, trading as LemoLab) | **CC BY-NC 4.0**, plus a permission limited to making your own films | CC BY 4.0 |

Upstream states that earlier versions keep the licence they were published under, and that licences already given are irrevocable.

No version licenses the following, and SPLICE87 copies none of it:
- third-party fonts, music, sound recordings and sample libraries, models, textures, data, maps, footage and photographs (each demo's `CREDITS`);
- the six narration tracks made with online TTS services;
- the "Clawd" character, which belongs to Anthropic;
- any third-party interface, name, logo or trademark, or any third-party work re-created in the films.

## Rules SPLICE87 follows

1. **No CC BY-NC text in this repository.** SPLICE87 is MIT and must stay usable commercially. Text from the current tree's Markdown guides, `STYLE.md` and `DEMO.md` files and image prompts is never copied or paraphrased closely. Styles that exist only after v2.0.0 (for example Map Explainer, Double Exposure, Vintage Collage, Dark Documentary) are described here in original words from general craft knowledge.
2. **MIT material may be reused with its notice.** That covers code from any version, and docs from versions up to `8814b84`. Every reused or adapted file is listed in `LICENSES/THIRD-PARTY.md` with its upstream path, commit, copyright line and the MIT text, and carries a header comment naming its source.
3. **Ideas and techniques are learned, not copied.** Examples are a deterministic page contract, a shared event list for picture and sound, a reading-time check over on-screen text, and style frames before a full render. SPLICE87 implements its own versions on its own stack: the Swift renderer, the motion kit, `sound_plan.py` and the optional web backend.
4. **Nothing upstream is executed.** Setup, fetch and install scripts and demo builds are not run. Code is read, and anything adopted is reviewed and pinned.
5. **Credit.** Where SPLICE87 material derives from upstream MIT material, the credit line is "Adapted from Lemo-Opuscar by Lemomo (LemoLab), MIT", with a link to the repository and the commit.

## What was studied (wave 2)

- **Architecture:** the skill layout, the style registry (`style.json` per style), the creative-direction guide, and the shared toolkit in `core/` (browser render harness, events export, reading-time check, CRT post-processing, audio synthesis helpers).
- **Priority styles:** Swiss Motion, Spy Titles, Risograph, Silkscreen Poster, Map Explainer, Archive Light Table, Kino Montage (constructivist montage), ASCII CRT, Pixel RPG, Paper Pop-up, Art Deco and Double Exposure. Of these, only Map Explainer and Double Exposure are post-2.0 only; the other ten are in the MIT snapshot.
- **Style library status (2026-12-05):** adapted from the MIT snapshot `8814b84` as style records in `references/creative-lab/styles/`: Swiss Motion (working), Risograph, Archive Light Table, Spy Titles, Silkscreen Poster, Kino Montage, ASCII CRT, Pixel RPG, Paper Pop-up, Art Deco and Newsreel (all experimental: their signature rendering, such as halftone, cut-paper edges, stepped bands, the print grade, the CRT shader, pixel rendering, pop-up folds, gold gradients or the projection gate, is not rendered yet). Written originally, without reading the CC BY-NC docs: Map Explainer (working), Double Exposure (experimental: the fused composite is not rendered yet) and Vintage Collage (working).

Implementation status for each derived capability is recorded in `references/creative-lab/recipes.json` (`licensing` and `validation` fields).
