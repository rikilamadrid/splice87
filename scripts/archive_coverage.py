#!/usr/bin/env python3
"""Archive coverage and rediscovery over the media catalogue (SPLICE 87).

How much of the director's original library the film has actually looked at, and where better material may still
be. It uses the catalogue's own tables (media_catalog.py: assets, visual, segments, moments, usage) and the
director's requirements ledger (intent.py, in editing/brief.json). It keeps no store of its own.

  archive_coverage.py record CATALOG --project ROOT (--plan PLAN.json | --production P.json [--sources DIR])
                             --version vNN        what this version uses, in the catalogue's usage table
  archive_coverage.py report CATALOG [--project ROOT] [--json]
  archive_coverage.py rediscover CATALOG --project ROOT [--want "words"] [--top 12] [--json]
  archive_coverage.py sound CATALOG --project ROOT (--plan PLAN.json | --production P.json [--sources DIR]) [--json]
                             what happened to the camera sound of every placed clip, against what analysis found in
                             it (speech from transcribe.py, laughter, voices and other events from sound analysis)

States, per asset and per range of seconds:
  library     every asset the catalogue enumerated (local or not)
  indexed     probed, and with visual notes, transcripts or labels
  explored    seconds covered by a visual note, a transcript segment, a moment or a use
  candidates  moments (editorial selects) not yet used
  used        ranges placed in the latest recorded version
  rejected    sources and ranges the director excluded (matched by size + SHA-256, never by name)
  unexplored  the seconds of each video nobody has looked at
  derived     stills, compositions and renders with recorded lineage (intent.py lineage, Motion Kit manifests)

Report honestly: an asset that is not local cannot be explored, and "explored" says someone looked, not that the
range is unsuitable. Rediscovery never deletes or moves anything and never reads media it was not asked about.
"""
import argparse
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import intent  # noqa: E402
import media_catalog as mc  # noqa: E402

EXPLORED_SQL = ("SELECT t0, t1 FROM visual WHERE asset_id=? UNION ALL SELECT t0, t1 FROM segments WHERE asset_id=? "
                "UNION ALL SELECT t_in, t_out FROM moments WHERE asset_id=? UNION ALL SELECT t_in, t_out FROM usage "
                "WHERE asset_id=?")


def merge(ranges):
    out = []
    for a, b in sorted((float(a), float(b)) for a, b in ranges if a is not None and b is not None and b > a):
        if out and a <= out[-1][1] + 1e-6:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def gaps(covered, duration, min_len=2.0):
    out, t = [], 0.0
    for a, b in covered:
        end = min(a, duration)
        if end - t >= min_len:
            out.append([t, end])
        t = max(t, b)
        if t >= duration:
            break
    if duration - t >= min_len:
        out.append([t, duration])
    return out


def overlaps(start, end, bounds):
    return any(a < end and start < b for a, b in bounds)


def available_spans(span, blocked, min_len=2.0):
    """Keep the useful parts of a gap on either side of blocked source ranges."""
    start, end = span
    available = []
    for a, b in merge(blocked):
        if b <= start or a >= end:
            continue
        if a - start >= min_len:
            available.append([start, a])
        start = b
    if end - start >= min_len:
        available.append([start, end])
    return available


def open_catalog(path):
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        sys.exit(f"no catalogue at {p} (media_catalog.py init)")
    con = mc.db(p)
    mc.ensure_columns(con, mc.EXTRA_COLS + (("sha256", "TEXT"),))
    return con


