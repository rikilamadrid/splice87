# Native After Effects assets

Status: experimental generated recipes. Offline tests verify validation, source serialization,
package integrity and refusal behavior; they do not prove an After Effects render. Only the
root operator may run Adobe, through the guarded transport. Never give a specialist agent app access.

The [Motion Lab exercises](creative-lab/film-school/motion-lab.md) are experimental studies without native proof yet. Read the [Phase 2 handoff](creative-lab/film-school/handoff.md) before considering native work.

## Build and run

```sh
python3 scripts/adobe_ae.py build kinetic_type --content assets/adobe/ae-synthetic.json --project /tmp/s87-fixture --out /tmp/s87-fixture/graphics/type_v01
python3 scripts/adobe_ae.py run --package /tmp/s87-fixture/graphics/type_v01
```

Building writes a fixed generated `build.jsx`, validated `request.json`, hash-bearing
`package.json` and C2 dependency sidecar. It launches nothing and produces no `.aep`.
Running regenerates the source from the typed request and compares it before using the
shared application lease and a free-space guard sized to the job (`docs/storage.md`). It requires an **empty, unsaved AE project** and refuses
an existing project or any output collision. It never closes or replaces an open project.
Do not reset an existing project to satisfy this condition without coordinating its owner.
Automation permission and AE script file-write permission may require manual authorization;
stop on a permission prompt or uncertain return and inspect the app before any retry.

Successful native creation writes editable `composition.aep`, transparent `poster.png` and
`ae-evidence.json` with layer count, dimensions, duration, frame rate, keyframe counts and queue state.
The live verification callback runs inside the application lease and waits at most 30 seconds
for AEP, poster and evidence files to become nonempty and stable over two 100 ms polls.
This only waits for asynchronous filesystem visibility; it never replays an Adobe command.
Offline verification does not wait. The callback validates the PNG IHDR and
records `native-verification.json` binding the generated project SHA-256 to the recipe.
The renderer must reject a project changed since this verification; an edited render queue
could otherwise write outside the expected package.
It queues `composition.mov` using the exact installed `Lossless with Alpha` template.
Every package renders a file with that same name, and Premiere names an imported item after its file: before
placing two or more packages in one production, copy each movie to a name unique to its package (for example
`shed_v01.mov`) and point the plan at the copy. `native_build.py` refuses a plan where two different files share a
name, and never reuses a project item from a different file unless its content is identical.
A missing/localized template is an explicit failure: inspect AE's output-module templates
and pass the exact installed alpha template in content (`alpha_template`). No codec or alpha
claim is justified by its template name: verify the rendered file with ffprobe and alpha/frame QA.
The saved queue can be rendered by the orchestrator's guarded aerender workflow. Native
creation is distinct from a completed, verified render. Never overwrite an earlier version.

## Recipes and editorial use

| Recipe | Native ingredients | Narrative job |
|---|---|---|
| `kinetic_type` | editable text documents, eased position/scale/opacity keys | A short declarative opening or chapter; use a single phrase, not constant moving captions |
| `lower_third` | editable title/context text, native mask, eased entrance/exit | Identify a place or person without competing with action |
| `route_map` | editable shape path, stroke, animated trim, numbered text labels | Explain a symbolic journey or relation; it is a diagram, not geographic evidence |
| `parallax` | 3D text layers at different depths, native camera with keyed movement | Separate foreground statement from background context with restrained depth |

Content accepts explicit title/subtitle, bounded dimensions/duration/fps, version and normalized
symbolic route points. Style accepts hex `foreground`/`accent` and a font PostScript name.
Use the production's art direction to populate those fields; missing font substitution must be
reviewed in the native project. This first adapter intentionally does not interpret the entire
motion-kit style schema. Preserve its editable source and generated request with the output.

These demonstrate native animation building blocks. Photo and footage compositing (collage, registered
photo/cutout pairs, mask reveals, track mattes, footage windows) is in `references/adobe-ae-compositing.md`
(experimental). Automated footage tracking, rotoscoping, geographic projection and MOGRT packaging are not implemented.
Keep their capability metadata planned. Do not promise Dynamic Link without compatible majors
and a live round trip. A verified rendered alpha overlay is the initial Premiere interchange.
For sound, use existing cue/SFX tooling and only add accents where movement has an editorial job.

The sidecar stores production-relative `.aep`, `.jsx`, movie and poster dependencies with explicit
version attribution. `status: package-only` describes build-time intent; the observed native
result lives in `ae-evidence.json`, and rendered delivery still needs existing export QA.

## Controlled synthetic-fixture verification and lifecycle

If native creation wrote a saved project/poster but no completion report, preserve the
uncertain lease. `inspect --package DIR` prepares a fixed `inspect.jsx` for the root operator
to execute under that retained lease. It only observes the exact current generated AEP,
recipe comp and queue; it never replays generation. `verify --package DIR` then checks the
observed record and native files offline and binds their source hash, preserving evidence
status `observed`. This is recovery evidence, not an invented successful script completion.

`reopen --package DIR` is restricted to that exact saved, unchanged generated fixture. It
checks fixed source/config and AEP hash, takes the AE lease, verifies readiness, rechecks
the file hash, and requires the current project to be clean with the expected single comp,
layer/key counts and queue destination. It closes the clean fixture without saving, opens
the same `.aep`, repeats the identity checks and requires a new native marker. It leaves
the fixture open. `close --package DIR` applies the same guards and requires an empty
project afterward. Dirty, different, ambiguous or unknown project states are refused.
These are controlled engineering-fixture operations, not general production lifecycle tools.
