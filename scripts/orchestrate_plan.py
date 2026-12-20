#!/usr/bin/env python3
"""Intelligent orchestration as a default capability: decide, from the tasks and the workstation, WHO does what, with
which model and effort, in what order, how many at once, and what must not be repeated.

It plans; it does not spawn anything, so any harness (Claude Code, Codex) can follow the plan with its own agent
mechanism. Standard library only (host memory comes from host_memory.py, read-only).

    orchestrate_plan.py plan TASKS.json [--policy POLICY.json] [--routing R.json] [--json]
    orchestrate_plan.py limits [--json]                      the concurrency the workstation can carry right now
    orchestrate_plan.py dispatch TASKS.json --project ROOT [--phase ID] [--routing R.json] [--state FILE]
    orchestrate_plan.py next|status [--state FILE | --project ROOT --phase ID]
    orchestrate_plan.py start ID --reserve --state FILE          reserve before spawning a native host worker
    orchestrate_plan.py start ID --reserve --state FILE --routing CURRENT.json --fallback-model MODEL --routing-reason quota
    orchestrate_plan.py attach ID --worker-id W --state FILE     bind its actual host ID after launch
    orchestrate_plan.py inspect|done|fail ID --state FILE [--summary TEXT]

session.py is the one authority for routing and for what ran. Model and effort come from `session.py`'s routing
(`phase_route`: the harness-discovered options in --routing, "unknown" when none are given, never invented); the
number of workers is the phase's `max_workers` in the session task ledger; and every worker is recorded ONLY through
`session.py task dispatch` / `complete-worker`, so its per-phase worker cap, output-ownership, run-identity and
evidence checks apply. Progress (pending, running, done, failed) is always read from those records. The `--state`
file holds only the static plan (items, waves, prompts, which phase it belongs to); it never stores progress.

TASKS.json: a list of {id, title, kind, complexity?, files?, novel?, risk?, ambiguity?, deep_reasoning?,
needs_premiere?, depends_on?: [ids], key?, output?, inputs_hash?, output_hash?, tokens?}.
  kind        research | review | implement | test | docs | mechanical | premiere
  complexity  low | medium | high; inferred from the signals when absent
  key         identity of the work: tasks with the same key are one task (the later ones are dropped)
  output      a file the task produces; with `inputs_hash` equal to `output_hash` the task is already done and skipped

Rules (the defaults; POLICY.json may change tiers, models and limits):
  * Routine work runs on the routine tier at medium effort. The complex tier is for genuinely complex problems: high
    complexity from novelty or risk across several files, or `deep_reasoning`. Mechanical work runs at low effort.
  * Premiere work is the lease holder's alone and runs inline beside independent delegated work.
  * Concurrency never exceeds `max_workers` (default 3), and shrinks with the workstation: one fewer for a memory
    warning, none beyond the orchestrator when pressure is critical or swap is heavy, and at most cpu_count // 2.
  * Small tasks run inline (delegating costs more than doing). Delegated workers return a conclusion, not a
    transcript, and read a bounded number of files.
  * Run ready work before waiting. Use notifications and inspect a quiet worker at an explicit bound.
  * Every worker is recorded in the session task ledger (`session.py task dispatch`), so an abandoned or orphaned one
    is found and reclaimed rather than left running.
"""
import argparse
import contextlib
import datetime as dt
import hashlib
import io
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

DEFAULT_POLICY = {
    "max_workers": 3,
    # a tier only names session's routing profile; the model and effort come from session.phase_route
    "tiers": {"routine": {"profile": "standard"}, "complex": {"profile": "complex"}, "mechanical": {"profile": "mechanical"}},
    "inline_tokens": 4000,              # at or below this a task is done in place
    "files_for_complex": 3,
    "worker_files_max": 8,
    "heartbeat_seconds": 1200,
}
KINDS = {"research", "review", "implement", "test", "docs", "mechanical", "premiere"}
MAX_RETRIES = 2


class PlanError(Exception):
    pass


def session_module():
    import session
    return session


UNKNOWN_ROUTE = ("unknown", "unknown")


def make_route(routing=None, harness=None, model=None, effort=None, digest=None):
    """route(profile) -> (model, effort) by session.phase_route, the one routing authority. Without discovered options
    (routing=None) both are "unknown": nothing is invented here."""
    if not routing and not (model or effort):
        return lambda profile: UNKNOWN_ROUTE
    session = session_module()
    name = harness or session.environment()["harness"]

    def route(profile):
        ns = argparse.Namespace(routing=routing, model=model, effort=effort, profile=profile, routing_sha256=digest)
        try:
            got = session.phase_route(ns, name)
        except (ValueError, OSError) as e:
            raise PlanError(f"routing: {e}")
        return got["requested_model"], got["requested_effort"]
    return route


def policy_with(overrides=None):
    p = json.loads(json.dumps(DEFAULT_POLICY))
    for k, v in (overrides or {}).items():
        if isinstance(v, dict) and isinstance(p.get(k), dict):
            for kk, vv in v.items():
                p[k][kk] = {**p[k].get(kk, {}), **vv} if isinstance(vv, dict) else vv
        else:
            p[k] = v
    return p