class Matcher:
    """Find the catalogue asset behind a file: by its local or source path, else by size + full SHA-256."""

    def __init__(self, con, hashes):
        self.con, self.hashes = con, hashes
        self.by_path = {}
        for aid, lp, sp in con.execute("SELECT id, local_path, source_path FROM assets"):
            for p in (lp, sp):
                if p:
                    try:
                        self.by_path[str(Path(p).resolve())] = aid
                    except OSError:
                        pass

    def by_identity(self, sha, size):
        """Hash current same-size files through the shared stat-keyed cache."""
        out = []
        for aid, path in self.con.execute("SELECT id, local_path FROM assets WHERE local_path IS NOT NULL"):
            try:
                if size is not None and Path(path).stat().st_size != size:
                    continue
            except OSError:
                continue
            ident = self.hashes.identity(path)
            if ident and ident["sha256"] == sha:
                self.con.execute("UPDATE assets SET sha256=? WHERE id=?", (ident["sha256"], aid))
                out.append(aid)
        return out

    def asset_for(self, path):
        try:
            hit = self.by_path.get(str(Path(path).resolve()))
        except OSError:
            hit = None
        if hit:
            return hit
        ident = self.hashes.identity(path)
        if not ident:
            return None
        found = self.by_identity(ident["sha256"], ident["size"])
        return found[0] if found else None


def rejected(con, root, matcher):
    """asset id -> [ranges or None for the whole source], from the director's active exclusions."""
    out = {}
    if not root:
        return out
    for it in intent.load_items(Path(root)):
        media = ((it.get("target") or {}).get("media") or {})
        if it["kind"] != "exclusion" or not media.get("sha256"):
            continue
        for aid in matcher.by_identity(media["sha256"].lower(), media.get("size")):
            out.setdefault(aid, []).append({"id": it["id"], "range": (it.get("target") or {}).get("range"),
                                            "text": it["text"]})
    return out


def cmd_record(a):
    con = open_catalog(a.catalog)
    root = Path(a.project).resolve()
    hashes = intent.Hashes(root)
    matcher = Matcher(con, hashes)
    if a.plan:
        uses = intent.uses_from_plan(json.loads(Path(a.plan).read_text()), Path(a.plan).resolve().parent, a.media_root)
        sequence = Path(a.plan).stem
    else:
        uses = intent.uses_from_production(json.loads(Path(a.production).read_text()),
                                           Path(a.sources or Path(a.production).parent).resolve())
        sequence = Path(a.production).stem
    con.execute("DELETE FROM usage WHERE sequence=? AND version=?", (sequence, a.version))
    matched, outside = 0, []
    for u in uses:
        aid = matcher.asset_for(u["path"]) if Path(u["path"]).exists() else None
        if not aid:
            outside.append(Path(u["path"]).name)
            continue
        con.execute("INSERT INTO usage(asset_id, sequence, version, t_in, t_out, rec_in) VALUES (?,?,?,?,?,?)",
                    (aid, sequence, a.version, u["range"][0], u["range"][1], u["timeline"][0]))
        matched += 1
    mc.log_run(con, "coverage.record", json.dumps({"sequence": sequence, "version": a.version, "matched": matched,
                                                   "outside": len(outside)}))
    con.commit()
    hashes.save()
    print(f"{a.version}: {matched} use(s) of catalogued media recorded"
          + (f"; {len(outside)} not from the catalogue (graphics, music, renders or uncatalogued files): "
             + ", ".join(sorted(set(outside))[:8]) if outside else ""))
    return 0


def latest_version(con):
    row = con.execute("SELECT version FROM usage GROUP BY version ORDER BY max(rowid) DESC LIMIT 1").fetchone()
    return row[0] if row else None


