# Native acceptance-test plan (one disposable production)

The software checks have synthetic or fake-connector evidence. This plan records the remaining native evidence. It is executed by the designated native operator on a **disposable** production, and never while a real production is active. Engineering sessions can prepare the fixture and run the offline checks in §4.

## 0. Ground rules

- **Who and when:** the designated native operator (the session that holds the Premiere lease), only when no real production is active and the director has said the application is free. Engineering sessions only prepare and review.
- **Disposable only:** a throwaway production with `.film-editor/DISPOSABLE` present and `native_build.py --disposable`. Media is synthetic or copies (never the only copy of anything). Start from a quit Premiere with no other project open; stop at the first unexpected dialog.
- **Stop rules:** Treat exit 8 as a pause. A memory pause in a marked disposable build with `--save` records the report first, then attempts a guarded save, quit and Premiere lease release for production. A storage pause or unconfirmed native operation requires reconciliation before touching the app. Never force `--force-production`. No updating the installed skill, no release actions.
- **Evidence:** for each step save the command, its exit status (not a filtered excerpt), the journal (`.film-editor/builds/*.jsonl`) and the report JSON into `.film-editor/native-acceptance/<step>/`. A step passes only on its recorded exit status and artifacts. Run every command with `scripts/run_status.py` (or plainly, with `$?` captured on the next line); never pipe a test or build through `tail`, `grep` or `head` and read the pipe's status.

## 1. Fixture

Plan with: 12 clips of one moving source (2 of them with Volume curves reaching a clip boundary), 6 stills (2 progressive JPEG, 1 CMYK JPEG, 1 truncated JPEG kept in a quarantine list, the rest baseline), 2 `mov` graphics (one deliberately 1 s shorter than its slot), a split-screen of two panels with different entrances, 2 background items, a music bed and 3 sound cues. Keep a copy of the plan; every step references it by SHA-256.

## 2. Steps, each with what it settles

