"""Production safety for a backend, taken from the `safety` contract of its manifest (references/backends.md).

Nothing here is a second lease system. The leases are session.py's (the project lease, and Premiere's machine-wide
application lease); recovery of a stale holder is session.py's zombie-aware path (`recover`, #69 and #89); what is new
is only that each backend says, in its capability record, which of them it needs and what checkpoint, readback and
retention it offers, and that a project-only backend (FableCut, Kdenlive/MLT, the engines) can hold its lease through
`hold()` without a Premiere session.

  contract(manifest)                 the validated safety block (ContractMissing when absent)
  lease_requirements(manifest, root) the lease files this backend needs for one production
  hold(manifest, root)               context manager: take the project lease when the backend needs it, verify (never
                                     take) an application lease, release only what it took
  retention_keeps(root)              what the production's backend says must be kept (the hook for retention code)
"""
import contextlib
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import backend_plan  # noqa: E402
import session  # noqa: E402


class ContractMissing(Exception):
    """A manifest without a valid safety block: its backend cannot be used for a production."""


class LeaseRefused(Exception):
    """A lease this backend needs is held by another live session, is stale and cannot be taken from here, or is not
    ours. The message says why and how to look (`session.py recover`); nothing was taken or killed."""


def contract(manifest):
    probs = backend_plan.safety_problems(manifest.get("safety"), manifest.get("role"),
                                         (manifest.get("validation") or {}).get("overall"))
    if probs:
        raise ContractMissing(f"{manifest.get('id')}: " + "; ".join(probs[:3]))
    return manifest["safety"]


def lease_requirements(manifest, project):
    """[{name, path, scope}]: the project lease, then the application lease, for the leases this backend declares."""
    lease = contract(manifest)["lease"]
    out = []
    if lease["project"]:
        out.append({"name": "project", "scope": "project", "path": session.lease_path(project)})
    if lease.get("application"):
        out.append({"name": lease["application"], "scope": "application",
                    "path": session.application_lease_path(lease["application"])})
    return out


def _refusal(name, path, env, project, state):
    row = session.diagnose(f"{name} lease", path, env, project)
    return LeaseRefused(f"the {name} lease is {state} ({row.get('detail')}); `session.py recover --project "
                        f"{project}` shows why and whether it is safely recoverable. Nothing was taken or stopped.")


@contextlib.contextmanager
def hold(manifest, project, *, harness=None, note="independent build", acknowledge_inflight=False):
    """Hold the leases the backend's manifest requires for the duration of a build; yield a report of what was done.

    The project lease is claimed through session.claim_one (so a live holder blocks, a stale or zombie holder is
    taken over by the recovery path, and unconfirmed native operations hold the claim back) and released afterwards
    only when this call took it. An application lease is only verified: the operator claims it, native_build keeps
    re-checking it. Without an identifiable harness session nothing can own a lease, so none is written: a free
    lease passes (reported as checked-only), a held or stale one refuses."""
    project = Path(project)
    needs = lease_requirements(manifest, project)
    report = {"backend": manifest["id"], "recovery": contract(manifest)["lease"].get("recovery"), "leases": []}
    if not needs:
        yield report
        return
    env = session.environment(harness)
    taken = []
    try:
        for need in needs:
            name, path = need["name"], need["path"]
            state, _ = session.lease_state(path, env)
            if need["scope"] == "application":
                if state != "mine":
                    raise _refusal(name, path, env, project, state if state != "free" else "not held by this session")
                report["leases"].append({"lease": name, "action": "verified-held"})
            elif state == "mine":
                report["leases"].append({"lease": name, "action": "already-held"})
            elif not env.get("pid"):
                if state != "free":
                    raise _refusal(name, path, env, project, state)
                report["leases"].append({"lease": name, "action": "checked-only",
                                         "why": "no harness session was identified, so no lease can be owned or written"})
            else:
                if session.claim_one(path, env, project, note, acknowledge_inflight) is None:
                    raise _refusal(name, path, env, project, state)
                taken.append(path)
                report["leases"].append({"lease": name, "action": "claimed" if state == "free" else "taken-over-stale"})
        yield report
    finally:
        for path in reversed(taken):
            session.release_one(path, env, project)


def retention_keeps(project):
    """What the production's backend (recorded, or implied by existing Premiere work) says must be kept when the
    production is cleaned up or archived: the hook for retention code. {"backend", "keeps", "status", "declared",
    "implied"}; declared is False when the production has no backend yet."""
    choice = backend_plan.effective_choice(project)
    if not choice:
        return {"backend": None, "keeps": [], "status": None, "declared": False, "implied": False}
    manifest = backend_plan.load_manifests().get(choice["backend"])
    if manifest is None:
        raise ContractMissing(f"the production records {choice['backend']!r}, which has no manifest")
    part = contract(manifest)["retention"]
    return {"backend": choice["backend"], "keeps": list(part["keeps"]), "status": part["status"], "declared": True,
            "implied": bool(choice.get("implied"))}
