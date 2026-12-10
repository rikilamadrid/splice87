#!/usr/bin/env python3
"""Persistent voice identity registry: one JSON file per production that pins every cast voice to the exact model, prompt,
seed, reference clip and approvals that define it. Standard library only. Guidance: references/voice-casting-direction.md.

  voice_identity.py add --registry R.json --id ID --role ROLE --origin designed|clone-of-designed|human
                    --engine NAME --model-repo REPO --model-revision REV --licence SPDX
                    --reference CLIP.wav (--transcript TEXT | --transcript-file F)
                    [--design-prompt TEXT | --design-prompt-file F] [--seed N] [--param KEY=VALUE ...]
                    [--params-json F] [--consent-record REF] [--note TEXT] [--replace]
      register a voice. The reference clip must exist; its SHA-256 is recorded. Paths inside the registry's folder are
      stored relative to it. --origin human needs --consent-record (a pointer to the private consent record, never
      the record itself). --replace keeps the previous entry in the voice's history; approvals bound to the old
      reference stay in history and do not carry over.
  voice_identity.py show --registry R.json --id ID [--json]
  voice_identity.py list --registry R.json [--json]
  voice_identity.py verify --registry R.json [--id ID] [--json]
      every reference clip exists and still hashes to the recorded SHA-256. Exit 0 when all match, 1 otherwise.
  voice_identity.py approve --registry R.json --id ID --by NAME --scope SCOPE [--note TEXT]
      append an approval bound to the current reference hash. Refused (exit 1) when the reference is missing or changed.
      An approval records a human decision after listening; this tool never decides one.

Exit codes: 0 ok, 1 verification failed or refused, 2 usage or registry error.
"""
import argparse
import datetime as _dt
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

SCHEMA = "splice87.voice-identity/1"
ORIGINS = ("designed", "clone-of-designed", "human")


class RegistryError(Exception):
    pass


def now():
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat()


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load(registry):
    registry = Path(registry)
    if not registry.exists():
        return {"schema": SCHEMA, "voices": {}}
    try:
        data = json.loads(registry.read_text())
    except (OSError, json.JSONDecodeError) as error:
        raise RegistryError(f"cannot read registry {registry}: {error}") from error
    if data.get("schema") != SCHEMA or not isinstance(data.get("voices"), dict):
        raise RegistryError(f"{registry} is not a {SCHEMA} registry")
    return data


def save(registry, data):
    registry = Path(registry)
    registry.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".voices-", suffix=".json", dir=registry.parent)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, registry)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def stored_path(registry, path):
    """Relative to the registry's folder when inside it, so the production can move as a whole."""
    path = Path(path).resolve()
    base = Path(registry).resolve().parent
    try:
        return path.relative_to(base).as_posix()
    except ValueError:
        return str(path)


def resolve(registry, stored):
    p = Path(stored)
    return p if p.is_absolute() else Path(registry).resolve().parent / p


def parse_param(text):
    if "=" not in text:
        raise RegistryError(f"--param {text!r} must be KEY=VALUE")
    key, value = text.split("=", 1)
    try:
        value = json.loads(value)
    except json.JSONDecodeError:
        pass
    return key.strip(), value


def read_text_arg(text, file):
    if file:
        return Path(file).read_text().strip()
    return text


