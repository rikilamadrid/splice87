#!/usr/bin/env python3
"""Persistent editorial boundaries for a catalogue (SPLICE87).

Reads a production config (subject, recording window, event exclusions, subject roles, role weights;
example: assets/templates/production-config.example.json, kept private in the project) and applies it
to every asset, so incremental ingestion always respects it.

  boundaries.py apply    CATALOG CONFIG                     window + exclusions + subject roles + priority
  boundaries.py coverage CATALOG CONFIG [--md OUT.md]       month-by-month coverage report
  boundaries.py set-role CATALOG CODE_OR_ID ROLE --basis TEXT   manual or deep-review decision

Columns added to `assets`: in_window (1/0), excluded (reason or NULL), subject_role, role_basis.
- Window: the capture date in the capture's local time (the first 10 characters of `created`) must lie
  within window.start..window.end, inclusive. No window means everything is in.
- Exclusions: each lists asset codes (and/or ids) with a reason and a status; an excluded asset keeps its
  record and analysis, but drops out of sheets, deep review and priorities.
- Role rules derive a role from the poster-triage note (the subject field and `others`) only where
  role_basis is NULL or 'rule:*'. A decision recorded with set-role (any other basis) is never overwritten.
  Rule roles: primary, interaction, uncertain, context, unrelated, and subject.not_subject_role (default
  "not_subject") when a named not-subject person is the focus.
- Priority (only for triaged assets) = triage weights (see triage_merge.py) + role_weights[role];
  -9 outside the window or excluded.
"""
import argparse, collections, json, sqlite3, sys
from pathlib import Path

COLS = (("in_window", "INTEGER"), ("excluded", "TEXT"), ("subject_role", "TEXT"), ("role_basis", "TEXT"),
        ("code", "TEXT"), ("triage", "TEXT"), ("priority", "REAL"), ("meta", "TEXT"))
FETCH_W = {"must": 4.0, "should": 2.5, "maybe": 1.0, "no": 0.0}
COMPANION_WORDS = ("mum", "mother", "dad", "father", "friend", "cousin", "grand", "kids", "man", "woman")
RELEVANT_ROLES = ("primary", "interaction", "present", "heard")


def ensure(con):
    have = {r[1] for r in con.execute("PRAGMA table_info(assets)")}
    if not have:
        sys.exit("no `assets` table: create the catalogue with media_catalog.py first")
    for c, t in COLS:
        if c not in have: con.execute(f"ALTER TABLE assets ADD COLUMN {c} {t}")


class Rules:
    def __init__(self, cfg):
        subj = cfg.get("subject", {})
        self.key = subj.get("key", "subject")
        self.name = subj.get("name") or self.key
        self.not_subject = [n["name"] for n in subj.get("not_subject", []) if n.get("name")]
        self.ns_role = subj.get("not_subject_role", "not_subject")
        rr = cfg.get("role_rules", {})
        words = rr.get("companion_words", COMPANION_WORDS)
        self.companions = [w.lower() for w in words] + [n.lower() for n in self.not_subject]
        self.weights = cfg.get("role_weights", {})
        self.relevant = set(cfg.get("coverage", {}).get("relevant_roles", RELEVANT_ROLES))

    def role(self, tri):
        s = (tri.get(self.key) or "unclear").lower()
        others = " ".join(tri.get("others") or []).lower()
        cats = set(tri.get("categories") or []); fetch = tri.get("fetch")
        ns = any(n.lower() in others for n in self.not_subject)
        if s in ("yes", "likely"):
            if others and any(w in others for w in self.companions):
                return "interaction" if s == "yes" else "uncertain" if not ns else "interaction"
            return "primary" if s == "yes" else "uncertain"
        if s == "no":
            if ns: return self.ns_role
            if fetch in ("must", "should") or cats & {"broll", "beautiful", "travel", "everyday"}: return "context"
            return "unrelated"
        return "uncertain"


def apply(con, cfg):
    ensure(con)
    rules = Rules(cfg)
    win = cfg.get("window") or {}
    w0, w1 = win.get("start", "0000-00-00"), win.get("end", "9999-99-99")
    excl = {}
    for e in cfg.get("exclusions", []):
        for c in e.get("codes", []) + e.get("ids", []):
            excl[c] = f'{e["id"]}: {e["reason"]} [{e.get("status", "")}]'
    stats = collections.Counter()
    for aid, code, created, tri, basis, fav, meta in con.execute(
            "SELECT id, code, created, triage, role_basis, favorite, meta FROM assets").fetchall():
        local_date = (created or "")[:10]           # ISO with offset: the prefix is the local capture date
        inw = int(w0 <= local_date <= w1)
        ex = excl.get(code) or excl.get(aid)
        upd = dict(in_window=inw, excluded=ex)
        t = json.loads(tri) if tri else None
        if t is not None and (basis is None or basis.startswith("rule:")):
            upd["subject_role"] = rules.role(t); upd["role_basis"] = "rule:poster-triage"
        role = upd.get("subject_role") or con.execute("SELECT subject_role FROM assets WHERE id=?", (aid,)).fetchone()[0]
        if t is not None:
            m = json.loads(meta or "{}"); sounds = set(m.get("search", {}).get("sounds") or []); dur = m.get("duration") or 0
            pr = (FETCH_W.get(t.get("fetch"), 0) + float(t.get("potential") or 0) * 0.6 + rules.weights.get(role, 0) +
                  (0.8 if "Speech" in sounds else 0) + (0.8 if "Laughter" in sounds else 0) + (0.5 if dur >= 8 else 0) + (0.7 if fav else 0))
            if not inw or ex: pr = -9
            upd["priority"] = round(pr, 2)
        con.execute("UPDATE assets SET " + ",".join(f"{k}=?" for k in upd) + " WHERE id=?", list(upd.values()) + [aid])
        stats["in_window" if inw else "out_of_window"] += 1; stats["excluded"] += bool(ex)
        if role: stats["role:" + role] += 1
    con.commit(); print(json.dumps(stats, ensure_ascii=False))


