#!/usr/bin/env python3
"""Per-production provenance of user-supplied analysis models (SPLICE87). Standard library only; runs nothing.

Same policy as title fonts (licences.font_records): the skill cannot vouch for a file or server the director chose,
so it records what was used, per production, and the build's provenance block (licences.build_provenance) carries
the record. Nothing here verifies a licence; every entry stays `unverified` under LICENSES/registry.json
`whisper-models` or `local-vlm-server`.

  whisper/ggml model files (transcribe.py, song_manifest.py transcribe): file name, size and SHA-256, plus the
      source and licence the director declared in a sidecar `<model file>.provenance.json`
      ({"source": "...", "licence": "..."}) or with `declare`; otherwise "user-supplied, unverified".
  local VLM endpoint (vlm_client.py): scheme://host:port only (no credentials, path or query) and the model id the
      server reported, if it reported one.

The ledger is <project>/.film-editor/model_provenance.json. Only file names are kept, never machine paths. A
transcript in <project>/.film-editor/transcripts/ whose model has no ledger entry is reported as an unrecorded use:
`independent_build.py --require-provenance` refuses it, as it refuses an asset with no recorded source; a recorded
but unverified model only warns, like a system font.

  model_provenance.py show --project ROOT [--json]
  model_provenance.py declare --project ROOT (--id ID | --model PATH | --file NAME --sha256 HEX)
                              [--source TEXT] [--licence TEXT]
      a declaration on an existing entry, or a new entry for a model given by path (name, size and hash are read)
      or by file name and SHA-256 (for example the model behind transcripts that were made before recording)
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

SCHEMA = "splice87.model-provenance/1"
LEDGER = Path(".film-editor") / "model_provenance.json"
USER_SUPPLIED = "user-supplied, unverified"
UNVERIFIED = "unverified"
DEFAULT_PORTS = {"http": 80, "https": 443}


def ledger_path(project):
    return Path(project) / LEDGER


def load(project):
    p = ledger_path(project)
    if not p.is_file():
        return {"schema": SCHEMA, "entries": []}
    doc = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or not isinstance(doc.get("entries"), list):
        raise ValueError(f"{p}: not a model provenance ledger")
    return doc


def _save(project, doc):
    p = ledger_path(project)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, p)
    return p


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _declared(path):
    """The source and licence the director wrote next to the model, if any."""
    side = Path(str(path) + ".provenance.json")
    try:
        d = json.loads(side.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: d[k].strip() for k in ("source", "licence") if isinstance(d.get(k), str) and d[k].strip()}


def model_record(path, role="transcription", project=None):
    """The record of one ggml model file. The hash is reused from the ledger while name, size and mtime match."""
    p = Path(path)
    rec = {"kind": "whisper-model", "role": role, "registry_entry": "whisper-models", "file": p.name,
           "size": None, "sha256": None, "licence_status": UNVERIFIED}
    try:
        st = p.stat()
        rec["size"], rec["mtime_ns"] = st.st_size, st.st_mtime_ns
        known = None
        if project is not None:
            known = next((e for e in load(project)["entries"] if e.get("kind") == "whisper-model"
                          and (e.get("file"), e.get("size"), e.get("mtime_ns")) == (p.name, st.st_size, st.st_mtime_ns)
                          and e.get("sha256")), None)
        rec["sha256"] = known["sha256"] if known else _sha256(p)
    except (OSError, ValueError):
        pass
    d = _declared(p)
    rec.update(source=d.get("source", USER_SUPPLIED), licence=d.get("licence", UNVERIFIED), declared=bool(d))
    rec["id"] = f"whisper-model:{rec['sha256'][:16]}" if rec["sha256"] else f"whisper-model:{p.name}"
    return _status(rec)


def endpoint_identity(url):
    """scheme://host:port of a server URL: credentials, path, query and fragment are dropped."""
    u = urlsplit(url if "://" in url else "http://" + url)
    scheme = (u.scheme or "http").lower()
    host = (u.hostname or "").lower()
    if ":" in host:
        host = f"[{host}]"
    try:
        port = u.port or DEFAULT_PORTS.get(scheme)
    except ValueError:
        port = None
    return f"{scheme}://{host}" + (f":{port}" if port else "")


def _model_name(name):
    """A reported model id, never a machine path (llama-server may report the weights' file path)."""
    if not isinstance(name, str) or not name.strip():
        return None
    name = name.strip()
    if name.startswith(("/", "~")) or "\\" in name or re.match(r"^[A-Za-z]:", name):
        name = re.split(r"[\\/]", name)[-1]
    return name or None


def endpoint_record(url, model=None):
    model = _model_name(model)
    ident = endpoint_identity(url)
    rec = {"kind": "vlm-endpoint", "registry_entry": "local-vlm-server", "endpoint": ident, "model": model,
           "model_reported": model is not None, "source": USER_SUPPLIED, "licence": UNVERIFIED,
           "licence_status": UNVERIFIED, "declared": False, "id": f"vlm-endpoint:{ident}|{model or '?'}"}
    return _status(rec)


def _status(rec):
    if rec["kind"] != "whisper-model":
        need = ("endpoint",)
    elif rec.get("declared_by") == "hash":     # declared by name and SHA-256: the file itself was not read
        need = ("file", "sha256")
    else:
        need = ("file", "size", "sha256")
    rec["missing"] = [k for k in need if not rec.get(k) and rec.get(k) != 0]
    rec["status"] = "recorded" if not rec["missing"] else "unrecorded"
    return rec


