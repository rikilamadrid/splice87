#!/usr/bin/env python3
"""Temporal subject-identity verification and subject-relevance QA (SPLICE87 skill). Standard library.

A film about one person must show that person in the windows it actually uses. A clip judged from one poster
frame can show someone else (a sibling, a friend) in the seconds the cut uses. This script judges identity per
USED WINDOW from attribute evidence, keeps the director's corrections authoritative, and checks a whole cut.

Evidence is ATTRIBUTES, not recognition: per face crop, child/adult, boy/girl, age estimate, glasses (from
vlm_client.py attrs or any other local source). Each answer is compared with a role profile (protagonist,
sibling) and labelled P, S, adult or unclear. Identity recognition by a VLM and generic image embeddings were
both measured as unreliable in production; do not feed this script "is this X?" answers.

Window verdicts:  P-strong  two or more protagonist matches, no sibling
                  P-likely  one weaker protagonist match, no sibling
                  P+S       protagonist and sibling together
                  S-only    sibling without the protagonist           (fails subject QA)
                  adults    only adults                               (fails subject QA unless the shot allows it)
                  no-face / unclear  nothing decisive: unverified; use sparingly
Director corrections are applied last and are never overwritten by rules: `correct` appends to a log, a
protected entry can only be replaced with --supersede, and every verdict says whether it came from rules or
from the director.

Usage:
  subject_qa.py verdicts ATTRS.jsonl --profile PROFILE.json [--corrections CORR.jsonl] [--json OUT.json]
  subject_qa.py qa PLAN.json ATTRS.jsonl --profile PROFILE.json [--corrections CORR.jsonl]
                [--max-unverified 0.25] [--json OUT.json]
  subject_qa.py correct CORR.jsonl --clip ID [--window T0 T1] --verdict VERDICT [--by director] [--note TEXT]
                [--supersede]

PROFILE.json (roles only, never names): {"protagonist": {"person": "child", "sex": "boy", "age": [6, 8],
"glasses": "yes"}, "sibling": {"person": "child", "sex": "girl", "age": [3, 5]}}
ATTRS lines: {"clip", "t", "window": [t0, t1], "r": {"person", "sex", "age", "glasses", ...}}
PLAN shots may carry "subject": "protagonist" (default), "any" (not checked) or "adults-ok".
qa exits 1 when a shot meant for the protagonist is S-only or adults-only.
"""
import argparse, datetime, json, os, sys

VERDICTS = ('P-strong', 'P-likely', 'P+S', 'S-only', 'adults', 'no-face', 'unclear')
UNSURE = {'', 'unsure', 'unclear', 'unknown', None}


def role_score(r, prof):
    """+1 per attribute that matches the role, -1 per attribute that contradicts it."""
    s = 0
    for k, want in prof.items():
        got = r.get(k)
        if got in UNSURE:
            continue
        if k == 'age':
            try:
                age = float(got)
            except (TypeError, ValueError):
                continue
            lo, hi = (want, want) if isinstance(want, (int, float)) else want
            s += 1 if lo - 1 <= age <= hi + 1 else (-1 if age < lo - 2 or age > hi + 2 else 0)
        else:
            s += 1 if str(got).lower() == str(want).lower() else -1
    return s


def label(r, profile):
    if not r or 'error' in r:
        return None
    if str(r.get('person', '')).lower() == 'adult':
        return 'adult'
    p = role_score(r, profile.get('protagonist', {}))
    s = role_score(r, profile.get('sibling', {})) if profile.get('sibling') else 0
    # only attributes that tell the roles apart count: "child" alone fits both children
    if p >= 2 and p - s >= 2:
        return 'P'
    if s >= 2 and s - p >= 2:
        return 'S'
    if p >= 1 and p - s >= 1:
        return 'P?'
    return 'unclear'


def verdict(labels):
    labels = [x for x in labels if x]
    if not labels:
        return 'no-face'
    strong, weak = labels.count('P'), labels.count('P?')
    sib, adults = labels.count('S'), labels.count('adult')
    if strong + weak and sib:
        return 'P+S'
    if strong >= 2 or (strong and weak):
        return 'P-strong'
    if strong + weak:
        return 'P-likely'
    if sib:
        return 'S-only'
    if adults:
        return 'adults'
    return 'unclear'


def load_jsonl(path):
    out = []
    if path and os.path.exists(path):
        for line in open(path):
            if line.strip():
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    return out


def overlaps(win, a, b):
    return win is None or (win[0] < b and win[1] > a)


def correction_for(corr, clip, a, b):
    hit = [c for c in corr if c['clip'] == clip and overlaps(c.get('window'), a, b)]
    return hit[-1] if hit else None


