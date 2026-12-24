#!/usr/bin/env python3
"""Adobe scheduler: priority queue, budgets, cooperative preemption and automatic handover for Premiere access
between SPLICE87 sessions, so the director never has to negotiate who gets Adobe.

Why (incident 2026-12-20, Eurotrip Ep 01 "Annecy"): one Codex session held the Premiere lease from 10:43 to past
13:00. Through three context compactions and repeated QC/correction rounds it consumed about 979K new tokens, while Non
Sequitur waited for Premiere and After Effects. The director had to type "PRIORITY: FINISH AND RELEASE ADOBE
IMMEDIATELY" to get it released, and the lease was claimed again four minutes later. No rule stopped it.
Session leases see only whether a process is alive, and every Codex thread shares one app-server pid, so the lease
never looked stale. Nothing bounded QC rounds, time or tokens, nothing let a waiting production ask for the
resource, and nothing released it while the holder was compacting or doing offline work.

This layer sits on top of session.py leases and does not replace them: leases still decide who may write.
The scheduler decides who should hold them next, and when a holder must give them up.

  * Queue: `request` records who needs which app, for which production, at which priority (urgent < deadline <
    normal < background; the director's standing order per production in `priority set`). `wait` loops with a bound
    until the request is granted. session.py `claim --premiere` refuses a claimant while a live grant belongs to
    someone else, or while a live request with a better priority is waiting.
  * Budgets: `phase` opens a production phase (recover, edit, export, qc, correction, delivery, closeout) with a time
    and token budget. QC and correction cycles are bounded per deliverable and director round (default 2 each).
    Past the bound, the holder delivers the latest playable export, documents what remains and releases.
  * Cooperative preemption: when a better-priority request waits, or the holder is over its occupancy or phase
    budget while anyone waits, the scheduler marks the holder preempted. The holder's next `checkpoint` (taken only
    when no native operation is unconfirmed and the project was saved after the last Premiere mutation) releases the
    Premiere lease, re-queues the holder at its priority and hands over to the next waiter (exit 10, YIELDED).
  * Safe automatic release: a holder that is compacting, doing unrelated analysis or working offline does not keep an
    exclusive lease when it is safely releasable. Safely releasable means no unconfirmed native operation, no live
    Adobe application operation of the same holder, the newest .prproj saved after the last Premiere
    mutation, and no mutation for `idle_release_s`. `precompact` (a Claude Code PreCompact hook, or run by hand
    before a Codex compaction) writes a persistent checkpoint first, and keeps the lease while nobody else
    waits. `offline` declares offline work. `tick`, which
    every waiter runs, releases an idle, safely releasable lease on the holder's behalf when someone waits. It
    re-checks the lease generation under the lease lock and never signals a process.
  * Handover: when the lease is free, the best waiter is granted it for `grant_ttl_s`. Its `wait` returns 0 and it
    claims through session.py. An unclaimed grant passes to the next waiter.

Tokens are measured from the Codex rollout of the holder's thread (input minus cached input plus output, the
same measure as the incident's 979K figure). For other harnesses they are taken from `--tokens`; when neither is
available the output says "unmeasured".

Exit codes: 0 ok; 2 refused; 3 over budget or past a cycle bound; 4 not safely releasable (save first);
10 yielded (lease released: stop Adobe work); 75 wait timed out.
"""
import argparse
import datetime as dt
import glob
import json
import os
import random
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import session as S  # noqa: E402

PRIORITIES = {"urgent": 0, "deadline": 1, "normal": 2, "background": 3}
PHASES = ("recover", "edit", "export", "qc", "correction", "delivery", "closeout")
CYCLE_PHASES = ("qc", "correction")
DEFAULT_POLICY = {
    "phase_budgets": {           # minutes, new tokens (input - cached + output)
        "recover": {"minutes": 15, "tokens": 150_000},
        "edit": {"minutes": 60, "tokens": 400_000},
        "export": {"minutes": 20, "tokens": 60_000},
        "qc": {"minutes": 15, "tokens": 100_000},
        "correction": {"minutes": 30, "tokens": 200_000},
        "delivery": {"minutes": 15, "tokens": 60_000},
        "closeout": {"minutes": 30, "tokens": 120_000},
    },
    "max_cycles": {"qc": 2, "correction": 2},
    "lease_budget": {"minutes": 90, "tokens": 600_000},   # whole Premiere hold, measured, with or without phases
    "max_hold_while_waiting_s": 2700,    # 45 min of Premiere while another production waits
    "preempt_grace_s": 600,              # time a preempted holder has to reach a checkpoint before it is logged overdue
    "idle_release_s": 300,               # no Premiere mutation this long + saved + nothing in flight = safely releasable
    "grant_ttl_s": 600,
    "wait_max_s": 3600,
}
YIELDED, OVER, UNSAFE, TIMEOUT = 10, 3, 4, 75


# ---------------------------------------------------------------- state

def home():
    return S.DATA / "scheduler"


def queue_path():
    return home() / "queue.json"


def activity_path(app="premiere"):
    return home() / "activity" / f"{app}.json"


def policy():
    p = json.loads(json.dumps(DEFAULT_POLICY))
    over = S.load(home() / "policy.json", {}) or {}
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(p.get(k), dict):
            for kk, vv in v.items():
                p[k][kk] = {**p[k].get(kk, {}), **vv} if isinstance(vv, dict) else vv
        else:
            p[k] = v
    return p


def load_queue():
    q = S.load(queue_path(), None) or {}
    q.setdefault("requests", [])
    q.setdefault("occupancy", {})
    q.setdefault("priorities", {})
    return q


def log(event):
    event = {"at": S.now(), **event}
    path = home() / "events.jsonl"
    S.refuse_real_state(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(event) + "\n")
    return event


