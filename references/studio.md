# SPLICE87 Studio

A local, interactive catalogue of what the skill really does. Use it to compare the six visual families, watch every motion component, check the maps, listen to the generated sounds, filter the technique cards, plan a film and copy the exact command for each item. A Planned badge marks unimplemented work. Illustrator vector plates have an Experimental badge. Their Studio command prepares the synthetic study offline and cannot dispatch to Adobe.

## Build and open

```
python3 scripts/studio.py build            # all six families; prints the path of index.html
python3 scripts/studio.py build --quick    # one family (night-atlas, or the first of --families)
python3 scripts/studio.py build --no-render  # no new renders; cached previews only
python3 scripts/studio.py open
python3 scripts/studio.py registry         # every registered entry and its status
python3 scripts/studio.py build --sample-images DIR   # real photographs for the photo, document and map-window previews
```

`--sample-images DIR` (or `SPLICE87_STUDIO_SAMPLES`) points at a folder with a `PROVENANCE.json`. The folder is only read. The Studio picks up to six images whose licence is public domain, CC0 or CC BY (never SA, NC or ND), writes small derivatives (at most 1600 px) into its cache, and lists title, author, source and licence under "Sample images". The image hash is part of the cache key, so only the affected previews are rendered again. If the folder or suitable items are missing, the generated stand-ins are used.

The site is static: no server and no network resources. The brand tokens and fonts are copied from `docs/branding`. By default it is written to `<data home>/studio/`; `--out DIR` writes elsewhere, and the generator refuses a non-empty folder it did not make. Previews come from the existing scripts: `motion_kit.py` renders through `motion_render.swift` (macOS with swiftc and ffmpeg), `sfx_synth.py` makes the sounds and `sfx_cues.py` makes the palette stems. Renders are cached in `<data home>/cache/studio`, keyed by component, family, seed, content and the source hash of those scripts, so a rebuild renders only what changed. They run one at a time, and each ProRes intermediate is deleted as soon as its H.264 preview (640 px) exists. Maps need Natural Earth (`python3 scripts/geodata.py fetch`). Without it they are listed with that note and are not rendered.

## Register a capability

Each capability is one file, `assets/studio/registry/<id>.json`. The generator reads all of them, so you don't need to edit the code:

```json
{ "id": "ae-route-map", "section": "motion|maps|titles|sound|editorial|delivery|families|planned",
  "title": "Route map as an editable After Effects comp",
  "app": "after-effects|photoshop|media-encoder|illustrator|premiere|none",
  "status": "working|verified|experimental|planned",
  "summary": "one sentence", "requires": ["After Effects 2027"],
  "command": "python3 scripts/…",
  "evidence": "what was actually verified, and where (no private paths)",
  "preview": { "kind": "video|image|audio|none", "generate_argv": ["scripts/…", "arg"], "generate": "legacy shell command", "path": "optional file" },
  "editable_source": ".aep|.psd|.ai|null" }
```

- **Status.** A `planned` entry is shown as not working yet, and its command is not offered. Only `working` and `verified` may claim that an application does something. Move an entry to `working` only when you have the evidence.
- **Trust.** Registry files arrive through reviewed pull requests. They are trusted code, not user input. Still, a malformed file never stops the build: bad JSON, an unknown status, section or app, a missing id, a missing summary, wrong field types and duplicate ids are skipped and listed under "Registry problems" on the page and in `build.json`. A `working` or `verified` entry needs `evidence`. For an Adobe application (`app` other than `premiere` or `none`) without evidence, the entry is shown as `experimental` and flagged.
- **Preview.** Prefer `preview.generate_argv`, an argv list whose first item is a repository script (`scripts/…`; a `.py` script runs with `python3`) or a known tool (`ffmpeg`, `ffprobe`, `python3`, `swift`, `swiftc`). `$OUT` and `$SPLICE87` in its arguments are replaced. A legacy `preview.generate` shell string is still accepted, but its commands (also inside `$( )`) may only be those scripts and tools plus `[`, `test`, `printf`, `echo`, `cd`, `pwd`, `exit`, `true`, `false` and `:`; backticks, here-documents, `eval`, `sh` and variable assignments are refused. Anything else is listed under "Registry problems" and the preview is not generated.
- **Preview sandbox.** The command runs at build time in a throwaway directory: the working directory is `$OUT` (`<throwaway>/out`), `HOME` is an empty read-only folder, `TMPDIR` is inside the throwaway directory, and the environment is only `PATH`, `HOME`, `TMPDIR`, `OUT`, `SPLICE87`, `LANG` and dead proxy settings. It has a 300 s wall-clock and CPU limit (its process group is killed), a 64 MB limit per file and 128 MB in all. On macOS it runs under `sandbox-exec` with no network and no writes outside the throwaway directory. Elsewhere the repository, the Studio output folder, `HOME` and the temporary folder (top level) are compared before and after the run, and any change fails the preview; that fallback detects writes after they happen and cannot block network access. A write outside `$OUT`, a write into the repository or a blocked network attempt shows "preview unavailable" and is listed under "Registry problems". Only the files left in `$OUT` are copied into the site. `preview.path` must be relative, without `..`, and inside `$OUT` or `assets/studio/`. If anything fails, or the preview is over 2 MB, the page shows "preview unavailable" and the build carries on.
- **Section data.** Demo content, when-not-to notes, evidence for the built-in components and the planner hints live in `assets/studio/catalog/<section>.json`.
- **Outside the repository.** `--catalog DIR` adds `DIR/*.json` and `DIR/registry/*.json`.

## What the sections use

| Section | Source |
|---|---|
| Visual families | `motion_kit.py` FAMILIES and `make_style` (palette, type, grammar, seed variation) |
| Motion and titles | `motion_kit.py` COMPONENTS (job, parameters), plus `catalog/motion.json` (demo, when-not-to, evidence) |
| Maps | the motion renders, an actual-route demo, and the honesty rules in `references/motion-kit.md` |
| Sound and transitions | `sfx_synth.py` CATEGORIES, `sfx_cues.py` PALETTES, `references/sfx-vocabulary.md`, `references/editorial-vocabulary.md`, `references/capability-matrix.md` |
| Techniques | `technique_search.py` `load_cards` |
| Plan a film | `creative_direction.py` `suggest`, exported for every film type and material combination, plus `catalog/plan.json` |
| Recipes | `catalog/recipes.json`: structures from `references/creative-structures.md` and `references/workflow.md`, card IDs checked by the tests; storyboards use this build's previews |
| Roadmap | the registry, `docs/roadmap.md`, and the capability matrix's unavailable rows |