def note(project, rec, used_by):
    """Add or refresh a record in the production's ledger. A declaration made with `declare` is kept."""
    doc = load(project)
    now = _now()
    old = next((e for e in doc["entries"] if e.get("id") == rec["id"]), None)
    if old is None:
        old = {**rec, "used_by": [], "first_used": now}
        doc["entries"].append(old)
    else:
        keep = {k: old[k] for k in ("source", "licence", "declared") if old.get("declared") and not rec.get("declared")}
        old.update(rec, **keep)
    if used_by not in old["used_by"]:
        old["used_by"].append(used_by)
    old["last_used"] = now
    _save(project, doc)
    return old


HEX64 = re.compile(r"[0-9a-f]{64}")


def declare(project, rid=None, source=None, licence=None, model=None, file=None, sha256=None):
    """Declare a source and licence. With `model` (a path) or `file` and `sha256`, the entry is created when the
    ledger has none."""
    if model is not None:
        rec = model_record(model, project=project)
        if rec["status"] != "recorded":
            raise ValueError(f"cannot read the model file {Path(model).name} (missing {', '.join(rec['missing'])})")
        rid = note(project, rec, "declare")["id"]
    elif sha256 is not None or file is not None:
        if not (file and isinstance(sha256, str) and HEX64.fullmatch(sha256.lower())):
            raise ValueError("a model declared by hash needs --file NAME and a 64-digit --sha256")
        sha256, name = sha256.lower(), Path(file).name
        doc = load(project)
        hit = next((x for x in doc["entries"] if x.get("kind") == "whisper-model" and x.get("sha256") == sha256), None)
        if hit is None:
            rec = _status({"kind": "whisper-model", "role": "transcription", "registry_entry": "whisper-models",
                           "file": name, "size": None, "sha256": sha256, "source": USER_SUPPLIED,
                           "licence": UNVERIFIED, "licence_status": UNVERIFIED, "declared": False,
                           "declared_by": "hash", "id": f"whisper-model:{sha256[:16]}"})
            hit = note(project, rec, "declare")
        rid = hit["id"]
    if rid is None:
        raise ValueError("give --id, --model, or --file with --sha256")
    doc = load(project)
    e = next((x for x in doc["entries"] if x.get("id") == rid), None)
    if e is None:
        raise ValueError(f"no entry {rid!r} in {ledger_path(project)}")
    if source:
        e["source"] = source
    if licence:
        e["licence"] = licence
    e["declared"] = True           # declared by the director: still unverified by the skill
    _save(project, doc)
    return e


def transcript_uses(project):
    """(model file name, sha256 or None) of every cached transcript in the production."""
    out = set()
    for f in sorted((Path(project) / ".film-editor" / "transcripts").glob("*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and isinstance(d.get("_model"), str):
            out.add((d["_model"], d.get("_model_sha256")))
    return out


def records(project):
    """Every model and endpoint the production used: the ledger, plus an `unrecorded` row for each transcript model
    the ledger does not know."""
    if project is None:
        return []
    doc = load(project)
    rows = [{k: v for k, v in e.items() if k != "mtime_ns"} for e in doc["entries"]]
    models = [e for e in rows if e.get("kind") == "whisper-model"]
    for name, sha in sorted(transcript_uses(project), key=lambda x: (x[0], x[1] or "")):
        if any((sha and e.get("sha256") == sha) or (not sha and e.get("file") == name and e.get("status") == "recorded")
               for e in models):
            continue
        rows.append({"id": f"whisper-model:{sha[:16] if sha else name}", "kind": "whisper-model",
                     "role": "transcription", "registry_entry": "whisper-models", "file": name, "size": None,
                     "sha256": sha, "source": USER_SUPPLIED, "licence": UNVERIFIED, "licence_status": UNVERIFIED,
                     "declared": False, "status": "unrecorded", "missing": ["ledger entry"],
                     "used_by": ["transcripts"]})
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="verb", required=True)
    s = sub.add_parser("show")
    s.add_argument("--project", required=True)
    s.add_argument("--json", action="store_true")
    d = sub.add_parser("declare")
    d.add_argument("--project", required=True)
    d.add_argument("--id")
    d.add_argument("--model", help="the model file: create its entry when there is none")
    d.add_argument("--file", help="the model's file name, with --sha256, when the file is not at hand")
    d.add_argument("--sha256")
    d.add_argument("--source")
    d.add_argument("--licence")
    a = ap.parse_args(argv)
    try:
        if a.verb == "declare":
            if not (a.source or a.licence):
                print("give --source and/or --licence", file=sys.stderr)
                return 2
            print(json.dumps(declare(a.project, a.id, a.source, a.licence, model=a.model, file=a.file,
                                     sha256=a.sha256), indent=1))
            return 0
        rows = records(a.project)
        if a.json:
            print(json.dumps(rows, indent=1))
        else:
            for r in rows:
                what = r.get("file") if r["kind"] == "whisper-model" else f"{r['endpoint']} {r.get('model') or ''}"
                print(f"{r['id']}: {what} | {r['source']} | {r['licence']} [{r['status']}]")
        return 1 if any(r["status"] != "recorded" for r in rows) else 0
    except (OSError, ValueError) as e:
        print(f"model_provenance: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