def coordination_note(text):
    """Overdue preemptions are written to the shared coordination log so every session sees them. This records;
    it never asks the director to arbitrate."""
    path = S.DATA / "coordination" / "COORDINATION.md"
    try:
        S.refuse_real_state(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as f:
            f.write(f"- {S.now()} adobe_scheduler: {text}\n")
    except OSError:
        pass


def age_s(stamp):
    try:
        return max(0.0, (dt.datetime.now().astimezone() - dt.datetime.fromisoformat(stamp)).total_seconds())
    except (TypeError, ValueError):
        return None


def ident(env):
    return S.owner_of(env)


def same(a, b):
    return S.same_process(a, b)


def live(holder, project=None):
    """The requester still exists: its process is alive and, for a Codex thread, the thread was not retired from
    the production (every Codex thread shares the app-server pid, so the pid alone cannot tell)."""
    if not S.alive(holder):
        return False
    try:
        return not S.retired_thread(project, (holder or {}).get("thread_id"))
    except ValueError:
        return True


def level(name):
    if name not in PRIORITIES:
        raise SystemExit(f"priority must be one of {', '.join(PRIORITIES)}")
    return PRIORITIES[name]


# ---------------------------------------------------------------- measurement

def codex_tokens(holder):
    """New tokens of a Codex thread so far (input - cached + output), or None."""
    thread = (holder or {}).get("thread_id")
    cfg = (holder or {}).get("config_dir")
    if not thread or not cfg:
        return None
    base = Path(os.path.expanduser(cfg)) / "sessions"
    files = glob.glob(str(base / "**" / f"rollout-*{thread}.jsonl"), recursive=True)
    if not files:
        return None
    total = None
    try:
        with open(max(files, key=os.path.getmtime), "rb") as f:
            for raw in f:
                if b'"token_count"' not in raw:
                    continue
                try:
                    info = (json.loads(raw).get("payload") or {}).get("info") or {}
                except ValueError:
                    continue
                use = info.get("total_token_usage")
                if use:
                    total = use
    except OSError:
        return None
    if not total:
        return None
    return int(total.get("input_tokens", 0)) - int(total.get("cached_input_tokens", 0)) + int(total.get("output_tokens", 0))


def claude_tokens(transcript):
    """New tokens of a Claude Code session (input + cache writes + output, cache reads excluded), or None."""
    if not transcript:
        return None
    total, seen = 0, set()
    try:
        with open(os.path.expanduser(transcript), "rb") as f:
            for raw in f:
                if b'"usage"' not in raw:
                    continue
                try:
                    msg = (json.loads(raw).get("message") or {})
                except ValueError:
                    continue
                u, mid = msg.get("usage") or {}, msg.get("id")
                if not u or (mid and mid in seen):     # one API message is logged once per content block
                    continue
                seen.add(mid)
                total += int(u.get("input_tokens", 0)) + int(u.get("cache_creation_input_tokens", 0)) \
                    + int(u.get("output_tokens", 0))
    except OSError:
        return None
    return total


def transcript_of(holder):
    """The Claude Code transcript a PreToolUse hook recorded for this holder, if any."""
    return (S.load(home() / "transcripts.json", {}) or {}).get(str((holder or {}).get("pid")))


def tokens_of(holder, reported=None):
    """Measured first: the Codex rollout of the thread, else the Claude Code transcript the hook recorded. A number
    the agent reports is used only when nothing can be measured."""
    measured = codex_tokens(holder)
    if measured is None:
        measured = claude_tokens(transcript_of(holder))
    return measured if measured is not None else reported


def newest_prproj(project):
    """mtime of the newest saved .prproj of the production (backups, auto-saves and AppleDouble files excluded)."""
    best = None
    root = Path(project)
    for depth in ("*.prproj", "*/*.prproj", "*/*/*.prproj"):
        for p in root.glob(depth):
            parts = {x.lower() for x in p.parts}
            if p.name.startswith("._") or any("auto-save" in x or "backup" in x or x == "_rollback" for x in parts):
                continue
            try:
                m = p.stat().st_mtime
            except OSError:
                continue
            best = m if best is None or m > best else best
    return best


def note_activity(app, project, tool, holder=None):
    """Called by premiere_client before every Premiere mutation. Cheap and never raises."""
    try:
        lease = S.load(S.application_lease_path(app), {}) or {}
        S.save(activity_path(app), {"at": S.now(), "epoch": time.time(), "project": str(project or ""),
                                    "tool": tool, "generation": lease.get("generation"),
                                    "holder": ident(holder) if holder else lease.get("holder")})
    except Exception:
        pass


def releasable(lease):
    """(True, why) when the Premiere lease can be released without losing work, else (False, why)."""
    project = lease.get("project")
    if not project:
        return False, "the lease names no project"
    try:
        flight = S.inflight_operations(project, strict=True)
    except (OSError, ValueError) as e:
        return False, f"operation journals unreadable: {e}"
    if flight:
        return False, f"{len(flight)} native operation(s) started and not confirmed"
    for app in S.OPERATION_APPS:
        op = S.load(S.application_lease_path(app), None) or {}
        if op and same(op.get("holder"), lease.get("holder")) and S.alive((op.get("operation") or {})):
            return False, f"a live {app} operation of the same holder"
    act = S.load(activity_path("premiere"), {}) or {}
    if act.get("generation") not in (None, lease.get("generation")):
        act = {}                          # activity of an earlier holder says nothing about this one
    saved = newest_prproj(project)
    last = act.get("epoch")
    if last is not None and (saved is None or saved < last):
        return False, "Premiere was changed after the last save of the project"
    if last is None and saved is None:
        return False, "no saved .prproj found in the production"
    return True, "saved after the last mutation; nothing in flight"


def idle_s():
    act = S.load(activity_path("premiere"), {}) or {}
    lease = S.load(S.PREMIERE_LEASE, {}) or {}
    if act.get("generation") == lease.get("generation") and act.get("epoch"):
        return time.time() - act["epoch"]
    return age_s(lease.get("claimed_at"))


# ---------------------------------------------------------------- scheduling core

def waiting(q, app="premiere"):
    rows = [r for r in q["requests"] if r["state"] in ("waiting", "granted") and app in r["apps"] and live(r["holder"], r.get("project"))]
    return sorted(rows, key=lambda r: (r["priority"], r["requested_at"]))


def occupancy(q, lease):
    gen = str(lease.get("generation"))
    o = q["occupancy"].get(gen)
    if o is None:
        o = {"generation": gen, "project": lease.get("project"), "holder": lease.get("holder"),
             "since": lease.get("claimed_at") or S.now(), "priority": holder_priority(q, lease),
             "phase": None, "cycles": {}, "preempt": None, "state": "active",
             "tokens_at_claim": tokens_of(lease.get("holder"))}
        q["occupancy"] = {k: v for k, v in q["occupancy"].items() if k == gen or v.get("project")}
        q["occupancy"][gen] = o
    return o


def holder_priority(q, lease):
    for r in q["requests"]:
        if same(r.get("holder"), lease.get("holder")) and r.get("state") in ("claimed", "granted"):
            return r["priority"]
    prod = Path(lease.get("project") or "").name
    return q["priorities"].get(prod, PRIORITIES["normal"])


def release_on_behalf(lease, reason):
    """Remove the Premiere lease of a live holder that is safely releasable. Under the lease lock, and only if the
    generation is still the one that was judged."""
    with S.locked(S.PREMIERE_LEASE):
        cur = S.load(S.PREMIERE_LEASE, None)
        if not cur or cur.get("generation") != lease.get("generation"):
            return False
        ok, why = releasable(cur)
        if not ok:
            return False
        S.PREMIERE_LEASE.unlink(missing_ok=True)
    project = lease.get("project")
    event = {"event": "scheduler-release", "lease": S.PREMIERE_LEASE.name, "from": lease.get("holder"),
             "generation": lease.get("generation"), "reason": reason, "safe": why}
    try:
        S.log_event(project, event)
    except Exception:
        pass
    rec = S.DATA / "leases" / "recoveries.jsonl"
    try:
        rec.parent.mkdir(parents=True, exist_ok=True)
        with rec.open("a") as f:
            f.write(json.dumps({"at": S.now(), **event}) + "\n")
    except OSError:
        pass
    return True


def requeue(q, holder, project, priority, note):
    q["requests"].append({"id": uuid.uuid4().hex[:12], "holder": ident(holder), "project": project,
                          "production": Path(project or "").name, "apps": ["premiere"], "priority": priority,
                          "requested_at": S.now(), "state": "waiting", "note": note})


def notice_path(holder):
    key = (holder or {}).get("thread_id") or f"{(holder or {}).get('pid')}"
    return home() / "notices" / f"{key}.json"


def tick(q, pol=None, now_s=None, allow_release=True):
    """One scheduling pass under the queue lock: expire, mark preemptions, release safely releasable idle leases,
    grant. Returns a list of what it did."""
    pol = pol or policy()
    did = []
    for r in q["requests"]:
        if r["state"] in ("waiting", "granted") and not live(r["holder"], r.get("project")):
            r["state"] = "abandoned"
            did.append(f"request {r['id']} abandoned (requester gone)")
        if r["state"] == "granted" and (age_s(r.get("granted_at")) or 0) > pol["grant_ttl_s"]:
            r["state"] = "waiting"
            r["deferred_until"] = time.time() + pol["grant_ttl_s"]   # the next waiter gets its turn first
            did.append(f"grant to {r['production']} expired unclaimed")
    q["requests"] = [r for r in q["requests"] if r["state"] in ("waiting", "granted")
                     or (age_s(r.get("requested_at")) or 0) < 86400]
    lease = S.load(S.PREMIERE_LEASE, None)
    queue = waiting(q)
    if lease and S.alive(lease.get("holder")):
        o = occupancy(q, lease)
        others = [r for r in queue if not same(r["holder"], lease.get("holder"))]
        if others:
            top = others[0]
            held = age_s(o["since"]) or 0
            reasons = []
            if top["priority"] < o["priority"]:
                reasons.append(f"{top['production']} waits at a better priority")
            if held > pol["max_hold_while_waiting_s"]:
                reasons.append(f"held {held / 60:.0f} min while {top['production']} waits")
            ph = o.get("phase") or {}
            budget = pol["phase_budgets"].get(ph.get("name") or "", {})
            if ph and budget and (age_s(ph.get("started")) or 0) > budget.get("minutes", 1e9) * 60:
                reasons.append(f"phase {ph['name']} over its {budget['minutes']} min budget")
            reasons += lease_over_budget(o, pol, lease.get("holder"))
            if reasons and not o.get("preempt"):
                o["preempt"] = {"at": S.now(), "reason": "; ".join(reasons), "for": top["id"]}
                S.save(notice_path(lease.get("holder")), {"at": S.now(), "kind": "preempt", "reason": o["preempt"]["reason"],
                                                          "action": "save, run `adobe_scheduler.py checkpoint`: it releases Premiere"})
                log({"event": "preempt", "generation": o["generation"], "reason": o["preempt"]["reason"]})
                did.append(f"preempt requested: {o['preempt']['reason']}")
            idle = idle_s() or 0
            safe, why = releasable(lease)
            thread, quiet = S.codex_thread_state(lease.get("holder"))
            if thread == "idle" and (quiet or 0) >= pol["idle_release_s"]:
                o["state"] = "offline"          # the Codex turn ended: nobody is driving Premiere
            if allow_release and safe and (o.get("state") in ("compacting", "offline") or idle >= pol["idle_release_s"]):
                reason = (f"holder {o.get('state')}" if o.get("state") in ("compacting", "offline")
                          else f"no Premiere change for {idle / 60:.0f} min") + f" while {top['production']} waits"
                if release_on_behalf(lease, reason):
                    requeue(q, lease.get("holder"), lease.get("project"), o["priority"], "re-queued after " + reason)
                    S.save(notice_path(lease.get("holder")), {"at": S.now(), "kind": "released", "reason": reason,
                                                              "action": "your Premiere lease was released safely; "
                                                                        "you are re-queued. Continue offline work; "
                                                                        "`wait` before Adobe work."})
                    log({"event": "auto-release", "generation": lease.get("generation"), "reason": reason})
                    did.append(f"released Premiere safely: {reason}")
                    lease = None
            elif o.get("preempt") and not o["preempt"].get("overdue") and \
                    (age_s(o["preempt"]["at"]) or 0) > pol["preempt_grace_s"]:
                o["preempt"]["overdue"] = S.now()
                text = (f"preemption overdue: {S.describe(lease.get('holder'))} holds Premiere for "
                        f"{Path(lease.get('project') or '').name} ({o['preempt']['reason']}); not releasable: {why}")
                coordination_note(text)
                log({"event": "preempt-overdue", "generation": o["generation"], "why": why})
                did.append(text)
    if lease is None or not S.alive((lease or {}).get("holder")):
        granted = [r for r in queue if r["state"] == "granted"]
        ready = [r for r in queue if (r.get("deferred_until") or 0) <= time.time()] or queue
        if not granted and ready:
            top = ready[0]
            top["state"], top["granted_at"] = "granted", S.now()
            log({"event": "grant", "request": top["id"], "production": top["production"]})
            did.append(f"granted Premiere to {top['production']}")
    grant_ops(q, did)
    return did


def lease_over_budget(o, pol, holder):
    """Measured whole-hold budget (time from the claim, tokens from the rollout or transcript): never self-reported."""
    b, out = pol.get("lease_budget") or {}, []
    held = (age_s(o.get("since")) or 0) / 60
    if b.get("minutes") and held > b["minutes"]:
        out.append(f"held {held:.0f} min, over the {b['minutes']} min hold budget")
    now_t, start = tokens_of(holder), o.get("tokens_at_claim")
    if b.get("tokens") and now_t is not None and start is not None and now_t - start > b["tokens"]:
        out.append(f"{now_t - start:,} tokens since the claim, over the {b['tokens']:,} hold budget")
    return out


OP_APPS = S.OPERATION_APPS


def op_busy(app):
    """True while an Adobe operation lease exists and its holder is alive (or it is uncertain)."""
    lease = S.load(S.application_lease_path(app), None)
    if not lease:
        return False
    return lease.get("state") == "uncertain" or S.alive(lease.get("holder"))


def grant_ops(q, did):
    """AE, Photoshop and Illustrator have per-operation leases. A waiting request for one of them is granted when no operation
    runs; from then on op_gate keeps other sessions from starting new operations until it has had its turn."""
    for app in OP_APPS:
        rows = waiting(q, app)
        if not rows or any(r["state"] == "granted" for r in rows) or op_busy(app):
            continue
        ready = [r for r in rows if (r.get("deferred_until") or 0) <= time.time()] or rows
        top = ready[0]
        if "premiere" in top["apps"]:
            continue                            # granted with Premiere, through the Premiere lease
        top["state"], top["granted_at"] = "granted", S.now()
        log({"event": "grant", "request": top["id"], "production": top["production"], "app": app})
        did.append(f"granted {app} to {top['production']}")


def illustrator_window(env, project, *, claim=False):
    """Admit one coordinated, idle rehearsal without ticking, yielding or preempting any production.

    Even a lower-priority production or an uncertain lease wins. Never repair an unreadable queue.
    A direct handover may arrive between jobs with no queued request.
    """
    try:
        with S.locked(queue_path(), nowait=True):
            for app in ("premiere", "after-effects", "photoshop", "media-encoder"):
                try:
                    S.application_lease_path(app).lstat()
                except FileNotFoundError:
                    continue
                return f"defer Illustrator while a {app} lease exists"
            path = queue_path()
            if path.is_symlink():
                return "cannot establish scheduler ownership"
            try:
                queue = json.loads(path.read_text())
            except FileNotFoundError:
                return None
            if not isinstance(queue, dict) or type(queue.get("requests")) is not list:
                return "invalid scheduler queue"
            grant = None
            for row in queue["requests"]:
                if row["state"] in ("claimed", "abandoned", "cancelled"):
                    continue
                if row["state"] not in ("waiting", "granted"):
                    return "unknown scheduler request state"
                if (grant or row["state"] != "granted" or row["apps"] != ["illustrator"]
                        or not same(row["holder"], ident(env)) or not same_path(row["project"], project)):
                    return "defer Illustrator while another request is active"
                age = age_s(row.get("granted_at"))
                if age is None or age > policy()["grant_ttl_s"]:
                    return "Illustrator grant is missing or expired"
                grant = row
            if claim and grant:
                grant.update(state="claimed", claimed_at=S.now())
                S.save(path, queue)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, S.LockBusy, SystemExit):
        return "cannot verify an idle scheduler window"
    return None