def coverage(con, root=None):
    hashes = intent.Hashes(Path(root)) if root else None
    matcher = Matcher(con, hashes) if hashes else None
    rej = rejected(con, root, matcher) if matcher else {}
    version = latest_version(con)
    q = lambda s, *p: con.execute(s, p).fetchall()
    library = q("SELECT kind, count(*), round(coalesce(sum(duration), 0) / 60, 1) FROM assets GROUP BY kind")
    local = q("SELECT count(*) FROM assets WHERE fetch_state='done' OR (local_path IS NOT NULL AND local_path!='')")[0][0]
    indexed = q("SELECT count(*) FROM assets WHERE probe_state='done' AND (EXISTS(SELECT 1 FROM visual v WHERE "
                "v.asset_id=assets.id) OR EXISTS(SELECT 1 FROM segments s WHERE s.asset_id=assets.id) OR "
                "(labels IS NOT NULL AND labels!=''))")[0][0]
    used_ids = {r[0] for r in q("SELECT DISTINCT asset_id FROM usage WHERE version=?", version)} if version else set()
    used_ranges = {}
    for aid, t0, t1 in q("SELECT asset_id, t_in, t_out FROM usage"):
        used_ranges.setdefault(aid, []).append((t0, t1))
    used_ranges = {aid: merge(bounds) for aid, bounds in used_ranges.items()}
    cand = q("SELECT asset_id, t_in, t_out, tier, title FROM moments WHERE t_out > t_in")
    per_asset, total, explored = [], 0.0, 0.0
    derived_files = {}
    lineage = intent.harvest_lineage(Path(root), hashes, derived_files) if hashes else {}
    sizes = {size for size in derived_files.values() if size is not None}
    missing_legacy_size = False
    for path, size in derived_files.items():
        if size is None:
            try:
                sizes.add(path.stat().st_size)
            except OSError:
                missing_legacy_size = True
    for aid, dur, name, path, digest, eligible in q(
            "SELECT id, duration, original_filename, local_path, sha256, "
            "(privacy='ok' AND coalesce(in_window,1)=1 AND excluded IS NULL) FROM assets WHERE kind='video'"):
        cov = merge(q(EXPLORED_SQL, aid, aid, aid, aid))
        seen = sum(b - a for a, b in cov)
        if dur:
            total += dur
            explored += min(seen, dur)
        local_file = Path(path).resolve() if path else None
        try:
            size = local_file.stat().st_size if local_file and local_file.is_file() else None
        except OSError:
            size = None
        local = size is not None
        derived = bool(local_file in derived_files or (path and intent.looks_derived(path)))
        if not derived and local and hashes and (size in sizes or digest in lineage):
            identity = hashes.identity(local_file)
            derived = bool(identity and identity["sha256"] in lineage)
        per_asset.append({"id": aid, "name": name, "duration": dur, "local": local,
                          "derived": derived, "eligible": bool(eligible), "previous_use_ranges": used_ranges.get(aid, []),
                          "explored_s": round(min(seen, dur or seen), 1),
                          "unexplored": gaps(cov, dur) if dur else [], "used": aid in used_ids,
                          "rejected": rej.get(aid, [])})
    if hashes:
        hashes.save()
    con.commit()
    originals = {row["id"] for row in per_asset if row["eligible"] and row["local"] and not row["derived"]}
    unused_candidates = [c for c in cand if c[0] in originals and not overlaps(c[1], c[2], used_ranges.get(c[0], []))
                         and not any(r["range"] is None or overlaps(c[1], c[2], [r["range"]])
                                     for r in rej.get(c[0], []))]
    return {
        "library": [{"kind": k, "assets": n, "minutes": m} for k, n, m in library],
        "local": local,
        "indexed": indexed,
        "video_minutes": round(total / 60, 1),
        "explored_minutes": round(explored / 60, 1),
        "explored_share": round(explored / total, 3) if total else None,
        "candidates": len(cand), "candidates_unused": len(unused_candidates),
        "used_version": version, "used_assets": len(used_ids),
        "rejected_assets": len(rej), "derived_with_lineage": len(lineage),
        "never_explored": [x["name"] for x in per_asset if x["explored_s"] == 0 and x["id"] in originals][:20],
        "not_local": sum(1 for x in per_asset if not x["local"]),
        "assets": per_asset,
        "limits": ["explored means someone or something looked at those seconds, not that they are unsuitable",
                   "assets that are not local cannot be explored until fetched (media_catalog.py fetch)",
                   "rejections are matched by size + SHA-256 only for local copies; others are unknown"]
        + ([] if root else ["no --project: the director's rejections and derived lineage are not included"])
        + (["some moved derivatives may remain unknown because a legacy lineage entry has no available size"]
           if missing_legacy_size else []),
    }


