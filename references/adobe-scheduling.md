# Adobe scheduling: priorities, budgets, preemption and handover

`scripts/adobe_scheduler.py` decides who holds Premiere next and when a holder must give it up. Leases
(`session.py`) still decide who may write. The scheduler is the only channel for Adobe access between sessions.
**Never ask the director to negotiate Adobe access**, and never message another session to ask it to release.

Origin: on 2026-12-20 the Eurotrip "Annecy" session held Premiere for more than two hours. It went through three
compactions and about 979K new tokens of QC and correction rounds while Non Sequitur waited. The director had to
order the release by hand. See `~/.splice87/retrospectives/2026-12-20-studio-retrospective.md` (incident A1).

## Needing Adobe

1. `adobe_scheduler.py request --project ROOT [--apps premiere,after-effects] [--priority urgent|deadline|normal|background]`.
   Without `--priority`, the production's standing priority applies (`priority set --production NAME --level L`, the
   director's standing order). Otherwise it is `normal`.
2. `adobe_scheduler.py wait --id ID [--wait-max S]`. On `GRANTED`, claim at once with `session.py startup` or
   `session.py claim --premiere`. The grant lapses after `grant_ttl_s` (10 min) and passes to the next waiter.
   Exit 75 means you are still queued: do offline work and run `wait` again.
3. `session.py claim --premiere` refuses while a live grant belongs to someone else, or while a live request with a
   better priority waits. With an empty queue nothing changes.

## Holding Adobe

- **Phases with budgets.** Run `phase --project ROOT --phase recover|edit|export|qc|correction|delivery|closeout`
  at each phase change. `budget --project ROOT` reports minutes and tokens against the phase budget (exit 3 when
  over). Codex tokens are read from the thread's rollout. Elsewhere, pass `--tokens N`. Default budgets (in
  `~/.splice87/scheduler/policy.json`): recover 15 min / 150K, edit 60 / 400K, export 20 / 60K, qc 15 / 100K,
  correction 30 / 200K, delivery 15 / 60K, closeout 30 / 120K.
- **Bounded QC and correction.** At most 2 QC and 2 correction cycles per deliverable per director round. A third is
  refused (`BOUNDED`, exit 3). Keep the latest playable export, write the remaining defects into the handoff, take
  a checkpoint and release. Only new director feedback opens a round: `cycles --project ROOT new-round --feedback "..."`.
- **Checkpoints are the preemption points.** After every save that ends a unit of work, run
  `checkpoint --project ROOT --note "..."`. It writes a persistent checkpoint in `.film-editor/scheduler/`. If another
  production waits at a better priority, or you are over the occupancy budget (45 min while someone waits) or the
  phase budget, it releases Premiere, re-queues you and hands over (`YIELDED`, exit 10). Then stop Adobe work. Exit 4
  means the point is not safe yet: Premiere changed after the last save, or a native operation is unconfirmed.
  Save and checkpoint again. `--release` yields even when nobody waits.
- **Offline work releases.** Before unrelated analysis, research, writing or long offline steps, run
  `offline --project ROOT --note "..."`. If the lease is safely releasable, it is released and you are re-queued.
- **Compaction releases.** In Claude Code, the PreCompact hook runs `adobe_scheduler.py precompact`
  (install it with `adobe_scheduler.py install-hook --settings <config>/settings.json`). In Codex, run it yourself
  when the context is near its limit. It always writes a persistent checkpoint, releases the lease when that is
  safe and another production waits, and never blocks compaction. While nobody waits the lease stays, so a build
  running between two saves goes on; a later waiter gets it by the idle rule below.

## Automatic release by the scheduler

Every `request`, `wait`, `status` and claim runs a scheduling pass. A live holder's Premiere lease is released on
its behalf only when someone waits and all of these hold:

- no native operation is journaled and unconfirmed, and no live After Effects, Photoshop or Illustrator operation belongs to it;
- the newest `.prproj` of the production was saved after the last Premiere mutation (`premiere_client.py` records
  every mutation);
- the holder declared compaction or offline work, its Codex turn has ended, or it made no Premiere change for
  `idle_release_s` (5 min). That last test also covers a compaction no hook announced.

The release re-checks the lease generation under the lease lock. It logs to the production's events and to
`leases/recoveries.jsonl`, leaves a notice for the holder (`scheduler/notices/`) and re-queues the holder at its
priority. No process is ever signalled. A preempted holder that is still not safely releasable after
`preempt_grace_s` (10 min) is logged to the coordination log as overdue. That entry is a record, not a request for
the director to arbitrate.

## Enforcement (participation is not optional)

- **Write boundary.** Every Premiere mutation passes `write_gate`. That covers `premiere_client.py` for every
  harness, and a PreToolUse hook on `mcp__premiere-connector__*` for Claude Code's own connector tools. It refuses a
  writer that does not hold an existing lease, anyone but the grantee while a grant is open, and a preempted holder
  past its grace period (saving stays allowed, so the holder can reach its checkpoint). With no lease and no queue
  it never refuses.
- **After Effects and Photoshop.** `adobe_common.application_operation` asks `op_gate` before every new operation.
  A running operation always finishes. The next one does not start while a better-priority request waits, while
  the app is granted to someone else, or once another production has waited longer than `max_hold_while_waiting_s`.
  A waiting AE/PS request is granted as soon as no operation runs. An `uncertain` operation lease still blocks
  until `session.py recover --app` resolves it, because the application may still be executing.
- **Illustrator rehearsal.** The same operation gate checks an idle handover under the existing queue lock.
  It never calls `tick`, clears a holder or sends a preemption notice. A conflicting lease, another request,
  unreadable state or unavailable broker defers the study. An operation needs a fresh coordinator handover,
  its own non-waiting reservation and an empty workspace. See [the rehearsal](creative-lab/film-school/motion-lab.md#illustrator-admission-and-proof).
- **Session ownership.** Every Codex thread shares the app-server pid. A Codex thread whose last turn ended more
  than 2 h ago (`SPLICE87_CODEX_THREAD_GONE_S`) no longer owns its leases, though the pid lives on. `session.py`
  treats them as stale, so the existing claim takeover and `recover` work per session. A thread with an open turn
  owns its leases however quiet it is.
- **Measured budgets.** Time is measured from the claim. Tokens are measured from the Codex rollout or the Claude Code
  transcript (recorded by the PreToolUse hook). `--tokens` is used only when nothing can be measured. Besides the
  phase budgets, the whole hold has a measured budget (`lease_budget`: 90 min / 600K tokens). Over it, with anyone
  waiting, the holder is preempted.
- **Hooks.** `install-hook --settings <claude config>/settings.json` adds PreCompact and the Premiere PreToolUse
  hook. `install-hook --codex --settings <codex home>/hooks.json` adds PreCompact for Codex. Both keep every
  existing hook and setting and write a one-time `.bak-adobe-scheduler` backup. The hooks call the script through
  `~/.agents/skills/splice87`, so a runtime switch never breaks them. They do nothing when the link is absent.

## Limits

- After Effects, Photoshop and Illustrator leases are per operation. The scheduler gates new operations and never releases one.
- Releasing the lease does not close the holder's project in Premiere. The next holder opens its own project
  through `session.py startup` (`references/app-lifecycle.md`).
- A process that talks to Premiere without `premiere_client.py` or the hooked connector tools is not stopped. The
  gates guard SPLICE87's own paths; they are not a security boundary.

`adobe_scheduler.py status [--json]` shows the holder, idle time, phase and budget, whether its lease is safely
releasable, and the queue.