def op_gate(app, env, project=None):
    """For adobe_common.application_operation: a reason to refuse starting a NEW After Effects / Photoshop
    operation, or None. A running operation always finishes; what stops starvation is that nobody may start the
    next one while a better-priority request waits, while a grant belongs to someone else, or once another
    production has waited longer than max_hold_while_waiting_s. With an empty queue it is always None."""
    if app == "illustrator":
        return illustrator_window(env, project, claim=True)
    try:
        with S.locked(queue_path(), wait=5.0):
            q = load_queue()
            tick(q)
            me = ident(env)
            rows = waiting(q, app)
            mine = next((r for r in rows if same(r["holder"], me)), None)
            reason = None
            for r in rows:
                if same(r["holder"], me):
                    continue
                if r["state"] == "granted":
                    reason = f"{app} is granted to {r['production']}"
                elif mine is None and r["priority"] < q["priorities"].get(Path(project or "").name, PRIORITIES["normal"]) \
                        or mine is not None and r["priority"] < mine["priority"]:
                    reason = f"{r['production']} waits for {app} at a better priority"
                elif (age_s(r["requested_at"]) or 0) > policy()["max_hold_while_waiting_s"]:
                    reason = f"{r['production']} has waited {(age_s(r['requested_at']) or 0) / 60:.0f} min for {app}"
                if reason:
                    break
            if reason is None and mine is not None:
                mine["state"], mine["claimed_at"] = "claimed", S.now()
            S.save(queue_path(), q)
    except SystemExit:
        return None
    if reason:
        log({"event": "op-refused", "app": app, "reason": reason})
        return f"{reason}. Queue with `adobe_scheduler.py request --apps {app}` and `wait`; the handover is automatic."
    return None