def cmd_report(a):
    con = open_catalog(a.catalog)
    rep = coverage(con, a.project)
    if a.json:
        print(json.dumps({k: v for k, v in rep.items() if k != "assets" or a.assets}, indent=1, ensure_ascii=False))
        return 0
    lib = ", ".join(f"{x['assets']} {x['kind']}" for x in rep["library"]) or "empty"
    print(f"library: {lib} ({rep['video_minutes']} video minutes); local {rep['local']}; indexed {rep['indexed']}")
    share = f"{rep['explored_share']:.0%}" if rep["explored_share"] is not None else "n/a"
    print(f"explored: {rep['explored_minutes']} of {rep['video_minutes']} video minutes ({share}); "
          f"{len(rep['never_explored'])} local video(s) never looked at; {rep['not_local']} not local")
    print(f"candidates: {rep['candidates']} moment(s), {rep['candidates_unused']} unused and not rejected")
    print(f"used in {rep['used_version'] or 'no recorded version'}: {rep['used_assets']} asset(s); "
          f"rejected by the director: {rep['rejected_assets']}; derived with lineage: {rep['derived_with_lineage']}")
    for lim in rep["limits"]:
        print(f"  limit: {lim}")
    return 0


def _words(text):
    return [w for w in "".join(c.lower() if c.isalnum() else " " for c in text or "").split() if len(w) > 2]


def cmd_rediscover(a):
    """Prioritize unexplored original ranges and offer unused selects separately."""
    con = open_catalog(a.catalog)
    rep = coverage(con, a.project)
    words = _words(a.want)
    rej = {x["id"]: x["rejected"] for x in rep["assets"] if x["rejected"]}
    originals = {x["id"]: x for x in rep["assets"] if x["eligible"] and x["local"] and not x["derived"]}

    def used(aid, start, end):
        return overlaps(start, end, originals[aid]["previous_use_ranges"])

    def blocked(aid, t0, t1):
        for r in rej.get(aid, []):
            rng = r["range"]
            if not rng or (t0 < rng[1] and rng[0] < t1):
                return r["id"]
        return None

    def score(*texts):
        hay = " ".join(t or "" for t in texts).lower()
        return sum(1 for w in words if w in hay) if words else 0

    tier_rank = {"A": 3, "B": 2, "C": 1}
    found, skipped = [], []
    for aid, t0, t1, tier, title, why, cats in con.execute(
            "SELECT asset_id, t_in, t_out, tier, title, why, categories FROM moments WHERE t_out > t_in"):
        if aid not in originals:
            continue
        notes = " ".join(n for (n,) in con.execute(
            "SELECT note FROM visual WHERE asset_id=? AND t1>? AND t0<?", (aid, t0, t1)) if n)
        speech = " ".join(t for (t,) in con.execute(
            "SELECT text FROM segments WHERE asset_id=? AND t1>? AND t0<?", (aid, t0, t1)) if t)
        s = score(title, why, cats, notes, speech)
        if words and not s:
            continue
        hit = blocked(aid, t0, t1)
        if hit:
            skipped.append({"asset": aid, "range": [t0, t1], "excluded_by": hit})
            continue
        already_used = used(aid, t0, t1)
        found.append({"kind": "candidate", "asset": aid, "range": [t0, t1], "title": title, "tier": tier,
                      "used": already_used, "match": s,
                      "why": "an editorial select" + (" used in an earlier cut" if already_used else " not yet used")})
    if words:
        for aid, t0, t1, note in con.execute("SELECT asset_id, t0, t1, note FROM visual WHERE t1 > t0"):
            if aid in originals and score(note) and not blocked(aid, t0, t1) and not any(
                    f["asset"] == aid and f["range"][0] < t1 and t0 < f["range"][1] for f in found):
                found.append({"kind": "noted", "asset": aid, "range": [t0, t1], "title": (note or "")[:80],
                              "tier": None, "used": used(aid, t0, t1), "match": score(note),
                              "why": "a visual note matches, never selected"})
    unexplored = []
    for x in originals.values():
        rejections = [r["range"] for r in rej.get(x["id"], [])]
        if None in rejections:
            continue
        for gap in x["unexplored"]:
            for span in available_spans(gap, rejections):
                unexplored.append({"kind": "unexplored", "asset": x["id"], "name": x["name"], "range": span,
                                   "why": "no analysis or prior cut covers these seconds"})
    unexplored.sort(key=lambda u: u["range"][1] - u["range"][0], reverse=True)
    found.sort(key=lambda f: (f["used"], -f["match"], -tier_rank.get(f["tier"] or "", 0)))
    out = {"want": a.want, "candidates": found[:a.top], "unexplored": unexplored[:a.top], "skipped_rejected": skipped,
           "coverage": {k: rep[k] for k in ("explored_minutes", "video_minutes", "explored_share", "not_local")},
           "limits": rep["limits"],
           "next": (["inspect the listed unexplored original ranges first and record observations in the catalogue"]
                    if unexplored else ["no unexplored local original ranges match the coverage and exclusion rules"])
                   + ["review unused candidates and notes separately",
                      "record what the director selects or excludes and record the next version with archive_coverage.py record"]}

    mc.log_run(con, "coverage.rediscover", json.dumps({"want": a.want, "found": len(found), "unexplored": len(unexplored)}))
    con.commit()
    if a.json:
        print(json.dumps(out, indent=1, ensure_ascii=False))
        return 0
    print(f"rediscover {a.want!r}: {len(found)} candidate(s), {len(unexplored)} unexplored stretch(es), "
          f"{len(skipped)} rejected range(s) left out")
    for u in out["unexplored"]:
        print(f"  unexplored {u['name'] or u['asset']} {u['range'][0]}-{u['range'][1]} s")
    for f in out["candidates"]:
        print(f"  {f['kind']:10} {f['asset']} {f['range'][0]}-{f['range'][1]} s  {f['title'] or ''}  ({f['why']})")
    for n in out["next"]:
        print(f"  next: {n}")
    return 0