def apply(clip, a, b, rows, profile, corr):
    labels = [label(x.get('r'), profile) for x in rows]
    v = verdict(labels)
    rec = {'clip': clip, 'window': [a, b], 'verdict': v, 'source': 'rules', 'faces': len([x for x in labels if x]),
           'labels': {k: labels.count(k) for k in ('P', 'P?', 'S', 'adult', 'unclear') if labels.count(k)}}
    c = correction_for(corr, clip, a, b)
    if c:
        rec.update({'verdict': c['verdict'], 'source': 'director', 'rules_said': v})
    return rec


def cmd_verdicts(a):
    profile = json.load(open(a.profile))
    corr = load_jsonl(a.corrections)
    groups = {}
    for x in load_jsonl(a.attrs):
        w = tuple(x.get('window') or (x['t'], x['t']))
        groups.setdefault((x['clip'], w), []).append(x)
    res = [apply(c, w[0], w[1], rows, profile, corr) for (c, w), rows in sorted(groups.items())]
    for r in res:
        print(f"{r['verdict']:9} {r['clip']} {r['window'][0]:.2f}-{r['window'][1]:.2f} ({r['source']}, {r['faces']} faces)")
    if a.json:
        json.dump(res, open(a.json, 'w'), indent=1)
    return 0


def cmd_qa(a):
    profile = json.load(open(a.profile))
    corr = load_jsonl(a.corrections)
    attrs = load_jsonl(a.attrs)
    plan = json.load(open(a.plan))
    rows, fails, unverified = [], [], []
    for i, s in enumerate(plan['shots'], 1):
        want = s.get('subject', 'protagonist')
        if want == 'any':
            continue
        clip = s.get('clip', s.get('code'))
        mine = [x for x in attrs if x['clip'] == clip and s['src_in'] - 0.2 <= x['t'] <= s['src_out'] + 0.2]
        r = apply(clip, s['src_in'], s['src_out'], mine, profile, corr)
        r.update({'shot': i, 'rec_in': s['rec_in']})
        rows.append(r)
        if r['verdict'] == 'S-only' or (r['verdict'] == 'adults' and want != 'adults-ok'):
            fails.append(r)
        elif r['verdict'] in ('no-face', 'unclear'):
            unverified.append(r)
    counts = {v: sum(1 for r in rows if r['verdict'] == v) for v in VERDICTS}
    share = len(unverified) / len(rows) if rows else 0.0
    print(f"{len(rows)} shots checked · " + ' · '.join(f'{k} {v}' for k, v in counts.items() if v))
    for r in fails:
        print(f"  FAIL  shot {r['shot']} at {r['rec_in']:.2f}s: {r['clip']} {r['window'][0]:.2f}-{r['window'][1]:.2f} "
              f"is {r['verdict']} ({r['source']})")
    if share > a.max_unverified:
        print(f"  WARN  {len(unverified)} shots ({share:.0%}) have no verifying face: use such shots sparingly")
    if a.json:
        json.dump({'counts': counts, 'unverified_share': round(share, 3), 'shots': rows}, open(a.json, 'w'), indent=1)
    return 1 if fails else 0


def cmd_correct(a):
    corr = load_jsonl(a.corrections)
    win = a.window
    prev = correction_for(corr, a.clip, *(win or (float('-inf'), float('inf'))))
    if prev and prev.get('protected') and not a.supersede:
        print(f"REFUSED: {a.clip} already has a protected correction ({prev['verdict']} by {prev.get('by')}); "
              f"pass --supersede only on the director's word")
        return 2
    rec = {'clip': a.clip, 'window': win, 'verdict': a.verdict, 'by': a.by, 'protected': True,
           'at': datetime.datetime.now().isoformat(timespec='seconds'), 'note': a.note or ''}
    if prev:
        rec['supersedes'] = prev['verdict']
    os.makedirs(os.path.dirname(os.path.abspath(a.corrections)), exist_ok=True)
    with open(a.corrections, 'a') as fh:
        fh.write(json.dumps(rec) + '\n')
    print(f"recorded: {a.clip} {win or 'whole clip'} -> {a.verdict} ({a.by})")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('verdicts'); p.add_argument('attrs'); p.add_argument('--profile', required=True)
    p.add_argument('--corrections'); p.add_argument('--json')
    p = sub.add_parser('qa'); p.add_argument('plan'); p.add_argument('attrs'); p.add_argument('--profile', required=True)
    p.add_argument('--corrections'); p.add_argument('--max-unverified', type=float, default=0.25); p.add_argument('--json')
    p = sub.add_parser('correct'); p.add_argument('corrections'); p.add_argument('--clip', required=True)
    p.add_argument('--window', type=float, nargs=2, metavar=('T0', 'T1'))
    p.add_argument('--verdict', required=True, choices=VERDICTS); p.add_argument('--by', default='director')
    p.add_argument('--note'); p.add_argument('--supersede', action='store_true')
    a = ap.parse_args()
    return {'verdicts': cmd_verdicts, 'qa': cmd_qa, 'correct': cmd_correct}[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())