SAVE_TOOLS = ("save",)


def write_gate(env, tool, project=None, transcript=None, release=True):
    """The Adobe write boundary (premiere_client.py and the Premiere MCP PreToolUse hook): a reason to refuse this
    Premiere mutation, or None. It records the mutation, and the Claude Code transcript for measured budgets.
    Refuses: a writer that does not hold an existing Premiere lease; a grant that belongs to someone else; a
    preempted holder past its grace (only saving stays allowed, so it can reach its checkpoint). With no lease and
    no queue it never refuses, so tools that predate the scheduler behave as before."""
    if transcript and env.get("pid"):
        try:
            with S.locked(home() / "transcripts.json", wait=2.0):
                t = S.load(home() / "transcripts.json", {}) or {}
                t[str(env["pid"])] = transcript
                S.save(home() / "transcripts.json", t)
        except SystemExit:
            pass
    reason = None
    try:
        with S.locked(queue_path(), wait=5.0):
            q = load_queue()
            tick(q, allow_release=release)       # under the caller's Premiere lease lock: never release from here
            lease = S.load(S.PREMIERE_LEASE, None)
            if lease and S.alive(lease.get("holder")) and not same(lease.get("holder"), env):
                reason = f"Premiere is held by {S.describe(lease.get('holder'))} for {Path(lease.get('project') or '').name}"
            elif lease and same(lease.get("holder"), env):
                o = occupancy(q, lease)
                pre = o.get("preempt") or {}
                saving = any(k in tool.lower() for k in SAVE_TOOLS)
                if pre and not saving and (age_s(pre.get("at")) or 0) > policy()["preempt_grace_s"]:
                    reason = (f"preempted {pre.get('at')} ({pre.get('reason')}) and past the grace period: save, then "
                              "`adobe_scheduler.py checkpoint` releases Premiere")
            elif not lease:
                g = next((r for r in waiting(q) if r["state"] == "granted"), None)
                if g and not same(g["holder"], env):
                    reason = f"Premiere is granted to {g['production']}"
            S.save(queue_path(), q)
    except SystemExit:
        return None
    if reason:
        log({"event": "write-refused", "tool": tool, "reason": reason, "by": ident(env)})
        return "BLOCKED by the Adobe scheduler: " + reason
    note_activity("premiere", project or (S.load(S.PREMIERE_LEASE, {}) or {}).get("project"), tool, env)
    return None


