# Studio Evolution and Creative Lab: ownership and interfaces

Two engineering harnesses work on SPLICE87 at once. This page says who owns what, so neither builds a second copy
of the other's registry or review.

| Studio Evolution owns | Creative Lab owns |
|---|---|
| Validation of plans, builds and exports; evidence and its binding to the exact artifact | Artistic techniques and reusable creative implementations (motion kit, lifecycle, cartography, transitions, sound cues) |
| Production integrity: native build safety, media presence, resource gates, checkpoints, repair | Context-aware technique selection (`references/techniques/INDEX.md`, `technique_search.py`, creative direction) |
| The review record (`story_review.py`), the delivery gate, the brief check (`brief_check.py`) | The technique registry and its IDs |
| Orchestration of phases, lifecycle enforcement, retention | How an entrance, hold and exit look and are chosen (`motion_lifecycle.py`) |

## Rules

1. **One technique registry.** `references/techniques/INDEX.md` is the registry. `brief_check.py` reads it
   (read-only, through `technique_search.load_index`) to warn about an unknown ID; it never copies or extends it.
2. **One review architecture.** A creative review is the dated JSON record bound to the master's sha256
   (`story_review.py review-init`). Creative Lab output joins it as evidence inside an observation
   (`observations.<category>.evidence`), not as a second record format. A new review category is added to
   `story_review.CATEGORIES` in one change that both harnesses review.
3. **The plan is the interface.** Creative Lab implementations declare what they did on plan items, and Studio
   Evolution checks only those declarations and the geometry:

   | Plan item field | Meaning | Read by |
   |---|---|---|
   | `techniques: ["MP5"]` | technique card IDs the item applies | `brief_check.py` |
   | `features: ["animated-map"]` | opaque capability ids the item provides | `brief_check.py` |
   | `role` (`title`, `map`, `ambient`, `sfx`...) | what the item is for | `story_review.py`, `brief_check.py` |
   | `in`, `out`, `words`, `font_px`, `box`, `anchor` | a graphic's lifecycle and size | `story_review.py qa` |
   | `chapter`, `experience`, `people`, `place`, any variation axis | where the item sits in the story | `brief_check.py` |

4. **Studio Evolution does not pick techniques.** A failing `feature-missing` says the brief asked for something the
   plan does not show; choosing how to deliver it is Creative Lab's.
5. **Reading time: one rule, Creative Lab's.** `story_review.py qa` calls `motion_lifecycle.reading_time` (1.0 s + 0.3 s
   per word) for the title-dwell finding, applied to the readable hold (time on screen minus entrance and exit), so the two checks
   cannot disagree. `--min-dwell-wps N` is an explicit director-set override over the whole time on screen; nothing else changes the rate. Graphic variety stays with `motion_lifecycle.py audit`.
   `story_review.py qa --export FILE` measures the same rule on the decoded export (`title_hold.py`): the first fully
   readable frame, the exit start and the readable hold of each placed title, reported pass or fail with the numbers.


## Orchestration interface for Studio Experience

`orchestrate_plan.py` is a thin planner over `session.py`'s task ledger: routing (model, effort), the worker cap and every worker record belong to session. Studio Experience (onboarding, command routing, first-run configuration, status, resume) should call it, not re-implement it:

| Need | Call | Contract |
|---|---|---|
| Is delegation possible here? How many workers? | `orchestrate_plan.py limits --json` | `max_concurrent_workers`, reasons, workstation sample (read-only) |
| Start a run | `orchestrate_plan.py dispatch TASKS.json --project ROOT [--phase ID] [--routing R.json] [--state FILE] [--host auto]` | starts the session phase (worker cap), writes the static plan; prints `status` plus `host_call`, `fallback`, `plan_file` |
| What may start now | `orchestrate_plan.py next --state FILE` | list of items with `mode` (`delegate`/`inline`), model, effort (`unknown` when not discovered), prompt |
| Status / resume | `orchestrate_plan.py status --state FILE` | `{schema: "orchestration/1", host, total, counts, next, blocked, complete, phase, project, max_concurrent}` |
| Record progress | `start` / `done` / `fail` `--state FILE ID` | goes through `session.py task dispatch` / `complete-worker`: per-phase cap, output ownership and evidence checks apply; a refusal exits 2 |

Rules for callers: the session task record is the only source of truth for what ran (status is derived from it on every call; the plan file never stores progress, so resume reads the ledger and never re-plans), schema changes bump `orchestration/N`, model and effort come only from session routing (`--routing`, `unknown` otherwise), and Premiere work is never delegated whatever the caller asks. The plan file lives in the production's `.film-editor/orchestration/`.