| # | Step | Command (summary) | Pass when | Settles |
|---|---|---|---|---|
| 1 | Session and lease | `session.py startup --project ROOT --expect-project NAME` | `startup: READY`; second session is refused | lease/project identity |
| 2 | Media preflight against the application | `media_presence.py preflight --plan PLAN`, then import each quarantine candidate singly with `native_build.py --import-batch 1` | each file's native import result (accepted / rejected) is recorded next to the preflight rule that predicted it | **progressive-JPEG** rejection (and CMYK, truncation) really matches `RULES`; adjust or drop a rule that disagrees |
| 3 | Connector field names | Build with `--full-reads` and capture the all-track inventory, per-ID clip records and an offline clip's readback. Repeat on the lean fixture. Follow §4 for the readback evidence. | The connector names the expected project and sequence on both sides of each capture. Every clip ID and compared field agrees, and the recorded offline/disabled/linked fields match those `clip_is_offline` and `lean_arrivals` read. | **offline-media field names** and **lean-read parity** across the captured timeline |
| 4 | Clean build | `native_build.py --plan PLAN --disposable --save --checkpoint-every N` | exit 0, `readback_problems: []`, presence check clean, report `cue_audit.differences: []` | end-to-end baseline |
| 5 | Boundary Volume keys | rebuild the two boundary clips without `--key-guard-frames` | either success (no rejection exists) or a journaled `key-boundary-rejected` followed by automatic `key-guard-auto` and a clean result; record the connector's exact error text | **real wording** for `BOUNDARY_WORDS`; one frame of guard is enough |
| 6 | Half-configured audio | start from a saved fixture and, with the operator, leave a journaled audio item partially configured before `--resume` and `--resume --repair`. Use a trailing item so a safe re-placement is possible | the clip ends with exactly the planned keys, once, and no other clip changed. `--max-ops` pauses at complete boundaries and does not create an interruption between placement and Volume keys | partial-audio recovery on the real timeline |
| 7 | Picture presence and targeted repair | remove a trailing picture or background by hand, then `--resume` and `--resume --repair`. Repeat on a separate saved copy with a later same-lane neighbour and source handles longer than the slot | plain `--resume` names the missing clip; repair restores only the trailing clip. A repair that could reach a later neighbour refuses before removal or overwrite. Compare before/after inventories and the neighbour's source in/out | presence check, linked-media loss and neighbour safety. Then, on another saved copy, `--resume --repair --middle-slot --save` on a missing middle item with longer handles: record the verified save, the no-ripple removal, the neighbours' IDs and bounds, the sequence duration after placement, and an export frame count; any duration change must stop without saving |
| 8 | Sequence and project switching | during a build, switch the active sequence by hand. Repeat with a second disposable project that has the same project and sequence names at a different path | the next identity check stops the build and no mutation lands in the other timeline. Read `get_timeline_clips` of both sequences, including a clone and a reopened copy, to check ID reuse; start at `--active-every 1` | the safe default for `--active-every`. If IDs repeat across sequences or delayed checks allow a misplaced mutation, keep the interval at 1 for the campaign and record the result as a blocker |
| 9 | Operation bound and removals | surgical `--update` removing many clips with `--max-ops 3`; then `--resume` | pauses with exit 8 at the next complete removal boundary, records a verified saved inventory, and resumes, timeline equals a clean build of the new plan | removal-loop bound |
| 10 | Memory and performance | on fresh projects repeat the same generated plans in lean mode and with `--full-reads`, from 100 up to 612 items in §4. Keep host and storage gates on | both saved inventories agree, and the record includes full-timeline reads, total calls, bytes, wall time and the host footprint curve. Lean can make more individual calls while transferring fewer records. Only a measured Premiere run can inform the earlier memory incident | **memory/performance benchmark** and **checkpoint-interval table** (on disposable fixtures repeat with `--checkpoint-every` 5, 10, 25, 50 as resources permit. Record save time, edits lost at interruption, and peak resident size. Keep production caps in place) |
| 11 | Export and verification | export; `verify_export.py`, `media_presence.py frames`, `audio_qa.py`, `story_review.py qa` on the plan, `delivery.py check` at stage `review` | all pass; frame sampling finds no black spans | exported-frame check against a real export |
| 12 | Caches | `cache_watch.py report` and `gate` with the application running a build | the Adobe cache locations listed are the ones this workstation really uses (note any extra); `gate` exit 8 when the configured floor is raised above free space | cache locations; storage monitor |
| 13 | Portability | copy the disposable production to another folder, `portability.py audit`, `relink-plan --new-root`, `vault.py relink` on a copy, reopen the copy in Premiere | zero offline media after reopening; the plan never guessed an ambiguous file | **relinked project reopens** |
| 14 | File retention | validate v01 and v02 masters, create v03; `retention.py plan`, `hold --plan ID --yes`, `restore` | only superseded files held, restore returns them byte-identical, a file referenced by the project is protected | retention on a real project's references |
| 15 | Native sequence retention | In the same disposable project, prepare two films with repeated version numbers, landscape and portrait masters bound to native sequence IDs, and a nested sequence used by another edition. Run plan, bounded apply, save, reopen and resume under verified exclusive application ownership. | Latest and rollback survive per edition. Approved, active, nested, interrupted and unrelated sequences remain. The saved project, verified backup and source hashes remain readable. Results include the exact connector command, original inventory, journal and reopen evidence. | #67 native deletion and recovery, including whether the connector can protect the active sequence at mutation time. Also record: `native_retention.py recover` before and after the operator restores one removed sequence from the verified pre-retention copy (`restored: true` read from the saved live project), the `audit` lines of `.film-editor/retention/native.jsonl`, the file hold (`retention.py` hold at the same checkpoint) and its `restore`, and a storage pause refusing the run. Also confirm that the real connector's sequence IDs are unique within the project and never reused after `delete_sequence` (create, delete and create again, including a clone, and compare IDs; also after save and reopen): retention's protection against a stale plan acting on the wrong sequence depends on it, and the fake connector only simulates it |
| 16 | External storage interruption | On an approved disposable external fixture with verified backups, simulate a disconnect during a connector request. Restore the exact registered volume, check native media readback, and reconcile or reopen the verified checkpoint; `--resume` must be refused until `--resume --storage-verified`. Stop at any unexpected dialog. | No subsequent native request or stand-in output after the pause. The prior save and the unresolved intent survive. Reopened media matches the original identity; an ambiguous request stays blocked and unrelated clips are intact. | Native storage pause, remount (same and different drive at the same path), the Link Media dialog after remount, and application media recovery |