def run_tick():
    with S.locked(queue_path()):
        q = load_queue()
        did = tick(q)
        S.save(queue_path(), q)
    return did


def claim_refusal(env, project, app="premiere"):
    """For session.py claim: a reason to refuse this claimant, or None. With an empty queue it is always None, so
    sessions that never use the scheduler are unaffected."""
    try:
        with S.locked(queue_path(), wait=5.0):
            q = load_queue()
            tick(q)
            S.save(queue_path(), q)
    except SystemExit:
        return None
    me = ident(env)
    if my_lease(env):
        return None               # a holder renewing its own lease is preempted at its next checkpoint, not mid-work
    rows = waiting(q, app)
    mine = next((r for r in rows if same(r["holder"], me)), None)
    for r in rows:
        if same(r["holder"], me):
            continue
        if r["state"] == "granted":
            return (f"BLOCKED: the Adobe scheduler granted {app} to {r['production']} ({S.describe(r['holder'])}). "
                    f"Queue with `adobe_scheduler.py request` and `wait`; the handover is automatic.")
        if mine is None or r["priority"] < mine["priority"]:
            prod = Path(project).name
            standing = q["priorities"].get(prod, PRIORITIES["normal"])
            if mine is None and r["priority"] >= standing:
                continue          # an unqueued claimant of the same or better standing priority is not overtaken
            return (f"BLOCKED: {r['production']} is waiting for {app} at a better priority. Queue with "
                    f"`adobe_scheduler.py request --project ...` and `wait`; the scheduler hands over automatically.")
    return None


def claimed(env, project, generation):
    """For session.py claim: mark this session's request claimed and open its occupancy record."""
    try:
        with S.locked(queue_path(), wait=5.0):
            q = load_queue()
            me = ident(env)
            prio = None
            for r in q["requests"]:
                if same(r["holder"], me) and r["state"] in ("waiting", "granted"):
                    r["state"], r["claimed_at"], prio = "claimed", S.now(), r["priority"]
            o = q["occupancy"].setdefault(str(generation), {
                "generation": str(generation), "project": str(project), "holder": me, "since": S.now(),
                "phase": None, "cycles": {}, "preempt": None, "state": "active", "tokens_at_claim": tokens_of(me)})
            o["priority"] = prio if prio is not None else q["priorities"].get(Path(project).name, PRIORITIES["normal"])
            S.save(queue_path(), q)
    except SystemExit:
        pass


# ---------------------------------------------------------------- holder helpers

def same_path(a, b):
    try:
        return Path(a).resolve() == Path(b).resolve()
    except (TypeError, OSError):
        return False


def my_lease(env, project=None):
    lease = S.load(S.PREMIERE_LEASE, None)
    if lease and same(lease.get("holder"), env) and (project is None or same_path(lease.get("project"), project)):
        return lease
    return None


def cycles_path(project):
    return Path(project) / ".film-editor" / "scheduler" / "cycles.json"


def persistent_checkpoint(project, env, note, kind, tokens=None, extra=None):
    """A checkpoint that survives compaction and process loss, beside the production."""
    doc = {"at": S.now(), "kind": kind, "by": ident(env), "note": note, "tokens": tokens,
           "lease": (S.load(S.PREMIERE_LEASE, {}) or {}).get("generation"), **(extra or {})}
    path = Path(project) / ".film-editor" / "scheduler" / "checkpoint.json"
    S.save(path, doc)
    with (path.parent / "checkpoints.jsonl").open("a") as f:
        f.write(json.dumps(doc) + "\n")
    return path


def saved_checkpoint(project, env, tool):
    """Called by premiere_client.py after every successful Premiere save: needs no agent and no hook."""
    lease = S.load(S.PREMIERE_LEASE, {}) or {}
    safe, why = releasable(lease) if lease.get("project") else (True, "no Premiere lease")
    return persistent_checkpoint(project, env, f"after {tool}", "save", tokens_of(env), {"safe": safe, "safe_why": why})


def yield_lease(q, env, lease, reason):
    """Holder-side release at a saved checkpoint: release, re-queue, hand over."""
    o = occupancy(q, lease)
    state = S.release_one(S.PREMIERE_LEASE, env, lease.get("project"))
    if state != "mine":
        return False
    requeue(q, env, lease.get("project"), o["priority"], "re-queued after yielding: " + reason)
    log({"event": "yield", "generation": lease.get("generation"), "reason": reason})
    notice_path(env).unlink(missing_ok=True)
    tick(q)
    return True


# ---------------------------------------------------------------- commands

def cmd_request(a):
    env = S.environment(a.harness)
    project = S.project_dir(a.project, strict=False)
    apps = [x.strip() for x in a.apps.split(",") if x.strip()]
    with S.locked(queue_path()):
        q = load_queue()
        prio = level(a.priority) if a.priority else q["priorities"].get(Path(project).name, PRIORITIES["normal"])
        me = ident(env)
        row = next((r for r in q["requests"] if same(r["holder"], me) and r["state"] in ("waiting", "granted")), None)
        if row:
            row["priority"] = min(row["priority"], prio)
        else:
            row = {"id": uuid.uuid4().hex[:12], "holder": me, "project": str(project), "production": Path(project).name,
                   "apps": apps, "priority": prio, "requested_at": S.now(), "state": "waiting", "note": a.note}
            q["requests"].append(row)
        tick(q)
        S.save(queue_path(), q)
        pos = next((i for i, r in enumerate(waiting(q, apps[0])) if r["id"] == row["id"]), None)
    log({"event": "request", "request": row["id"], "production": row["production"], "priority": prio})
    print(json.dumps({"id": row["id"], "state": row["state"], "position": pos}))
    return 0


