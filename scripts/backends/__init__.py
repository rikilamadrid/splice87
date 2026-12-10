"""Backend execution boundary for the canonical production representation."""

from dataclasses import dataclass
from typing import Protocol

ROUTES = (
    "structured-project", "application-scripting", "mcp", "timeline-interchange",
    "external-render", "manual", "unavailable",
)
ROLES = ("editor", "engine", "compositor", "import")
# The one status vocabulary (references/backends.md). Every capability record, backend selection record and
# build/render receipt carries a word from TECHNICAL_STATUS; `director-approved` is a separate axis (a person's
# approval, never technical evidence) and so is not a technical status.
TECHNICAL_STATUS = (
    "researched", "implemented", "fake-connector-tested", "synthetic-tested",
    "render-validated", "native-tested", "production-proven",
)
STATUS = (*TECHNICAL_STATUS, "director-approved")
RANK = {word: index for index, word in enumerate(TECHNICAL_STATUS)}
LOWEST = TECHNICAL_STATUS[0]
FAILED_CEILING = "implemented"      # a run that failed proved nothing beyond "the code exists"
# Words older records used for the same evidence. Each maps to the nearest word that does not claim more
# than the old one did; none maps upward.
LEGACY_STATUS = {
    "draft-validated": "synthetic-tested",   # a checked draft from proxies is not a validated master
    "failed": FAILED_CEILING,
}


class StatusError(ValueError):
    """A status that is not in the vocabulary."""


def check_status(word, where="status"):
    """Return `word` when it is a technical status, otherwise raise StatusError. Unknown words are never guessed."""
    if not isinstance(word, str) or word not in RANK:
        raise StatusError(f"{where}: {word!r} is not a status word (one of {', '.join(TECHNICAL_STATUS)})")
    return word


def weakest(*words):
    """The lowest-evidence word of those given: when in doubt a status is downgraded, never raised."""
    if not words:
        raise StatusError("no status to compare")
    return min((check_status(w) for w in words), key=RANK.__getitem__)


def cap(word, ceiling):
    """`word`, lowered to `ceiling` when it would claim more."""
    return weakest(word, ceiling)


def status_of(record, where="record"):
    """The status of a persisted record, or (LOWEST, basis) when it predates the vocabulary.

    Returns (word, basis): basis is "recorded" for a stored word, "legacy-alias" when an older word was mapped
    down, and "legacy-default" when the record had none (treated as the lowest status, never upgraded).
    An unknown word raises StatusError: it is not guessed at."""
    value = (record or {}).get("status", (record or {}).get("validation"))
    if isinstance(value, dict):                 # manifest-level `validation: {overall: ...}`
        value = value.get("overall")
    if value is None:
        return LOWEST, "legacy-default"
    if isinstance(value, str) and value in LEGACY_STATUS:
        return LEGACY_STATUS[value], "legacy-alias"
    return check_status(value, where), "recorded"


def stamp(record, word, basis="recorded"):
    """Write an explicit, validated status (and how it was established) into a record."""
    record["status"] = check_status(word)
    record["status_basis"] = basis
    return record


def normalize_record(record, where="record"):
    """A persisted record with an explicit status: a missing one becomes LOWEST with basis legacy-default.
    The stored word is only ever kept or lowered."""
    word, basis = status_of(record, where)
    out = dict(record)
    out["status"] = word
    out["status_basis"] = record.get("status_basis", basis) if basis == "recorded" else basis
    return out


def normalize_capabilities(manifest):
    """Give every capability record of a backend manifest an explicit `status`.

    The shipped manifests spell the per-capability status `validation` (the same vocabulary); both spellings are
    read, they must agree when both are present, and a record with neither is the lowest status. The manifest's
    own `status` is its overall one."""
    out = dict(manifest)
    ops = dict(out.get("ops") or {})
    ops["supported"] = [_with_status(o, f"{manifest.get('id')}: op {o.get('op')}") for o in ops.get("supported", [])]
    out["ops"] = ops
    for section in ("native_editing", "rendering"):
        out[section] = [_with_status(c, f"{manifest.get('id')}: {section} {c.get('capability')}")
                        for c in out.get(section, [])]
    word, basis = status_of(out, f"{manifest.get('id')}: overall")
    out["status"], out["status_basis"] = word, basis
    return out