MEANINGFUL = ("speech", "laugh", "giggl", "chuckl", "singing", "song", "shout", "cheer", "applause", "child", "baby",
              "conversation", "whisper", "crying", "scream", "speak", "voice", "dog", "bird", "wave", "ocean",
              "water", "bell", "engine", "music")


def cmd_sound(a):
    """Per placed clip: the source_audio decision against the meaningful sound analysis found in the used range.

    Silence by default is not a decision: meaningful camera sound that is muted without a recorded reason fails
    (exit 2). Nothing here listens: detections come from transcripts and sound-event analysis with confidences,
    and a range nobody analysed is reported as unknown, never as quiet. Nothing is generated or replaced."""
    con = open_catalog(a.catalog)
    root = Path(a.project).resolve()
    hashes = intent.Hashes(root)
    matcher = Matcher(con, hashes)
    if a.plan:
        doc = json.loads(Path(a.plan).read_text())
        uses = intent.uses_from_plan(doc, Path(a.plan).resolve().parent, a.media_root)
        decisions = {}
        for it in doc.get("video", []) + doc.get("audio", []):
            decisions[it.get("id") or it.get("src")] = it.get("source_audio")
    else:
        doc = json.loads(Path(a.production).read_text())
        uses = intent.uses_from_production(doc, Path(a.sources or Path(a.production).parent).resolve())
        decisions = {("default", c.get("id")): c for c in doc.get("clips", [])}
        for name, var in (doc.get("variants") or {}).items():
            for c in (var or {}).get("clips", []) or []:
                decisions[(name, c.get("id"))] = c
    rows, failures = [], []
    for u in uses:
        if u["lane"] not in ("video", "clips") or u.get("kind") in ("image", "photo", "still"):
            continue
        aid = matcher.asset_for(u["path"]) if Path(u["path"]).exists() else None
        if a.plan:
            raw = decisions.get(u["item"])
            use = intent._audio_use(raw)
            reason = raw.get("reason") if isinstance(raw, dict) else None
            heard = use in ("included", "ducked") if use else None
        else:
            el = decisions.get((u.get("variant") or "default", u["item"])) or decisions.get(("default", u["item"])) or {}
            sa = el.get("source_audio") if isinstance(el.get("source_audio"), dict) else {}
            use, reason = sa.get("use"), sa.get("reason")
            heard = bool(u.get("heard"))                  # production_model.clip_sound, as every backend plays it
            use = use or ("included" if heard else "suppressed")
        found, analysed = [], False
        if aid:
            t0, t1 = u["range"]
            analysed = bool(con.execute("SELECT 1 FROM assets WHERE id=? AND (transcribe_state='done' OR EXISTS("
                                        "SELECT 1 FROM segments WHERE asset_id=? AND kind='sound'))",
                                        (aid, aid)).fetchone())
            for kind, text, conf in con.execute(
                    "SELECT kind, text, conf FROM segments WHERE asset_id=? AND t1>=? AND t0<=?", (aid, t0, t1)):
                label = "speech" if kind == "speech" else (text or "")
                if (kind == "speech" and (text or "").strip()) or any(m in label.lower() for m in MEANINGFUL):
                    if conf is None or conf >= a.min_conf:
                        found.append({"label": label if kind != "speech" else "speech: " + (text or "")[:60],
                                      "confidence": conf})
        row = {"item": u["item"], "asset": aid, "timeline": u["timeline"], "range": u["range"], "use": use,
               "reason": reason, "detected": found[:6], "analysed": analysed}
        if use is None:
            row["status"] = "undecided" if found else ("unknown" if not analysed else "no-decision")
            if found:
                failures.append(f"{u['item']}: meaningful camera sound ({found[0]['label']}) with no source_audio decision")
        elif not heard and found and not (reason or "").strip():
            row["status"] = "silenced-without-reason"
            failures.append(f"{u['item']}: {use} although analysis found {found[0]['label']}, and no reason is recorded")
        elif not heard:
            row["status"] = "silenced" + ("" if found else (" (nothing meaningful detected)" if analysed else
                                                            " (never analysed)"))
        else:
            row["status"] = "heard" if analysed else "heard (never analysed)"
        rows.append(row)
    hashes.save()
    con.commit()
    out = {"clips": rows, "failures": failures,
           "summary": {s: sum(1 for r in rows if r["status"].split(" ")[0] == s) for s in
                       ("heard", "silenced", "silenced-without-reason", "undecided", "unknown", "no-decision")},
           "limits": ["detections are automated analysis with confidences; nobody has listened",
                      "a range that was never transcribed or sound-analysed is unknown, not quiet",
                      "media outside the catalogue (graphics, music, renders) is not audited"]}
    if a.json:
        print(json.dumps(out, indent=1, ensure_ascii=False))
    else:
        print("camera sound: " + ", ".join(f"{n} {k}" for k, n in out["summary"].items() if n))
        for r in rows:
            det = "; ".join(d["label"] for d in r["detected"][:2])
            print(f"  {r['item']} {r['timeline'][0]:.1f}-{r['timeline'][1]:.1f} s: {r['status']}"
                  + (f" ({r['use']}: {r['reason']})" if r["reason"] else "") + (f" [found {det}]" if det else ""))
        for f in failures:
            print(f"FAIL: {f}")
        for lim in out["limits"]:
            print(f"  limit: {lim}")
    return 2 if failures else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("record")
    s.add_argument("catalog")
    s.add_argument("--project", required=True)
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--plan")
    g.add_argument("--production")
    s.add_argument("--sources")
    s.add_argument("--media-root")
    s.add_argument("--version", required=True)
    s = sub.add_parser("report")
    s.add_argument("catalog")
    s.add_argument("--project")
    s.add_argument("--json", action="store_true")
    s.add_argument("--assets", action="store_true", help="with --json: every asset's explored and unexplored ranges")
    s = sub.add_parser("rediscover")
    s.add_argument("catalog")
    s.add_argument("--project", required=True)
    s.add_argument("--want", default="")
    s.add_argument("--top", type=int, default=12)
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("sound")
    s.add_argument("catalog")
    s.add_argument("--project", required=True)
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--plan")
    g.add_argument("--production")
    s.add_argument("--sources")
    s.add_argument("--media-root")
    s.add_argument("--min-conf", type=float, default=0.4)
    s.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        return {"record": cmd_record, "report": cmd_report, "rediscover": cmd_rediscover, "sound": cmd_sound}[a.cmd](a)
    except sqlite3.Error as e:
        sys.exit(f"catalogue error: {e}")


if __name__ == "__main__":
    sys.exit(main())