def add(registry, *, voice_id, role, origin, engine, model_repo, model_revision, licence, reference, transcript,
        design_prompt=None, seed=None, params=None, consent_record=None, note=None, replace=False):
    if origin not in ORIGINS:
        raise RegistryError(f"origin must be one of {ORIGINS}")
    if origin == "human" and not consent_record:
        raise RegistryError("a human voice needs --consent-record (pointer to the private consent record)")
    if origin == "designed" and not design_prompt:
        raise RegistryError("a designed voice needs its design prompt")
    if not transcript:
        raise RegistryError("the reference transcript is required (exact words spoken in the clip)")
    ref = Path(reference)
    if not ref.is_file():
        raise RegistryError(f"reference clip not found: {reference}")
    data = load(registry)
    previous = data["voices"].get(voice_id)
    if previous and not replace:
        raise RegistryError(f"voice {voice_id!r} already registered (use --replace to supersede it)")
    entry = {
        "id": voice_id,
        "role": role,
        "origin": origin,
        "engine": engine,
        "model": {"repo": model_repo, "revision": model_revision},
        "licence": licence,
        "design_prompt": design_prompt,
        "seed": seed,
        "reference": {"path": stored_path(registry, ref), "sha256": sha256(ref), "transcript": transcript},
        "params": params or {},
        "consent_record": consent_record,
        "note": note,
        "created_at": now(),
        "approvals": [],
        "history": [],
    }
    if previous:
        history = previous.pop("history", [])
        entry["history"] = history + [{**previous, "superseded_at": now()}]
        if previous["reference"]["sha256"] == entry["reference"]["sha256"]:
            entry["approvals"] = previous.get("approvals", [])   # same bytes: the approvals still describe them
    data["voices"][voice_id] = entry
    save(registry, data)
    return entry


def check(registry, entry):
    ref = entry["reference"]
    path = resolve(registry, ref["path"])
    if not path.is_file():
        return {"id": entry["id"], "ok": False, "problem": "missing", "path": str(path)}
    actual = sha256(path)
    if actual != ref["sha256"]:
        return {"id": entry["id"], "ok": False, "problem": "hash mismatch", "path": str(path),
                "expected": ref["sha256"], "actual": actual}
    return {"id": entry["id"], "ok": True, "path": str(path)}


def verify(registry, voice_id=None):
    data = load(registry)
    voices = data["voices"]
    if voice_id is not None:
        if voice_id not in voices:
            raise RegistryError(f"unknown voice {voice_id!r}")
        voices = {voice_id: voices[voice_id]}
    return [check(registry, v) for v in voices.values()]


def approve(registry, voice_id, by, scope, note=None):
    data = load(registry)
    entry = data["voices"].get(voice_id)
    if entry is None:
        raise RegistryError(f"unknown voice {voice_id!r}")
    result = check(registry, entry)
    if not result["ok"]:
        return None, result
    record = {"by": by, "scope": scope, "at": now(), "reference_sha256": entry["reference"]["sha256"]}
    if note:
        record["note"] = note
    entry["approvals"].append(record)
    save(registry, data)
    return record, result


def current_approvals(entry):
    return [a for a in entry.get("approvals", []) if a.get("reference_sha256") == entry["reference"]["sha256"]]