def cmd_wait(a):
    deadline = time.monotonic() + (a.wait_max if a.wait_max is not None else policy()["wait_max_s"])
    delay = 5.0
    while True:
        with S.locked(queue_path()):
            q = load_queue()
            did = tick(q)
            S.save(queue_path(), q)
            row = next((r for r in q["requests"] if r["id"] == a.id), None)
        for d in did:
            print(f"scheduler: {d}")
        if not row or row["state"] in ("abandoned", "cancelled"):
            print(f"request {a.id} is {row['state'] if row else 'unknown'}")
            return 2
        if row["state"] in ("granted", "claimed"):
            print(f"GRANTED: claim now with `session.py claim --project \"{row['project']}\" --premiere` "
                  f"(the grant lapses after {policy()['grant_ttl_s']} s)")
            return 0
        if time.monotonic() >= deadline:
            lease = S.load(S.PREMIERE_LEASE, {}) or {}
            print(f"still waiting: Premiere held by {S.describe(lease.get('holder'))} for "
                  f"{Path(lease.get('project') or '').name}. The scheduler keeps your place; run `wait` again.")
            return TIMEOUT
        time.sleep(min(delay, max(0.5, deadline - time.monotonic())) * random.uniform(0.8, 1.0))
        delay = min(60.0, delay * 2)


def cmd_cancel(a):
    with S.locked(queue_path()):
        q = load_queue()
        for r in q["requests"]:
            if r["id"] == a.id and r["state"] in ("waiting", "granted"):
                r["state"] = "cancelled"
        tick(q)
        S.save(queue_path(), q)
    return 0


def phase_record(o, pol, name, holder, tokens):
    return {"name": name, "started": S.now(), "tokens_at_start": tokens_of(holder, tokens),
            "budget": pol["phase_budgets"].get(name, {})}


def cmd_phase(a):
    env = S.environment(a.harness)
    project = str(S.project_dir(a.project, strict=False))
    pol = policy()
    if a.phase not in PHASES:
        raise SystemExit(f"phase must be one of {', '.join(PHASES)}")
    cyc = S.load(cycles_path(project), {"round": 1, "deliverables": {}}) or {"round": 1, "deliverables": {}}
    if a.phase in CYCLE_PHASES:
        d = cyc["deliverables"].setdefault(a.deliverable, {})
        n = d.get(a.phase, 0)
        if n >= pol["max_cycles"][a.phase]:
            print(f"BOUNDED: {a.phase} cycle {n + 1} for {a.deliverable} exceeds the limit of "
                  f"{pol['max_cycles'][a.phase]} in director round {cyc['round']}. Keep the latest playable export, "
                  "write the remaining defects into the handoff, take a checkpoint and release Adobe. A new round "
                  "starts only with new director feedback (`cycles new-round`).")
            log({"event": "cycle-bound", "project": project, "phase": a.phase, "deliverable": a.deliverable})
            return OVER
        d[a.phase] = n + 1
        S.save(cycles_path(project), cyc)
    with S.locked(queue_path()):
        q = load_queue()
        lease = my_lease(env, project)
        if lease:
            o = occupancy(q, lease)
            o["phase"] = phase_record(o, pol, a.phase, env, a.tokens)
            o["state"] = "active"
        S.save(queue_path(), q)
    b = pol["phase_budgets"].get(a.phase, {})
    extra = (f", cycle {cyc['deliverables'][a.deliverable][a.phase]}/{pol['max_cycles'][a.phase]}"
             if a.phase in CYCLE_PHASES else "")
    print(f"phase {a.phase}: budget {b.get('minutes')} min, {b.get('tokens'):,} tokens{extra}"
          + ("" if lease else " (no Premiere lease held: budget recorded at the next claim)"))
    return 0


def cmd_cycles(a):
    project = str(S.project_dir(a.project, strict=False))
    cyc = S.load(cycles_path(project), {"round": 1, "deliverables": {}}) or {"round": 1, "deliverables": {}}
    if a.action == "new-round":
        if not (a.feedback or "").strip():
            raise SystemExit("a new round needs the director's new feedback (--feedback)")
        cyc = {"round": cyc.get("round", 1) + 1, "deliverables": {}, "feedback": a.feedback, "at": S.now()}
        S.save(cycles_path(project), cyc)
    print(json.dumps(cyc, indent=2))
    return 0


def budget_view(o, pol, holder, tokens=None):
    ph = o.get("phase") or {}
    if not ph:
        return None
    b = ph.get("budget") or pol["phase_budgets"].get(ph["name"], {})
    mins = (age_s(ph["started"]) or 0) / 60
    now_t = tokens_of(holder, tokens)
    used = None if now_t is None or ph.get("tokens_at_start") is None else now_t - ph["tokens_at_start"]
    over = [f"{mins:.0f}/{b['minutes']} min"] if b.get("minutes") and mins > b["minutes"] else []
    if used is not None and b.get("tokens") and used > b["tokens"]:
        over.append(f"{used:,}/{b['tokens']:,} tokens")
    return {"phase": ph["name"], "minutes": round(mins, 1), "minutes_budget": b.get("minutes"),
            "tokens": used, "tokens_budget": b.get("tokens"), "over": over}


def cmd_budget(a):
    env = S.environment(a.harness)
    project = str(S.project_dir(a.project, strict=False))
    with S.locked(queue_path()):
        q = load_queue()
        lease = my_lease(env, project)
        if not lease:
            print("no Premiere lease held by this session")
            return 0
        o = occupancy(q, lease)
        view = budget_view(o, policy(), env, a.tokens)
        if view and view["over"] and not o.get("preempt"):
            others = [r for r in waiting(q) if not same(r["holder"], env)]
            if others:
                o["preempt"] = {"at": S.now(), "reason": f"phase {view['phase']} over budget ({', '.join(view['over'])})",
                                "for": others[0]["id"]}
        S.save(queue_path(), q)
    if not view:
        print("no phase open: run `adobe_scheduler.py phase`")
        return 0
    tok = "unmeasured" if view["tokens"] is None else f"{view['tokens']:,}/{view['tokens_budget']:,}"
    print(f"phase {view['phase']}: {view['minutes']}/{view['minutes_budget']} min, tokens {tok}"
          + (f" — OVER: {', '.join(view['over'])}. Wrap up: save, checkpoint, hand off." if view["over"] else ""))
    if o.get("preempt"):
        print(f"PREEMPTED: {o['preempt']['reason']}. Save, then `adobe_scheduler.py checkpoint` releases Premiere.")
    return OVER if view["over"] else 0