## 3. After the run

1. Fill in the table of results per step (pass / fail / changed) in `.film-editor/native-acceptance/RESULTS.md` with the SHA-256 of the plan and the version of the skill under test.
2. Each failure becomes an issue or a code change with the recorded evidence; no rule is silently loosened to make a step pass.
3. Update issue #47: move each passing capability from "synthetic-tested" to "native-tested". A capability becomes "production-proven" only after it has run on a real production and its evidence is attached there.
4. Yield the disposable fixture before ending the test session. Run `app_lifecycle.py yield-disposable --project ROOT --expect-project "Fixture.prproj"` if the build did not already yield it. Verify the receipt under `.film-editor/disposable-handoff-*/handoff.json`. The operator must own both leases and the fixture must be the sole open document. A refused save or quit retains ownership for reconciliation. Integration, releases and installation belong to the release maintainer.

## 4. Offline preparation and evidence

Run from the checkout using a fresh temporary directory. The fixture contains two generated eight-second MOVs and plans for 100, 200, 400 and 612 picture items. About 40% of placements carry linked audio. `prepare` generates media and plans only. `compare-fake` additionally makes two isolated projects per size, uses fresh data homes and the bundled fake server, and records the command, exit, duration, builder report, journal and saved fake state. Plan paths are absolute, so prepare on the test machine.

```sh
fixture_parent=$(mktemp -d)
python3 tests/native_integrity_fixture.py compare-fake "$fixture_parent/fixture" --sizes 100 200 400 612
```

The comparison uses identical plans, a 25-operation checkpoint interval, and canned healthy memory in both modes. `comparison.json` records final clip-record parity and `native_cost`. Current `--full-reads` retains the current identity and resource guards, so its counts cannot be compared directly with the pre-lean implementation's historical numbers. To obtain an old-code comparison, identify and record the historical revision and safety differences separately. For native runs, also record the connector revision, Premiere version, hardware/RAM, project baseline, checkpoint latency and timestamped `host_memory.py --json` samples for pressure, swap and Premiere RSS. Compare equally warmed sessions, retain both raw inventories and individual clip responses for §2 step 3, and stop at the first gate, unexpected dialog or readback mismatch. Set `--retention off` on build and finish commands outside the separate retention step.

Offline switch, repair and recovery cases reuse the test suites. `CODEX_THREAD_ID` is unset only in these fake processes because their fixture leases intentionally do not represent the calling conversation.

```sh
fixture_home=$(mktemp -d)
env -u CODEX_THREAD_ID FILM_EDITOR_HOME="$fixture_home" SPLICE87_APP_BOUNDARY=fake \
  PYTHONPATH=tests python3 -m unittest test_host_resources.Repair \
  test_host_resources.RequestOptimization test_acceptance_gaps test_native_retention \
  test_native_build.Build.test_lean_and_full_reads_refuse_save_with_an_unreported_one_frame_residual
```

### Raw field and rounding parity

Only the designated native operator captures data from the authorized disposable project. Pause all timeline edits for the capture. Set `root` to that production's absolute root, `project_file` to the exact resolved path of its saved `.prproj`, and `sequence_name` and `sequence_id` to the known fixture identity. A unique evidence folder preserves each capture.

```sh
evidence_parent="$root/.film-editor/native-acceptance"
mkdir -p "$evidence_parent"
evidence=$(mktemp -d "$evidence_parent/field-parity.XXXXXX")
SPLICE87_NATIVE=1 python3 scripts/run_status.py run --log "$evidence/seed-command.log" -- \
  python3 tests/native_integrity_fixture.py capture-readback --project "$root" \
  --log "$evidence/seed.json" --expect-project "$project_file" \
  --expect-sequence "$sequence_name" --expect-sequence-id "$sequence_id"
python3 tests/native_integrity_fixture.py readback-command "$evidence/seed.json" \
  --project "$root" --log "$evidence/raw-readback.json" --expect-project "$project_file" \
  --expect-sequence "$sequence_name" --expect-sequence-id "$sequence_id"
```

