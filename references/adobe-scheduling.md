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
  safe, and never blocks compaction.

## Automatic release by the scheduler

Every `request`, `wait`, `status` and claim runs a scheduling pass. A live holder's Premiere lease is released on
its behalf only when someone waits and all of these hold:

- no native operation is journaled and unconfirmed, and no live After Effects or Photoshop operation belongs to it;
- the newest `.prproj` of the production was saved after the last Premiere mutation (`premiere_client.py` records
  every mutation);
- the holder declared compaction or offline work, or made no Premiere change for `idle_release_s` (5 min).

The release re-checks the lease generation under the lease lock. It logs to the production's events and to
`leases/recoveries.jsonl`, leaves a notice for the holder (`scheduler/notices/`) and re-queues the holder at its
priority. No process is ever signalled. A preempted holder that is still not safely releasable after
`preempt_grace_s` (10 min) is logged to the coordination log as overdue. That entry is a record, not a request for
the director to arbitrate.

## Limits

- After Effects and Photoshop leases are per operation. The scheduler waits for them but releases only the Premiere
  lease, which is the long-lived one.
- Releasing the lease does not close the holder's project in Premiere. The next holder opens its own project
  through `session.py startup` (`references/app-lifecycle.md`).
- Sessions that bypass the scheduler and the lease are not stopped. This is cooperation between SPLICE87 sessions,
  not a security boundary.

`adobe_scheduler.py status [--json]` shows the holder, idle time, phase and budget, whether its lease is safely
releasable, and the queue.