def coverage(con, cfg, md):
    ensure(con)
    rules = Rules(cfg)
    rows = con.execute("""SELECT substr(created,1,7) m, kind, in_window, excluded, subject_role, fetch_state, transcribe_state,
        visual_state, select_tier, coalesce(json_extract(meta,'$.duration'), duration), id FROM assets""").fetchall()
    moments = collections.defaultdict(collections.Counter)
    for m, tier in con.execute("SELECT substr(a.created,1,7), mo.tier FROM moments mo JOIN assets a ON a.id=mo.asset_id"):
        moments[m][tier] += 1
    dlg = collections.Counter(r[0] for r in con.execute(
        "SELECT substr(a.created,1,7) FROM moments mo JOIN assets a ON a.id=mo.asset_id "
        "WHERE coalesce(mo.dialogue,'')!='' AND mo.tier IN ('essential','strong')"))
    by = collections.defaultdict(collections.Counter)
    for m, kind, inw, ex, role, fs, ts, vs, tier, dur, aid in rows:
        if not inw: continue
        b = by[m]
        b["photos" if kind == "photo" else "videos"] += 1
        if kind != "video": continue
        if ex: b["excluded"] += 1; continue
        b["video_min"] += (dur or 0) / 60
        if role in rules.relevant: b["relevant"] += 1
        if role == "uncertain": b["uncertain"] += 1
        if role == rules.ns_role: b["not_subject"] += 1
        if fs == "done": b["fetched"] += 1
        if ts == "done": b["transcribed"] += 1
        if vs == "done": b["deep"] += 1
    ns_label = ("/".join(rules.not_subject) + "-focus") if rules.not_subject else rules.ns_role
    hdr = (f"| Month | Videos | Min | Photos | Excl. | {rules.name}-relevant | Uncertain | {ns_label} | Fetched | "
           "Transcribed | Deep-reviewed | Essential | Strong | Dialogue selects |")
    lines = [hdr, "|" + "---|" * 14]
    for m in sorted(by):
        b = by[m]; mo = moments[m]
        lines.append(f"| {m} | {b['videos']} | {b['video_min']:.0f} | {b['photos']} | {b['excluded']} | {b['relevant']} | "
                     f"{b['uncertain']} | {b['not_subject']} | {b['fetched']} | {b['transcribed']} | {b['deep']} | "
                     f"{mo['essential']} | {mo['strong']} | {dlg[m]} |")
    out = "\n".join(lines)
    win = cfg.get("window") or {}
    if md:
        Path(md).write_text(f"# Coverage by month\n\nWindow {win.get('start', 'open')} → {win.get('end', 'open')} "
                            "(capture date, local time). Excluded = event exclusions from the production config.\n\n" + out + "\n")
    print(out)


def set_role(con, a):
    ensure(con)
    n = con.execute("UPDATE assets SET subject_role=?, role_basis=? WHERE code=? OR id=?",
                    (a.role, a.basis, a.code, a.code)).rowcount
    con.commit(); print(json.dumps(dict(updated=n)))
    if not n:
        sys.exit(f"no asset with code or id {a.code!r}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("apply"); p.add_argument("catalog"); p.add_argument("config")
    p = sp.add_parser("coverage"); p.add_argument("catalog"); p.add_argument("config"); p.add_argument("--md")
    p = sp.add_parser("set-role"); p.add_argument("catalog"); p.add_argument("code"); p.add_argument("role")
    p.add_argument("--basis", required=True, help="who decided and on what evidence, e.g. 'director 2031-05-02'")
    a = ap.parse_args(); con = sqlite3.connect(a.catalog, timeout=60)
    if a.cmd == "set-role":
        if a.basis.startswith("rule:"):
            sys.exit("--basis must not start with 'rule:' (that prefix marks decisions the rules may overwrite)")
        return set_role(con, a)
    cfg = json.loads(Path(a.config).read_text())
    if a.cmd == "apply": apply(con, cfg)
    else: coverage(con, cfg, a.md)


if __name__ == "__main__":
    main()