def cmd_checkpoint(a):
    env = S.environment(a.harness)
    project = str(S.project_dir(a.project, strict=False))
    lease = my_lease(env, project)
    safe, why = releasable(lease) if lease else (True, "no Premiere lease held")
    path = persistent_checkpoint(project, env, a.note, "checkpoint", tokens_of(env, a.tokens),
                                 {"safe": safe, "safe_why": why})
    print(f"checkpoint written: {path}")
    if not lease:
        return 0
    if not safe:
        print(f"NOT A SAFE POINT: {why}. Save the project (and let native operations confirm), then checkpoint again.")
        return UNSAFE
    with S.locked(queue_path()):
        q = load_queue()
        tick(q)
        o = occupancy(q, lease)
        reason = (o.get("preempt") or {}).get("reason")
        yielded = False
        if reason or a.release:
            yielded = yield_lease(q, env, lease, reason or "released at checkpoint")
        S.save(queue_path(), q)
    if yielded:
        print(f"YIELDED: Premiere released at a saved checkpoint ({reason or 'on request'}). You are re-queued at "
              "your priority. Continue offline work; run `adobe_scheduler.py wait` before any Adobe work.")
        return YIELDED
    print("safe point recorded; nobody needs Premiere more urgently: carry on")
    return 0


def release_if_safe(env, kind, note, project=None, tokens=None):
    """Shared by precompact and offline: persistent checkpoint first, then release when safely releasable."""
    lease = my_lease(env, project)
    if not lease:
        return None, "no Premiere lease held by this session"
    project = lease["project"]
    safe, why = releasable(lease)
    persistent_checkpoint(project, env, note, kind, tokens_of(env, tokens), {"safe": safe, "safe_why": why})
    with S.locked(queue_path()):
        q = load_queue()
        o = occupancy(q, lease)
        wanted = [r for r in waiting(q) if not same(r["holder"], lease.get("holder"))]
        if kind == "compacting" and not wanted:
            # A background build may be between two saves. The holder stays active, so a later waiter gets the lease
            # by the ordinary rule: saved, and no Premiere change for idle_release_s.
            return False, "nobody else waits for it" + ("" if safe else f" ({why})")
        if not safe:
            o["state"] = kind            # the reaper releases it once it becomes safe and someone waits
            S.save(queue_path(), q)
            return False, why
        ok = yield_lease(q, env, lease, kind)
        S.save(queue_path(), q)
    return ok, why


def cmd_precompact(a):
    """PreCompact hook entry. Never blocks compaction: always exits 0."""
    hook = {}
    if not sys.stdin.isatty():
        try:
            hook = json.loads(sys.stdin.read() or "{}")
        except ValueError:
            hook = {}
    try:
        env = S.environment(a.harness)
        if env.get("harness") == "codex" and not env.get("thread_id") and hook.get("session_id"):
            env = dict(env, thread_id=str(hook["session_id"]))     # the hook names the thread being compacted
        note = a.note or f"before context compaction ({hook.get('trigger', 'auto')})"
        ok, why = release_if_safe(env, "compacting", note, a.project)
        if ok is None:
            print(f"adobe_scheduler precompact: {why}")
        elif ok:
            print("adobe_scheduler precompact: checkpoint saved; Premiere released and re-queued (no exclusive lease "
                  "during compaction). After compaction: `adobe_scheduler.py wait`, then claim.")
        else:
            print(f"adobe_scheduler precompact: checkpoint saved; Premiere kept because {why}. It is released "
                  "automatically once safe if another production waits.")
    except (SystemExit, Exception) as e:          # a hook must never stop compaction
        print(f"adobe_scheduler precompact: {e}")
    return 0


def cmd_offline(a):
    env = S.environment(a.harness)
    ok, why = release_if_safe(env, "offline", a.note or "offline work", str(S.project_dir(a.project, strict=False)),
                              a.tokens)
    if ok is None:
        print(why)
        return 0
    if ok:
        print("Premiere released for offline work; re-queued. `wait` before the next Adobe step.")
        return YIELDED
    print(f"Premiere kept: {why}. Save first; it is released automatically once safe if anyone waits.")
    return UNSAFE


def cmd_priority(a):
    with S.locked(queue_path()):
        q = load_queue()
        if a.action == "set":
            if not a.production or not a.level:
                raise SystemExit("priority set needs --production and --level")
            q["priorities"][a.production] = level(a.level)
            for r in q["requests"]:
                if r["production"] == a.production and r["state"] in ("waiting", "granted"):
                    r["priority"] = min(r["priority"], level(a.level))
            log({"event": "priority", "production": a.production, "level": a.level, "by": a.by})
        tick(q)
        S.save(queue_path(), q)
    names = {v: k for k, v in PRIORITIES.items()}
    print(json.dumps({p: names[v] for p, v in q["priorities"].items()}, indent=2))
    return 0


def status_doc():
    with S.locked(queue_path()):
        q = load_queue()
        did = tick(q)
        S.save(queue_path(), q)
    lease = S.load(S.PREMIERE_LEASE, None)
    pol = policy()
    held = None
    if lease:
        o = q["occupancy"].get(str(lease.get("generation"))) or {}
        safe, why = releasable(lease)
        held = {"production": Path(lease.get("project") or "").name, "holder": S.describe(lease.get("holder")),
                "since": lease.get("claimed_at"), "minutes": round((age_s(lease.get("claimed_at")) or 0) / 60),
                "idle_minutes": round((idle_s() or 0) / 60), "state": o.get("state"), "preempt": o.get("preempt"),
                "budget": budget_view(o, pol, lease.get("holder")) if o else None,
                "tokens_total": codex_tokens(lease.get("holder")), "releasable": safe, "releasable_why": why}
    names = {v: k for k, v in PRIORITIES.items()}
    queue = [{"id": r["id"], "production": r["production"], "priority": names.get(r["priority"]), "state": r["state"],
              "waiting_min": round((age_s(r["requested_at"]) or 0) / 60), "holder": S.describe(r["holder"])}
             for r in waiting(q)]
    return {"premiere": held, "queue": queue, "did": did}