def _with_status(record, where):
    if "status" in record and "validation" in record and record["status"] != record["validation"]:
        raise StatusError(f"{where}: status {record['status']!r} and validation {record['validation']!r} disagree")
    word, basis = status_of(record, where)
    return {**record, "status": word, "status_basis": basis}


# Production safety, negotiated per backend (the `safety` block of each manifest, references/backends.md). A backend
# declares what it needs and what it offers; nothing is reduced to a common denominator. Each part carries its own
# status and evidence in the one vocabulary above, and none may claim more than the manifest's overall status.
APPLICATION_LEASES = ("premiere", "blender")   # keys of session.application_lease_path that a backend can require
CHECKPOINT_KINDS = ("native-journal", "project-file", "none")
RETENTION_KEEPS = ("project-file", "journal", "editable-sources", "receipts")
SAFETY_PARTS = ("lease", "checkpoint", "readback", "retention")
RECOVERY = "zombie-aware"                    # session.py recover / claim_one (#69, #89): the only recovery path


def safety_problems(safety, role, overall):
    """-> problems with a manifest's `safety` block (empty when it honours the contract)."""
    if not isinstance(safety, dict):
        return ["safety must be an object with lease, checkpoint, readback and retention"]
    probs = [f"safety.{k} is required" for k in SAFETY_PARTS if not isinstance(safety.get(k), dict)]
    probs += [f"safety.{k} is not a safety part" for k in safety if k not in SAFETY_PARTS]
    if probs:
        return probs
    for name in SAFETY_PARTS:
        part = safety[name]
        try:
            word = check_status(part.get("status"), f"safety.{name}")
            if overall in RANK and RANK[word] > RANK[overall]:
                probs.append(f"safety.{name}: status {word} is above the manifest's overall {overall}")
        except StatusError as e:
            probs.append(str(e))
        ev = part.get("evidence")
        if not (isinstance(ev, list) and ev and all(isinstance(x, str) and x for x in ev)):
            probs.append(f"safety.{name}: a status needs its evidence")
    lease = safety["lease"]
    if not isinstance(lease.get("project"), bool):
        probs.append("safety.lease.project must be true or false")
    app = lease.get("application")
    if app is not None and app not in APPLICATION_LEASES:
        probs.append(f"safety.lease.application must be null or one of {', '.join(APPLICATION_LEASES)}")
    if app is not None and lease.get("project") is not True:
        probs.append("safety.lease: an application lease is always taken together with the project lease")
    if role == "editor" and lease.get("project") is not True:
        probs.append("safety.lease: an editor backend holds the project lease")
    if lease.get("project") is False and role != "import":
        probs.append("safety.lease: only a manual import target takes no lease")
    if lease.get("project") or app:
        if lease.get("recovery") != RECOVERY:
            probs.append(f"safety.lease.recovery must be {RECOVERY!r} (session.py recover, the zombie-aware path)")
    check = safety["checkpoint"]
    if check.get("kind") not in CHECKPOINT_KINDS:
        probs.append(f"safety.checkpoint.kind must be one of {', '.join(CHECKPOINT_KINDS)}")
    if role == "editor" and check.get("kind") == "none":
        probs.append("safety.checkpoint: an editor backend has a checkpoint")
    for name in ("checkpoint", "readback"):
        if not (isinstance(safety[name].get("mechanism"), str) and safety[name]["mechanism"].strip()):
            probs.append(f"safety.{name}.mechanism must say how")
    keeps = safety["retention"].get("keeps")
    if not (isinstance(keeps, list) and all(k in RETENTION_KEEPS for k in keeps)):
        probs.append(f"safety.retention.keeps must list only {', '.join(RETENTION_KEEPS)}")
    elif role == "editor" and not {"project-file", "receipts"} <= set(keeps):
        probs.append("safety.retention: an editor backend keeps its project file and its receipts")
    return probs


@dataclass(frozen=True)
class Unsupported:
    reason: str
    alternatives: tuple[str, ...] = ()


class Adapter(Protocol):
    def capabilities(self) -> dict:
        """Return the manifest including execution routes and available evidence."""

    def plan(self, element: dict) -> dict | Unsupported:
        """Translate one canonical element or state what prevents the operation."""

    def build(self, production: dict, **context) -> dict | Unsupported:
        """Execute a plan under backend ownership and return artifacts and observed state."""

    def verify(self, production: dict, actual: dict) -> dict:
        """Check project readback against the intended production."""