def summary_line(entry):
    approved = current_approvals(entry)
    status = "approved: " + ", ".join(f"{a['scope']} ({a['by']})" for a in approved) if approved else "not approved"
    return (f"{entry['id']:<18} {entry['role']:<18} {entry['origin']:<17} {entry['engine']:<22} "
            f"{entry['licence']:<12} {status}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("add", help="register a voice")
    a.add_argument("--registry", required=True)
    a.add_argument("--id", required=True)
    a.add_argument("--role", required=True)
    a.add_argument("--origin", required=True, choices=ORIGINS)
    a.add_argument("--engine", required=True)
    a.add_argument("--model-repo", required=True)
    a.add_argument("--model-revision", required=True)
    a.add_argument("--licence", required=True)
    a.add_argument("--reference", required=True)
    g = a.add_mutually_exclusive_group(required=True)
    g.add_argument("--transcript")
    g.add_argument("--transcript-file")
    g = a.add_mutually_exclusive_group()
    g.add_argument("--design-prompt")
    g.add_argument("--design-prompt-file")
    a.add_argument("--seed", type=int)
    a.add_argument("--param", action="append", default=[], help="generation parameter KEY=VALUE (JSON values parsed)")
    a.add_argument("--params-json", help="JSON object of generation parameters")
    a.add_argument("--consent-record")
    a.add_argument("--note")
    a.add_argument("--replace", action="store_true")

    for name in ("show", "list", "verify"):
        p = sub.add_parser(name)
        p.add_argument("--registry", required=True)
        if name == "show":
            p.add_argument("--id", required=True)
        if name == "verify":
            p.add_argument("--id")
        p.add_argument("--json", action="store_true")

    p = sub.add_parser("approve", help="record a human approval bound to the current reference")
    p.add_argument("--registry", required=True)
    p.add_argument("--id", required=True)
    p.add_argument("--by", required=True)
    p.add_argument("--scope", required=True, help="what is approved, e.g. 'casting', 'episode 2 dialogue'")
    p.add_argument("--note")

    args = ap.parse_args(argv)
    try:
        if args.cmd == "add":
            params = {}
            if args.params_json:
                params.update(json.loads(Path(args.params_json).read_text()))
            params.update(dict(parse_param(x) for x in args.param))
            entry = add(args.registry, voice_id=args.id, role=args.role, origin=args.origin, engine=args.engine,
                        model_repo=args.model_repo, model_revision=args.model_revision, licence=args.licence,
                        reference=args.reference, transcript=read_text_arg(args.transcript, args.transcript_file),
                        design_prompt=read_text_arg(args.design_prompt, args.design_prompt_file), seed=args.seed,
                        params=params, consent_record=args.consent_record, note=args.note, replace=args.replace)
            print(f"registered {entry['id']} ({entry['reference']['sha256'][:12]})")
            return 0
        if args.cmd == "show":
            entry = load(args.registry)["voices"].get(args.id)
            if entry is None:
                raise RegistryError(f"unknown voice {args.id!r}")
            if args.json:
                print(json.dumps(entry, ensure_ascii=False, indent=2))
            else:
                print(summary_line(entry))
                print(f"  model      {entry['model']['repo']} @ {entry['model']['revision']}")
                print(f"  reference  {entry['reference']['path']}  sha256 {entry['reference']['sha256'][:16]}…")
                print(f"  transcript {entry['reference']['transcript']}")
                if entry.get("design_prompt"):
                    print(f"  prompt     {entry['design_prompt']}")
                if entry.get("seed") is not None:
                    print(f"  seed       {entry['seed']}")
                for k, v in entry.get("params", {}).items():
                    print(f"  param      {k} = {v}")
                for ap_ in entry.get("approvals", []):
                    stale = "" if ap_ in current_approvals(entry) else "  (older reference)"
                    print(f"  approval   {ap_['at']} {ap_['by']}: {ap_['scope']}{stale}")
                if entry.get("history"):
                    print(f"  history    {len(entry['history'])} superseded version(s)")
            return 0
        if args.cmd == "list":
            voices = load(args.registry)["voices"]
            if args.json:
                print(json.dumps([{"id": v["id"], "role": v["role"], "origin": v["origin"], "engine": v["engine"],
                                   "licence": v["licence"], "approved_scopes": [a["scope"] for a in current_approvals(v)]}
                                  for v in voices.values()], ensure_ascii=False, indent=2))
            else:
                for v in voices.values():
                    print(summary_line(v))
                if not voices:
                    print("no voices registered")
            return 0
        if args.cmd == "verify":
            results = verify(args.registry, args.id)
            if args.json:
                print(json.dumps(results, indent=2))
            else:
                for r in results:
                    print(f"{'OK  ' if r['ok'] else 'FAIL'} {r['id']}: {r.get('problem', 'reference present, hash matches')}")
            return 0 if all(r["ok"] for r in results) else 1
        if args.cmd == "approve":
            record, result = approve(args.registry, args.id, args.by, args.scope, args.note)
            if record is None:
                print(f"refused: reference for {args.id} {result['problem']} ({result['path']})", file=sys.stderr)
                return 1
            print(f"approved {args.id} for {args.scope!r} by {args.by} (reference {record['reference_sha256'][:12]})")
            return 0
    except (RegistryError, OSError, json.JSONDecodeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    sys.exit(main())