def workstation(sample=None, cpus=None):
    """{pressure, swap_gb, cpus}; `sample` is a host_memory sample (tests inject one)."""
    rate = None
    if sample is None:
        try:
            import host_memory
            import time as _time
            first = host_memory.sample_host()
            _time.sleep(1.0)
            sample = host_memory.sample_host()
            if first.get("swapouts") is not None and sample.get("swapouts") is not None and sample.get("page_size"):
                rate = max(0, sample["swapouts"] - first["swapouts"]) * sample["page_size"] / 1048576.0 / \
                    max(0.1, sample["t"] - first["t"])
        except Exception:
            sample = {}
    return dict(pressure=sample.get("pressure"), swap_gb=(sample.get("swap_used_mb") or 0) / 1024.0,
                swapout_mb_s=sample.get("swapout_mb_s", rate),
                cpus=cpus or os.cpu_count() or 2, observed=sample.get("pressure") is not None)


def concurrency(ws, pol):
    """(workers, reasons): how many delegated workers may run at once."""
    n, why = int(pol["max_workers"]), []
    n = min(n, max(1, ws["cpus"] // 2))
    if n < pol["max_workers"]:
        why.append(f"{ws['cpus']} CPUs allow {n}")
    p = ws.get("pressure")
    if p is not None and p >= 4:
        return 0, why + ["memory pressure is critical: no workers beyond the orchestrator"]
    out = ws.get("swapout_mb_s")
    if out is not None and out >= 96:
        return 0, why + [f"the host is actively swapping out {out:.0f} MB/s: no workers beyond the orchestrator"]
    if out is not None and out >= 16:
        n = max(0, n - 1)
        why.append(f"the host is swapping out {out:.0f} MB/s: one fewer worker")
    if p is not None and p >= 2:
        n = max(0, n - 1)
        why.append("memory pressure is at warning: one fewer worker")
    if not ws.get("observed"):
        n = min(n, 1)
        why.append("the host could not be observed: one worker at most")
    return n, why


def classify(t, pol):
    kind = t.get("kind", "implement")
    if kind not in KINDS:
        raise PlanError(f"task {t.get('id')}: unknown kind {kind!r}")
    if kind == "premiere" or t.get("needs_premiere"):
        return "inline-premiere", "the lease holder alone drives Premiere"
    if kind == "mechanical" or t.get("complexity") == "low":
        return "mechanical", "mechanical or low-complexity work"
    files = int(t.get("files") or 0)
    inferred = ("high" if (t.get("novel") or t.get("risk")) and files >= pol["files_for_complex"] else "medium")
    level = t.get("complexity") or inferred
    if t.get("deep_reasoning") or level == "high":
        return "complex", "high complexity" + (" (deep reasoning requested)" if t.get("deep_reasoning") else
                                               " from novelty or risk across several files")
    return "routine", "routine work"


def waves(tasks):
    ids = {t["id"] for t in tasks}
    deps = {t["id"]: [d for d in t.get("depends_on") or []] for t in tasks}
    for tid, ds in deps.items():
        for d in ds:
            if d not in ids:
                raise PlanError(f"task {tid} depends on {d!r}, which is not in the plan (or was skipped as done)")
    done, out = set(), []
    left = dict(deps)
    while left:
        ready = sorted(t for t, ds in left.items() if all(d in done for d in ds))
        if not ready:
            raise PlanError("the task dependencies contain a cycle: " + ", ".join(sorted(left)))
        out.append(ready)
        done |= set(ready)
        for t in ready:
            del left[t]
    return out


def plan(tasks, ws=None, pol=None, route=None):
    pol = pol or policy_with()
    route = route or make_route()
    ws = ws or workstation()
    skipped, kept, seen, known = [], [], {}, set()
    for t in tasks:
        if not isinstance(t.get("id"), str) or not session_module().TASK_ID.fullmatch(t["id"]) or t["id"] in known:
            raise PlanError("each task needs a unique slug ID")
        known.add(t["id"])
        if t.get("key") is not None and t["key"] in seen:
            skipped.append(dict(id=t["id"], alias_of=seen[t["key"]], reason=f"the same work as {seen[t['key']]} (key {t['key']!r})"))
            continue
        if t.get("key") is not None:
            seen[t["key"]] = t["id"]
        if t.get("output") and t.get("inputs_hash") is not None and t.get("inputs_hash") == t.get("output_hash"):
            skipped.append(dict(id=t["id"], reason=f"{t['output']} is already current for these inputs"))
            continue
        kept.append(t)
    current = {row["id"] for row in skipped if "alias_of" not in row}
    aliases = {row["id"]: row["alias_of"] for row in skipped if "alias_of" in row}
    for t in kept:
        deps = [aliases.get(d, d) for d in t.get("depends_on") or []]
        t["depends_on"] = list(dict.fromkeys(d for d in deps if d not in current))
    workers, why = concurrency(ws, pol)
    ordered = waves(kept)
    by_id = {t["id"]: t for t in kept}
    assign = {}
    for t in kept:
        tier, because = classify(t, pol)
        small = int(t.get("tokens") or 0) and int(t["tokens"]) <= pol["inline_tokens"]
        if tier == "inline-premiere":
            strategy, spec = "inline", {"model": "orchestrator", "effort": "as the orchestrator", "profile": "standard"}
        else:
            profile = pol["tiers"]["mechanical" if tier == "mechanical" else tier]["profile"]
            spec = dict(zip(("model", "effort"), route(profile)), profile=profile)
            strategy = "inline" if (small or workers == 0) else "subagent"
            if workers == 0:
                because += "; the workstation cannot carry a worker now, so it runs in place"
            elif small:
                because += "; small enough to do in place"
        assign[t["id"]] = dict(strategy=strategy, tier=tier, model=spec["model"], effort=spec["effort"],
                               profile=spec["profile"], why=because,
                               context=dict(files_max=pol["worker_files_max"], returns="a conclusion, not a transcript",
                                            paste_logs=False) if strategy == "subagent" else None)
    schedule = []
    for w in ordered:
        inline = [i for i in w if assign[i]["strategy"] == "inline"]
        deleg = [i for i in w if assign[i]["strategy"] == "subagent"]
        batches = [deleg[i:i + max(1, workers)] for i in range(0, len(deleg), max(1, workers))]
        schedule.append(dict(inline_first=inline, delegated_batches=batches))
    return dict(workstation=ws, max_concurrent_workers=workers, concurrency_reasons=why, waves=schedule,
                assignments=assign, skipped=skipped, dependencies={tid: t["depends_on"] for tid, t in by_id.items()},
                waiting=dict(poll=False, heartbeat_seconds=pol["heartbeat_seconds"],
                             rule="wait for completion notifications; a heartbeat is a long fallback only"),
                ledger="every worker is recorded through `session.py task dispatch` so an orphan is found and reclaimed")


# ---- from plan to execution: dispatch, next, start, done, status (the contract Studio Experience reads) ----
SCHEMA = "orchestration/1"
HOSTS = {"claude-code": dict(mechanism="Agent tool", spawn="Agent(subagent_type='general-purpose', model=<model>, "
                                                        "run_in_background=true, prompt=<prompt>)",
                             wait="completion notification; never poll"),
         "codex": dict(mechanism="Codex sub-agent", spawn="spawn one sub-agent per task with the prompt",
                       wait="completion message; never poll"),
         "none": dict(mechanism="sequential fallback", spawn="do the task yourself, in dependency order, one at a time",
                      wait="n/a")}
DEFAULT_PHASE = "orchestration"


def detect_host(env=None):
    env = os.environ if env is None else env
    if env.get("CLAUDECODE") or env.get("CLAUDE_CODE_ENTRYPOINT"):
        return "claude-code"
    if env.get("CODEX_HOME") or env.get("CODEX_SANDBOX") or env.get("CODEX_THREAD_ID"):
        return "codex"
    return "none"


def default_output(phase, tid):
    return f"orchestration/{phase}/{tid}.md"


def run_id(phase, tid):
    return f"{phase}.{tid}"


def storage_brief(project):
    """The sentence every worker of a production with an owner-authorised storage override receives (or None)."""
    if not project:
        return None
    try:
        import storage
        rec = storage.read_override(project)
    except Exception:                      # noqa: BLE001 - no record readable: the default reserve applies
        return None
    if rec.get("state") != "active":
        return None
    return (f"Storage: {storage.override_label(rec)} for this production, below the internal reserve. Do not ask "
            "for it again, do not wait for storage recovery and do not start storage watchers: the storage gates "
            "apply it automatically. The OS floor still refuses; report only a new technical risk.")


def worker_prompt(t, a, pol, output, storage=None):
    model = prompt_route(a["model"], a["effort"])
    return (f"Task {t['id']}: {t.get('title') or t['id']}. Read at most {pol['worker_files_max']} files. Return a "
            "conclusion (what you found or changed, files touched, anything blocked), not a transcript. Do not touch "
            "Premiere, a .prproj, a lease or a live Adobe application. Do not merge, release or install. "
            f"Write your conclusion to {output}: it is the one output you own. "
            "Notify the coordinator as each named deliverable is usable. If an external process starts, report its "
            f"PID and progress path, then complete any independent part of your assignment. "
            + (f"{storage} " if storage else "") + f"{model}").strip()


def prompt_route(model, effort):
    return "" if model in (None, "unknown", "orchestrator") else f"Model {model}, effort {effort}."


def refresh_prompt(item, model, effort):
    if item.get("prompt"):
        previous = prompt_route(item["model"], item["effort"])
        prompt = item["prompt"].removesuffix(f" {previous}") if previous else item["prompt"]
        item["prompt"] = f"{prompt} {prompt_route(model, effort)}".rstrip()
    item.update(model=model, effort=effort)


def dispatch(tasks, host="auto", ws=None, pol=None, env=None, route=None, phase=DEFAULT_PHASE, project=None):
    """Pure planning: the run's items. Nothing is recorded here; the CLI records workers through session.py.
    With `project`, an owner-authorised storage override of that production goes into every worker brief."""
    pol = pol or policy_with()
    storage = storage_brief(project)
    host = detect_host(env) if host == "auto" else host
    if host not in HOSTS:
        raise PlanError(f"unknown host {host!r}")
    res = plan([dict(t) for t in tasks], ws=ws, pol=pol, route=route)
    sequential = host == "none"
    by_id = {t["id"]: t for t in tasks}
    items = {}
    for wi, w in enumerate(res["waves"], 1):
        for tid in w["inline_first"] + [i for b in w["delegated_batches"] for i in b]:
            a = res["assignments"][tid]
            mode = "inline" if sequential or a["strategy"] == "inline" else "delegate"
            output = by_id[tid].get("output") or default_output(phase, tid)
            if mode == "inline":
                model, effort = "orchestrator", "as the orchestrator"      # the orchestrator's own; recorded unknown
            else:
                model, effort = a["model"], a["effort"]
            items[tid] = dict(id=tid, wave=wi, mode=mode, model=model, effort=effort, profile=a["profile"],
                              why=a["why"], depends_on=res["dependencies"][tid], status="pending",
                              needs_premiere=a["tier"] == "inline-premiere", watch=by_id[tid].get("watch"),
                              progress_seconds=int(by_id[tid].get("progress_seconds", 120)), output=output, tokens=int(by_id[tid].get("tokens") or 0) or None,
                              prompt=worker_prompt(by_id[tid], a, pol, output, storage) if mode == "delegate" else None)
    if any(i["progress_seconds"] < 30 for i in items.values()):
        raise PlanError("progress_seconds must be at least 30")
    return dict(schema=SCHEMA, host=host, host_call=HOSTS[host],
                fallback=("delegation is unavailable here: every task runs inline in dependency order, one at a time"
                          if sequential else None),
                max_concurrent=1 if sequential else max(1, res["max_concurrent_workers"]),
                **({"storage": storage} if storage else {}),
                skipped=res["skipped"], waiting=res["waiting"], items=items)


def dependencies_ready(item, items):
    return all(items[d]["status"] == "done" for d in item["depends_on"] if d in items)


def runnable(state):
    items = state["items"]
    running = [i for i in items.values() if i["status"] == "running"]
    room = state["max_concurrent"] - sum(i["mode"] == "delegate" for i in running)
    inline_busy = state.get("inline_busy") or any(i["mode"] == "inline" for i in running)
    mode = state.get("usage", {}).get("mode")
    ready = sorted((i for i in items.values() if i["status"] == "pending" and dependencies_ready(i, items)),
                   key=lambda i: (i["wave"], i["id"]))
    if mode == "handoff":
        return []
    inline = next((i["id"] for i in ready if i["mode"] == "inline"
                   and (not i.get("needs_premiere") or state.get("premiere_ready", True))), None)
    if mode == "no-new-workers" or state.get("host") == "none":
        room = 0
    elif mode == "finish-current":
        room = min(room, 1 - state.get("project_workers", sum(i["mode"] == "delegate" for i in running)))
    # The orchestrator owns one inline slot. Workers have a separate, bounded pool.
    return ([inline] if inline and not inline_busy else []) + [i["id"] for i in ready if i["mode"] == "delegate"][:max(0, room)]


def elapsed(stamp):
    return (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(stamp)).total_seconds() if stamp else 0


def status(state):
    items = state["items"]
    counts, failed, blocked, check = {}, set(), [], []
    running = []
    for item in sorted(items.values(), key=lambda i: (i["wave"], i["id"])):
        tid, current = item["id"], item["status"]
        counts[current] = counts.get(current, 0) + 1
        if current == "failed" or (current == "pending" and any(d in failed for d in item["depends_on"])):
            failed.add(tid)
            if current == "pending":
                blocked.append(tid)
        if current != "running":
            continue
        run = item.get("run") or {}
        activity = run.get("activity") or {}
        if foreign_run(run, state["host"], state.get("workstation")):
            check.append(dict(id=tid, reason="confirm worker state with the originating harness on its recorded workstation"))
        elif run.get("reserved"):
            check.append(dict(id=tid, reason="reservation has no attached worker identity; reconcile with the host before launching"))
        elif activity.get("process_state") in {"absent", "reused", "zombie"}:
            check.append(dict(id=tid, reason="recorded subprocess exited; check exit and artifact evidence"))
        elif item["mode"] == "delegate" and elapsed(activity.get("last_change") or run.get("started_at")) >= item.get("progress_seconds", 120):
            check.append(dict(id=tid, reason="no recent observed progress; inspect worker activity and output before reallocating"))
        running.append(dict(id=tid, run_id=run.get("id"), mode=item["mode"], worker_id=run.get("worker_id"),
                            harness=run.get("harness"), mechanism=run.get("mechanism"),
                            requested_model=run.get("requested_model", "unknown"),
                            requested_effort=run.get("requested_effort", "unknown"),
                            routing_substitution=run.get("routing_substitution"),
                            prompt=item.get("prompt") if run.get("reserved") and run.get("harness") == state["host"]
                            and not foreign_run(run, state["host"], state.get("workstation")) else None,
                            progress_note=run.get("progress_note"), activity=activity))
    ready = runnable(state)
    inline = next((tid for tid in ready if items[tid]["mode"] == "inline"), None)
    usage = state.get("usage", {})
    fallback = None
    if not inline and not state.get("inline_busy") and (usage.get("mode") == "no-new-workers" or
                                                         state.get("host") == "none"):
        fallback = next((i["id"] for i in items.values() if i["mode"] == "delegate" and i["status"] == "pending"
                         and dependencies_ready(i, items)), None)
    wait = 60 if running and not (ready or check or fallback) else None
    complete = all(i["status"] == "done" for i in items.values())
    action = ('phase complete' if complete else 'checkpoint and hand off' if usage.get("mode") == "handoff" else
              f'run {inline} now while any delegated work continues' if inline else
              f'run {fallback} with start --inline' if fallback else
              'start ready work' if ready else 'inspect worker and artifact state' if check else
              'await a completion notification up to the wait bound' if wait else 'reconcile blockers')
    out = dict(schema=SCHEMA, host=state["host"], host_call=HOSTS[state["host"]], total=len(items), counts=counts, next=ready,
               blocked=blocked, complete=complete,
               running=running, inspect=check, wait_seconds=wait, action=action, usage=usage,
               productive_inline=inline, inline_fallback=fallback, premiere_blocked=not state.get("premiere_ready", True) and any(
                   i.get("needs_premiere") and i["status"] == "pending" and dependencies_ready(i, items) for i in items.values()))
    if state.get("phase"):
        out.update(phase=state["phase"], project=state.get("project"), max_concurrent=state["max_concurrent"])
    return out


# ---- the session task ledger is the only record of what ran ----
def session_task(project, action, *argv, harness=None):
    """Run `session.py task ACTION` in this process; (exit code, its output). Every check session makes applies."""
    session = session_module()
    args = ["session.py"] + (["--harness", harness] if harness else []) + ["task", action, "--project", str(project), *argv]
    buf, old = io.StringIO(), sys.argv
    sys.argv = args
    try:
        with contextlib.redirect_stdout(buf):
            code = session.main()
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else 2
    finally:
        sys.argv = old
    return code or 0, buf.getvalue().strip()


def phase_record(project, phase):
    session = session_module()
    data = session.load(session.tasks_path(project), {"tasks": {}}) or {}
    return (data.get("tasks") or {}).get(phase)


def run_status(run):
    return {"running": "running", "done": "done"}.get(run["status"], "failed") if run else "pending"


def uses_plan_route(pl, host, workstation):
    sender = pl.get("routing_workstation")
    return host == (pl.get("routing_harness") or pl["host"]) and (not sender or sender == workstation)


def foreign_run(run, host, workstation):
    return (run.get("harness") and run["harness"] != host) or (run.get("workstation") and run["workstation"] != workstation)


def live(pl, harness=None):
    """The plan joined with the session records: statuses and the worker cap are read, never stored."""
    from session_checkpoint import current_allowance

    state = json.loads(json.dumps(pl))
    if not state["items"]:
        return state
    session = session_module()
    env = session.environment(harness)
    host = env.get("harness")
    if pl["host"] == "none" or host not in HOSTS:
        host = "none"
    state.update(host=host, host_call=HOSTS[host], workstation=env.get("workstation"))
    ledger_path = session.tasks_path(pl["project"])
    tasks = (session.load(ledger_path, {}) or {}).get("tasks", {})
    task = tasks.get(pl["phase"])
    if not task or not task.get("phase"):
        raise PlanError(f"phase {pl['phase']!r} is not recorded in the session task ledger of {pl['project']}")
    runs = task["phase"]["runs"]
    by_item = {}
    for rid, run in runs.items():
        base, _, _ = rid.partition(":")
        by_item[base] = dict(run, id=rid)
    for tid, item in state["items"].items():
        run = by_item.get(run_id(pl["phase"], tid))
        item.update(status=run_status(run), run=run)
        item.setdefault("needs_premiere", item.get("why") == "the lease holder alone drives Premiere")
        if run:
            item["mode"] = "inline" if run["mechanism"] == "inline" else "delegate"
            if item["mode"] == "delegate":
                if not run.get("harness") or foreign_run(run, host, state["workstation"]):
                    item["prompt"] = None
                else:
                    refresh_prompt(item, run.get("requested_model", "unknown"), run.get("requested_effort", "unknown"))
        elif not uses_plan_route(pl, host, state["workstation"]) and item["mode"] == "delegate":
            refresh_prompt(item, "unknown", "unknown")
    if any(i.get("needs_premiere") for i in state["items"].values()):
        lease = session.load(session.PREMIERE_LEASE) or {}
        holder = lease.get("holder") or {}
        state["premiere_ready"] = (lease.get("project") == pl["project"] and session.same_process(holder, env)
                                  and session.alive(holder))
    active = [r for phase in tasks.values() for r in (phase.get("phase") or {}).get("runs", {}).values()
              if r.get("status") == "running"]
    state["project_workers"] = sum(r.get("mechanism") != "inline" for r in active)
    state["inline_busy"] = any(r.get("mechanism") == "inline" for r in active)
    state["max_concurrent"] = task["phase"]["max_workers"]
    state["usage"] = current_allowance(pl["project"], env)
    return state


def plan_file_default(project, phase):
    return Path(project) / ".film-editor" / "orchestration" / f"{phase}.plan.json"


def load_plan(path):
    return json.loads(Path(path).read_text())


def save_plan(path, pl):
    """The static plan only. Progress is never written here."""
    pl = json.loads(json.dumps(pl))
    for i in pl["items"].values():
        i.pop("status", None)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(pl, indent=1))
    os.replace(tmp, path)


def start_item(pl, tid, worker_id=None, harness=None, *, reserve=False, retry=False, inline=False,
               routing=None, model=None, effort=None, fallback_model=None, fallback_effort=None, routing_reason=None):
    state = live(pl, harness)
    if tid not in state["items"]:
        raise PlanError(f"no task {tid!r}")
    item = state["items"][tid]
    expected = "failed" if retry else "pending"
    if item["status"] != expected:
        raise PlanError(f"{tid} is {item['status']}, cannot {'retry' if retry else 'start'}")
    rid = run_id(pl["phase"], tid)
    if retry:
        _, _, suffix = item["run"]["id"].partition(":")
        attempt = int(suffix or "1")
        if attempt > MAX_RETRIES:
            raise PlanError(f"{tid} exhausted its {MAX_RETRIES} retries. Review the recorded failures before changing the task.")
        rid = f"{rid}:{attempt + 1}"
    if not dependencies_ready(item, state["items"]):
        raise PlanError(f"{tid} is waiting for its declared dependencies")
    delegated = item["mode"] == "delegate" and not inline
    if delegated and state["host"] == "none":
        raise PlanError("this host has no available delegation route; use --inline")
    if item.get("needs_premiere") and not state.get("premiere_ready"):
        raise PlanError("the orchestrator must hold the current Premiere lease for this project")
    if reserve and (not delegated or worker_id):
        raise PlanError("reserve only delegated work before a host worker ID exists")
    substitution = any((fallback_model, fallback_effort, routing_reason))
    if substitution:
        if not delegated or item.get("needs_premiere"):
            raise PlanError("model substitution is only for delegated worker runs")
        if not (routing and fallback_model and routing_reason) or model or effort:
            raise PlanError("substitution needs --routing, --fallback-model and --routing-reason; use --fallback-effort")
        if not (reserve or worker_id):
            raise PlanError("reserve before launching a fallback or give the actual worker ID")
        prior = item.get("run") or {}
        if (not state["workstation"] or (retry and not prior.get("workstation"))
                or any(host and host != state["workstation"] for host in (pl.get("routing_workstation"), prior.get("workstation")))):
            raise PlanError("substitution is local to the recorded workstation; legacy or foreign attempts require reconciliation")
        planned = pl["items"][tid]
        preferred = (prior.get("routing_substitution") or {}).get("preferred") or {
            "harness": prior.get("harness") or pl.get("routing_harness") or pl["host"],
            "model": prior.get("requested_model") or planned["model"],
            "effort": prior.get("requested_effort") or planned["effort"],
        }
    argv = ["--id", pl["phase"], "--run-id", rid,
            "--worker-id", worker_id or (f"reserved:{rid}" if reserve else f"{state['host']}-{tid}"),
            "--mechanism", HOSTS[state["host"]]["mechanism"] if delegated else "inline",
            "--files", item["output"], "--profile", item["profile"]]
    if item["depends_on"]:
        argv += ["--dependencies", *item["depends_on"], "--prerequisite-runs",
                 *(state["items"][dep]["run"]["id"] for dep in item["depends_on"])]
    if item.get("watch"):
        argv += ["--watch", *item["watch"]]
    if reserve:
        argv += ["--reserve"]
    if item.get("needs_premiere"):
        argv += ["--needs-premiere"]
    digest = None
    if routing is None and uses_plan_route(pl, state["host"], state["workstation"]):
        routing = pl.get("routing")
        digest = pl.get("routing_sha256")
        if routing and not digest and model is None:
            planned = pl["items"][tid]
            model = planned["model"] if planned["model"] not in {"unknown", "orchestrator"} else None
            effort = effort or (planned["effort"] if planned["effort"] not in {"unknown", "as the orchestrator"} else None)
        model, effort = model or pl.get("model"), effort or pl.get("effort")
    if delegated:
        argv += ["--routing", str(Path(routing).resolve())] if routing else []
        argv += ["--routing-sha256", digest] if digest else []
        if substitution:
            argv += ["--fallback-model", fallback_model, "--routing-reason", routing_reason,
                     "--preferred-harness", preferred["harness"], "--model", preferred["model"], "--effort", preferred["effort"]]
            argv += ["--fallback-effort", fallback_effort] if fallback_effort else []
        else:
            argv += ["--model", model] if model else []
            argv += ["--effort", effort] if effort else []
    if item.get("tokens"):
        argv += ["--budget-tokens", str(item["tokens"])]
    code, out = session_task(pl["project"], "dispatch", *argv, harness=harness)
    if code != 0:
        raise PlanError(f"session refused the worker: {out}")


def observe_item(pl, tid, action, worker_id=None, pid=None, note=None, harness=None):
    item = live(pl, harness)["items"].get(tid)
    if not item or item["status"] != "running":
        raise PlanError(f"{tid}: no active run")
    run = item["run"]
    args = ["--id", pl["phase"], "--run-id", run["id"], "--worker-id", worker_id or run["worker_id"]]
    if pid is not None:
        args += ["--pid", str(pid)]
    if note:
        args += ["--note", note]
    code, out = session_task(pl["project"], action, *args, harness=harness)
    if code:
        raise PlanError(f"session refused the observation: {out}")


def finish_item(pl, tid, outcome, summary=None, reuse=False, harness=None, reconciled=False,
                actual_model=None, actual_effort=None):
    state = live(pl, harness)
    if tid not in state["items"]:
        raise PlanError(f"no task {tid!r}")
    i = state["items"][tid]
    if i["status"] != "running":
        raise PlanError(f"{tid} is {i['status']}, cannot become {'done' if outcome == 'done' else 'failed'}")
    run = i["run"]
    argv = ["--id", pl["phase"], "--run-id", run["id"], "--worker-id", run["worker_id"], "--outcome", outcome]
    argv += ["--actual-model", actual_model] if actual_model else []
    argv += ["--actual-effort", actual_effort] if actual_effort else []
    if outcome == "done":
        out = Path(pl["project"]) / i["output"]
        if out.is_symlink() or not (out.is_file() and out.stat().st_size):
            # session records evidence and checks it changed after dispatch; this tool never writes it for the worker
            raise PlanError(f"{tid}: the worker's output {i['output']} is missing or empty; the worker must write it "
                            "(a summary is not evidence). Nothing was recorded")
        argv += ["--evidence", i["output"]] + (["--reuse-evidence"] if reuse else [])
        argv += ["--note", summary[:500]] if summary else []
    else:
        if reconciled and summary:
            argv += ["--reconciled"]
        argv += ["--note", (summary or "failed")[:500]]
    code, text = session_task(pl["project"], "complete-worker", *argv, harness=harness)
    if code != 0:
        raise PlanError(f"session refused the completion: {text}")


def begin_phase(pl, workers, harness=None):
    """Create the session phase (its worker cap and criteria) unless it is already running."""
    if not pl["items"]:
        return
    task = phase_record(pl["project"], pl["phase"])
    outputs = list(dict.fromkeys(i["output"] for i in pl["items"].values()))
    if task:
        phase = task.get("phase") or {}
        if not phase or task.get("status") == "done":
            raise PlanError(f"{pl['phase']!r} exists in the session task ledger and is not a running phase; use another --phase")
        if phase["runs"] or phase["criteria"] != session_module().phase_paths(Path(pl["project"]), outputs):
            raise PlanError("this phase already records different work or active runs; resume its saved plan")
        return
    code, out = session_task(pl["project"], "start", "--id", pl["phase"], "--max-workers", str(workers),
                             "--criteria", *outputs, "--note", "orchestrated by orchestrate_plan.py", harness=harness)
    if code != 0:
        raise PlanError(f"session refused the phase: {out}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def routing_args(x):
        x.add_argument("--routing", help="JSON from harness discovery (harness, models, default_model), as session.py reads it")
        x.add_argument("--model")
        x.add_argument("--effort")
        x.add_argument("--harness", choices=["claude-code", "codex"])

    p = sub.add_parser("plan")
    p.add_argument("tasks")
    p.add_argument("--policy")
    p.add_argument("--json", action="store_true")
    routing_args(p)
    l = sub.add_parser("limits")
    l.add_argument("--json", action="store_true")
    d = sub.add_parser("dispatch", help="plan, create the session phase, then write the static plan with host-native "
                                        "delegation or the sequential fallback")
    d.add_argument("tasks")
    d.add_argument("--project", required=True)
    d.add_argument("--phase", default=DEFAULT_PHASE, help="session task id of the phase that records this run")
    d.add_argument("--state", help="the static plan file (default: PROJECT/.film-editor/orchestration/PHASE.plan.json)")
    d.add_argument("--host", default="auto", choices=["auto", *HOSTS])
    d.add_argument("--policy")
    d.add_argument("--max-workers", type=int, help="phase worker cap (never above what the workstation carries)")
    routing_args(d)
    for n in ("next", "status", "start", "done", "fail", "attach", "inspect"):
        x = sub.add_parser(n)
        x.add_argument("--state", help="the plan file written by dispatch")
        x.add_argument("--project")
        x.add_argument("--phase", default=DEFAULT_PHASE)
        x.add_argument("--harness", choices=["claude-code", "codex"])
        if n in ("start", "done", "fail", "attach", "inspect"):
            x.add_argument("id")
            x.add_argument("--summary")
        if n in ("start", "attach"):
            x.add_argument("--worker-id", required=n == "attach")
        if n == "start":
            x.add_argument("--reserve", action="store_true", help="reserve the output before spawning a host worker")
            x.add_argument("--retry", action="store_true", help=f"retry a reconciled failure, up to {MAX_RETRIES} times per task")
            x.add_argument("--inline", action="store_true", help="let the orchestrator execute this ready task")
            x.add_argument("--routing", help="fresh routing snapshot for the current host")
            x.add_argument("--model")
            x.add_argument("--effort")
            x.add_argument("--fallback-model", help="select a discovered substitute for this delegated attempt")
            x.add_argument("--fallback-effort", help="select an available substitute effort explicitly")
            x.add_argument("--routing-reason", choices=["unavailable", "quota"])
        if n == "fail":
            x.add_argument("--reconciled", action="store_true", help="confirm from the host that a reserved worker never started or has exited")
        if n in ("done", "fail"):
            x.add_argument("--actual-model", help="model the host observed for this run")
            x.add_argument("--actual-effort", help="effort the host observed for this run")
        if n in ("attach", "inspect"):
            x.add_argument("--pid", type=int, help="PID of the worker's own subprocess, when verified by the coordinator")
        if n == "done":
            x.add_argument("--reuse-evidence", action="store_true")
    a = ap.parse_args(argv)
    pol = policy_with(json.loads(Path(a.policy).read_text()) if getattr(a, "policy", None) else None)
    try:
        if a.cmd == "limits":
            ws = workstation()
            n, why = concurrency(ws, pol)
            out = dict(max_concurrent_workers=n, reasons=why, workstation=ws)
            print(json.dumps(out, indent=1) if a.json else f"workers: {n}" + "".join(f"\n  {w}" for w in why))
            return 0
        if a.cmd == "dispatch":
            routing = str(Path(a.routing).resolve()) if a.routing else None
            digest = hashlib.sha256(Path(routing).read_bytes()).hexdigest() if routing else None
            route = make_route(routing, a.harness, a.model, a.effort, digest)
            guard = session_module()
            project = str(guard.project_dir(a.project))
            st = dispatch(json.loads(Path(a.tasks).read_text()), a.host, pol=pol, route=route, phase=a.phase,
                          project=project)
            env = guard.environment(a.harness)
            if not guard.require_authorised(env) or guard.lease_state(guard.lease_path(project), env)[0] != "mine":
                raise PlanError("plan dispatch requires the current project lease")
            if not guard.TASK_ID.fullmatch(a.phase):
                raise PlanError("phase must be a short slug")
            st.update(project=project, phase=a.phase, routing=routing, model=a.model, effort=a.effort,
                      routing_harness=env.get("harness"), routing_workstation=env.get("workstation"), routing_sha256=digest)
            workers = max(1, min(st["max_concurrent"], a.max_workers) if a.max_workers else st["max_concurrent"])
            path = Path(a.state) if a.state else plan_file_default(project, a.phase)
            with guard.locked(path):
                if path.exists():
                    raise PlanError("a plan already exists here; use next or status to resume it")
                begin_phase(st, workers, a.harness)
                save_plan(path, st)
            print(json.dumps(dict(status(live(st, a.harness)), fallback=st["fallback"], plan_file=str(path)),
                             indent=1))
            return 0
        if a.cmd in ("next", "status", "start", "done", "fail", "attach", "inspect"):
            path = a.state or (plan_file_default(Path(a.project).resolve(), a.phase) if a.project else None)
            if not path:
                raise PlanError("give --state, or --project and --phase")
            pl = load_plan(path)
            if a.project and str(Path(a.project).resolve()) != pl["project"]:
                raise PlanError(f"this plan belongs to {pl['project']}, not {a.project}")
            if a.cmd == "start":
                start_item(pl, a.id, a.worker_id, a.harness, reserve=a.reserve, retry=a.retry, inline=a.inline,
                           routing=a.routing, model=a.model, effort=a.effort, fallback_model=a.fallback_model,
                           fallback_effort=a.fallback_effort, routing_reason=a.routing_reason)
            elif a.cmd in ("done", "fail"):
                finish_item(pl, a.id, "done" if a.cmd == "done" else "failed", a.summary,
                            getattr(a, "reuse_evidence", False), a.harness, getattr(a, "reconciled", False),
                            actual_model=a.actual_model, actual_effort=a.actual_effort)
            elif a.cmd in ("attach", "inspect"):
                observe_item(pl, a.id, "attach-worker" if a.cmd == "attach" else "observe-worker",
                             getattr(a, "worker_id", None), a.pid, a.summary, a.harness)
            st = live(pl, a.harness)
            if a.cmd == "next":
                print(json.dumps([dict(st["items"][i]) for i in runnable(st)], indent=1))
            else:
                print(json.dumps(status(st), indent=1))
            return 0
        route = make_route(str(Path(a.routing).resolve()) if a.routing else None, a.harness, a.model, a.effort)
        res = plan(json.loads(Path(a.tasks).read_text()), pol=pol, route=route)
    except (PlanError, ValueError, OSError) as e:
        print(f"plan error: {e}", file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps(res, indent=1))
    else:
        print(f"workers at once: {res['max_concurrent_workers']}" + "".join(f" ({w})" for w in res["concurrency_reasons"]))
        for i, w in enumerate(res["waves"], 1):
            print(f"wave {i}: inline {w['inline_first']} | delegated {w['delegated_batches']}")
        for tid, x in res["assignments"].items():
            print(f"  {tid}: {x['strategy']} {x['model']}/{x['effort']} ({x['why']})")
        for s in res["skipped"]:
            print(f"  skipped {s['id']}: {s['reason']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