The fixture tool prints one command for the operator to inspect and run with `SPLICE87_NATIVE=1`. Record its exact exit status or run the printed arguments under `scripts/run_status.py run --log "$evidence/capture-command.log" --`. Both capture modes apply the existing native guard for opt-in, the disposable marker, both Premiere and project leases and exclusive ownership. They check the exact open project and active sequence before the inventory. The bracketed capture requests each seed clip once by its exact ID and repeats the inventory and identity checks. Unverified identity or unexpected clip IDs stop capture before writing the raw evidence. Publication requires a complete staged file and a fresh destination. Capture separately for each quiet checkpoint of interest and for the deliberately offline case where the connector can still return those records.

The analysis command reads saved JSON only. Engineers can run it on a disposable capture without consulting Premiere.

```sh
python3 scripts/run_status.py run --log "$evidence/field-parity.json" -- \
  python3 tests/native_integrity_fixture.py compare-readback "$evidence/raw-readback.json" \
  --expect-project "$project_file" --expect-sequence "$sequence_name" \
  --expect-sequence-id "$sequence_id"
```

Exit 0 requires matching project path and sequence name and ID, agreement on the compared fields in the opening and closing inventories, and one individual record per clip. When `openProjects` is reported, it must name only the expected project. The fields checked are clip and project-item IDs, name, track kind and index, and the four numeric timeline and source bounds. Times use exact decimal comparison and the report gives the largest absolute per-field difference in seconds. A numeric discrepancy fails the parity check even if the build would accept it within its placement tolerance. Exit 1 records a mismatch, including missing clip records inside a valid capture. Exit 2 means the capture file was missing, the bracket was incomplete, a call failed or the response format was invalid. The named offline, disabled and linked fields still require inspection of the raw records. The connector calls are separate and do not provide an atomic snapshot. A project, sequence or timeline change that occurs and is reverted between checks can escape detection.

Some external filesystems refuse both hard links and exclusive rename. If publication returns `Operation not supported`, use a fresh private diagnostic directory on a filesystem that supports exclusive publication. Pass it as `--evidence-dir` to both `capture-readback` and `readback-command`, with each `--log` inside that directory. The disposable project, sources and saves remain on their registered volume.

### Retention evidence

For native steps 14–15, capture `native_retention.py plan --project ROOT --expect-project PROJECT --json` and verify the planned identities and saved project before any deletion. Use `native_retention.py apply --project ROOT --expect-project PROJECT --max-ops 1 --json` for the first authorized apply. Use the same command after reopen to reconcile an interrupted removal. A bounded apply can exit 8 after verifying and saving its batch. Check `native_retention.py recover --project ROOT --run RUN --json` before and after the operator restores a sequence. Preserve the journal and the backup manifest with its digest. Apply requires a connector advertising `delete_inactive_sequence(projectPath, sequenceId, sequenceName)`. In one native handler the connector must check the sole open project path, resolve the exact sequence ID and name, verify that the candidate is inactive, and perform the deletion. Unknown or changed identity must refuse the request before mutation. A connector offering only `delete_sequence` supports report mode. Verify the actual handler on the disposable project before claiming native acceptance. Version 1.26.0 reports automatically at saved checkpoints in all modes. Observe those triggers before separately authorizing an apply in the disposable fixture.

File recovery in v1.25.0 uses the retention-hold store. Use `retention.py plan --project ROOT`, `retention.py hold --project ROOT --plan PLAN --yes`, then `retention.py restore --project ROOT`. Include aged, attributable review exports, versioned graphics and build artifacts, plus a referenced control file. Check file hashes before holding and after restore. The #67 issue describes Trash and `cleanup.py recover`; those commands cover a different recovery store.
