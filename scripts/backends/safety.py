"""Production safety for a backend, taken from the `safety` contract of its manifest (references/backends.md).

Nothing here is a second lease system. The leases are session.py's (the project lease, and Premiere's machine-wide
application lease); recovery of a stale holder is session.py's zombie-aware path (`recover`, #69 and #89); what is new
is only that each backend says, in its capability record, which of them it needs and what checkpoint, readback and
retention it offers, and that a project-only backend (FableCut, Kdenlive/MLT, the engines) can hold its lease through
`hold()` without a Premiere session.

  contract(manifest)                 the validated safety block (ContractMissing when absent)
  lease_requirements(manifest, root) the lease files this backend needs for one production
  hold(manifest, root)               context manager: take the project lease when the backend needs it (through the
                                     same gates as `session.py claim`), verify (never take) an application lease,
                                     release only what it took and only when no other hold of the session still uses it
  retention_keeps(root)              what the production's backend says must be kept (the hook for retention code)
"""
import contextlib
import fcntl
import json
import os
import sys
import uuid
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


_HOOKS = {}          # test seam: name -> callable(holds), called at the named point of a hold (never set in production)


def _hook(name, holds):
    if name in _HOOKS:
        _HOOKS[name](holds)


class _Holds:
    """The builds of one session that are using a project lease at once. A lease taken by the first is not given up
    while another is still running: each hold registers a nonce next to the lease, and the lease taken by a hold is
    released by the last one to leave (a nonce whose process is gone is ignored and pruned).

    The registry's `.lock` file is never unlinked and its folder is never removed: a lock file that comes and goes
    lets two holds lock two different inodes and both believe they are alone. After taking the lock the holder also
    checks that the file it locked is still the file at that path, and tries again if it is not."""

    def __init__(self, lease):
        self.dir = lease.parent / (lease.stem + ".holds")
        self.nonce = uuid.uuid4().hex
        self._lockfile = None

    @contextlib.contextmanager
    def locked(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.dir / ".lock"
        while True:
            lock = open(path, "a")
            _hook("open", self)
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                try:
                    current = os.stat(path).st_ino == os.fstat(lock.fileno()).st_ino
                except FileNotFoundError:
                    current = False
                if current:
                    break
            except BaseException:
                lock.close()
                raise
            lock.close()                     # the file at the path is not the one this lock is on: lock the current one
            self.dir.mkdir(parents=True, exist_ok=True)
        self._lockfile = lock
        try:
            _hook("locked", self)
            yield
        finally:
            _hook("unlocking", self)
            self._lockfile = None
            lock.close()

    @staticmethod
    def _alive(pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            return True
        return True

    def register(self):
        _hook("register", self)
        (self.dir / f"{self.nonce}.hold").write_text(json.dumps({"pid": os.getpid()}))

    def others(self):
        live = []
        for f in sorted(self.dir.glob("*.hold")):
            if f.stem == self.nonce:
                continue
            try:
                pid = json.loads(f.read_text()).get("pid")
            except (OSError, ValueError):
                pid = None
            if isinstance(pid, int) and self._alive(pid):
                live.append(f.stem)
            else:
                f.unlink(missing_ok=True)          # its process is gone: not a user of the lease any more
        return live

    @property
    def took(self):
        return (self.dir / "took").exists()

    def mark_took(self):
        (self.dir / "took").write_text(self.nonce)

    def leave(self):
        """Unregister; True when this was the last live hold of a lease a hold took (so it is to be released)."""
        (self.dir / f"{self.nonce}.hold").unlink(missing_ok=True)
        last = not self.others()
        release = last and self.took
        if last:
            (self.dir / "took").unlink(missing_ok=True)
        return release

    def tidy(self):
        """Nothing is removed: the folder and its lock stay (see the class note); only registrations come and go."""
        _hook("tidy", self)


@contextlib.contextmanager
def hold(manifest, project, *, harness=None, note="independent build", acknowledge_inflight=False,
         outstanding_cleared=False, storage_check=None):
    """Hold the leases the backend's manifest requires for the duration of a build; yield a report of what was done.

    The project lease is claimed through the same gates as `session.py claim` (an authorised environment, no other
    session open in the project, no uncleared handoff leftovers: session.claim_gates) and then session.claim_one (so a
    live holder blocks, a stale or zombie holder is taken over by the recovery path, and unconfirmed native operations
    hold the claim back). It is released afterwards only when this call took it and no other hold of the same
    session is still using it. An application lease is only verified: the operator claims it, native_build keeps
    re-checking it. Without an identifiable harness session nothing can own a lease, so none is written: a free
    lease passes (reported as checked-only), a held or stale one refuses. An optional storage_check raises when the
    caller's pinned storage is unavailable or changed. Check before acquiring or touching release paths and leave
    their records for the normal recovery path if storage is lost."""
    project = Path(project).resolve()
    needs = lease_requirements(manifest, project)
    report = {"backend": manifest["id"], "recovery": contract(manifest)["lease"].get("recovery"), "leases": []}
    if not needs:
        yield report
        return
    env = session.environment(harness)
    registered = []                                  # (holds, path) of every project lease this hold is using

    def may_release():
        if storage_check is not None:
            try:
                storage_check()
            except Exception as error:
                report["release_refused"] = str(error)
                return False
        return True

    try:
        for need in needs:
            if storage_check is not None:
                storage_check()
            name, path = need["name"], need["path"]
            if need["scope"] == "application":
                state, _ = session.lease_state(path, env)
                if state != "mine":
                    raise _refusal(name, path, env, project, state if state != "free" else "not held by this session")
                report["leases"].append({"lease": name, "action": "verified-held"})
                continue
            session.refuse_real_state(path)
            holds = _Holds(path) if env.get("pid") else None
            with (holds.locked() if holds else contextlib.nullcontext()):
                if storage_check is not None:
                    storage_check()
                state, _ = session.lease_state(path, env)
                if state == "mine":
                    if holds and not holds.others():
                        # no live build is using it: a `took` marker left by one that died is stale, and the lease
                        # may since have been reclaimed by the operator. This hold did not take it.
                        (holds.dir / "took").unlink(missing_ok=True)
                    report["leases"].append({"lease": name, "action": "already-held"})
                elif not env.get("pid"):
                    if state != "free":
                        raise _refusal(name, path, env, project, state)
                    report["leases"].append({"lease": name, "action": "checked-only",
                                             "why": "no harness session was identified, so no lease can be owned or written"})
                    continue
                else:
                    gates, refusal = session.claim_gates(env, project, outstanding_cleared)
                    if refusal:
                        raise LeaseRefused(refusal + " Nothing was taken.")
                    if session.claim_one(path, env, project, note, acknowledge_inflight) is None:
                        raise _refusal(name, path, env, project, state)
                    holds.mark_took()
                    session.claim_aftermath(project, env, gates)
                    report["leases"].append({"lease": name, "action": "claimed" if state == "free" else "taken-over-stale"})
                if holds:
                    holds.register()
                    registered.append((holds, path))
        yield report
    finally:
        failed = sys.exc_info()[0] is not None
        for holds, path in reversed(registered):
            if not may_release():
                continue
            with holds.locked():
                if not may_release():
                    continue
                if holds.leave():
                    session.release_one(path, env, project)
                holds.tidy()
        if not failed and "release_refused" in report:
            raise LeaseRefused(f"project lease release skipped: {report['release_refused']}; recover after remount")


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