def cmd_status(a):
    doc = status_doc()
    if a.json:
        print(json.dumps(doc, indent=2))
        return 0
    h = doc["premiere"]
    if h:
        print(f"Premiere: {h['production']} · {h['holder']} · {h['minutes']} min held, idle {h['idle_minutes']} min"
              + (f" · tokens so far {h['tokens_total']:,}" if h["tokens_total"] is not None else ""))
        if h["budget"]:
            b = h["budget"]
            print(f"  phase {b['phase']}: {b['minutes']}/{b['minutes_budget']} min"
                  + (f" — OVER ({', '.join(b['over'])})" if b["over"] else ""))
        if h["preempt"]:
            print(f"  preempted {h['preempt']['at']}: {h['preempt']['reason']}"
                  + (" — OVERDUE" if h["preempt"].get("overdue") else ""))
        print(f"  safely releasable: {'yes' if h['releasable'] else 'no'} ({h['releasable_why']})")
    else:
        print("Premiere: free")
    for r in doc["queue"]:
        print(f"  queue: {r['production']} [{r['priority']}] {r['state']}, waiting {r['waiting_min']} min · {r['holder']}")
    for d in doc["did"]:
        print(f"  scheduler: {d}")
    return 0


def cmd_tick(a):
    for d in run_tick():
        print(d)
    return 0


PREMIERE_MCP = "mcp__premiere-connector__"


def cmd_pretool(a):
    """PreToolUse hook for the Premiere connector's MCP tools. Fail-open on any error; denies only on a decision."""
    try:
        hook = json.loads(sys.stdin.read() or "{}")
        tool = str(hook.get("tool_name") or "")
        if not tool.startswith(PREMIERE_MCP):
            return 0
        name = tool[len(PREMIERE_MCP):]
        if name.startswith(("get_", "find_", "list_")):
            return 0
        env = S.environment(a.harness)
        reason = write_gate(env, name, None, hook.get("transcript_path"))
        if reason:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                     "permissionDecisionReason": reason}}))
    except Exception:
        pass
    return 0


HOOK_SCRIPT = "~/.agents/skills/splice87/scripts/adobe_scheduler.py"


def hook_command(verb):
    """Through the stable skill link, so a runtime switch never breaks the hook; silent when the link is absent."""
    return (f'f={HOOK_SCRIPT}; p=$(command -v /opt/homebrew/bin/python3 || command -v python3); '
            f'[ -f "$f" ] && [ -n "$p" ] && "$p" "$f" {verb} || true')


def cmd_install_hook(a):
    """Add the PreCompact hook to a Claude Code settings file (idempotent)."""
    path = Path(a.settings).expanduser()
    doc = S.load(path, {}) or {}
    if path.exists():
        backup = path.with_name(path.name + ".bak-adobe-scheduler")
        if not backup.exists():
            backup.write_bytes(path.read_bytes())
    wanted = [("PreCompact", "", "precompact", 60)]
    if not a.codex:
        wanted.append(("PreToolUse", PREMIERE_MCP + ".*", "pretool", 15))
    added = []
    for event, matcher, verb, timeout in wanted:
        hooks = doc.setdefault("hooks", {}).setdefault(event, [])
        if any("adobe_scheduler.py" in str(c.get("command")) and f'" {verb}' in str(c.get("command"))
               for h in hooks for c in (h.get("hooks") or [])):
            continue
        entry = {"hooks": [{"type": "command", "command": hook_command(verb), "timeout": timeout}]}
        if matcher or not a.codex:
            entry = {"matcher": matcher, **entry}
        hooks.append(entry)
        added.append(event)
    if added:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(doc, indent=2) + "\n")
        os.replace(tmp, path)
    print(f"{path}: " + (f"installed {', '.join(added)}" if added else "already installed"))
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--harness", choices=["claude-code", "codex"])
    sub = p.add_subparsers(dest="cmd", required=True)

    def proj(sp, required=True):
        sp.add_argument("--project", required=required)

    r = sub.add_parser("request"); proj(r)
    r.add_argument("--apps", default="premiere"); r.add_argument("--priority", choices=list(PRIORITIES))
    r.add_argument("--note", default="")
    w = sub.add_parser("wait"); w.add_argument("--id", required=True); w.add_argument("--wait-max", type=float)
    c = sub.add_parser("cancel"); c.add_argument("--id", required=True)
    ph = sub.add_parser("phase"); proj(ph); ph.add_argument("--phase", required=True)
    ph.add_argument("--deliverable", default="main"); ph.add_argument("--tokens", type=int)
    cy = sub.add_parser("cycles"); proj(cy); cy.add_argument("action", choices=["show", "new-round"])
    cy.add_argument("--feedback")
    b = sub.add_parser("budget"); proj(b); b.add_argument("--tokens", type=int)
    ck = sub.add_parser("checkpoint"); proj(ck); ck.add_argument("--note", default="")
    ck.add_argument("--tokens", type=int); ck.add_argument("--release", action="store_true")
    pc = sub.add_parser("precompact"); proj(pc, False); pc.add_argument("--note")
    of = sub.add_parser("offline"); proj(of); of.add_argument("--note"); of.add_argument("--tokens", type=int)
    pr = sub.add_parser("priority"); pr.add_argument("action", choices=["show", "set"])
    pr.add_argument("--production"); pr.add_argument("--level", choices=list(PRIORITIES)); pr.add_argument("--by", default="director")
    st = sub.add_parser("status"); st.add_argument("--json", action="store_true")
    sub.add_parser("tick")
    ih = sub.add_parser("install-hook"); ih.add_argument("--settings", required=True)
    ih.add_argument("--codex", action="store_true", help="a Codex hooks.json: PreCompact only")
    sub.add_parser("pretool")
    a = p.parse_args(argv)
    return {"request": cmd_request, "wait": cmd_wait, "cancel": cmd_cancel, "phase": cmd_phase, "cycles": cmd_cycles,
            "budget": cmd_budget, "checkpoint": cmd_checkpoint, "precompact": cmd_precompact, "offline": cmd_offline,
            "priority": cmd_priority, "status": cmd_status, "tick": cmd_tick, "install-hook": cmd_install_hook,
            "pretool": cmd_pretool}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
