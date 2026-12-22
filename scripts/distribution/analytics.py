"""Readings of published posts at 24 hours, 72 hours and 7 days, and the weekly growth report.

A figure is an observation. A difference between groups is offered only as a hypothesis, only when each side has at least three
posts read at the same age on the same platform, and always with its sample size. What a platform does not report is written
as not reported. Platforms count differently, so figures are never added or compared across them.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from statistics import median

from . import content, core, ledger
from .adapters import adapter
from .core import Stop, clean, instant, iso

WINDOWS = (("24h", 24), ("72h", 72), ("7d", 168))
SOURCE, MIN_GROUP = "Checkpoint", 3
KEYS = {"youtube": {"hold": ("averageViewPercentage", "Average viewed %"), "gain": ("subscribersGained", "Subscribers gained")},
        "instagram": {"hold": ("watched_pct", "Average watched %*"), "gain": ("saved", "Saves")}}
AUDIENCE = {"youtube": ("subscribers", "Subscribers"), "instagram": ("followers", "Followers")}


def checkpoints(brand, book, connect, at):
    """Read each window once. A failure waits two hours and never stops the others."""
    done = {(s["item"], s["window"]) for s in book.samples(SOURCE)}
    remotes, out = {}, []
    for h in book.history():
        if h["state"] not in ledger.DONE or not h["published"] or h["network"] not in brand.accounts or book.state("gone:" + h["item"]):
            continue
        for window, hours in WINDOWS:
            age = at - instant(h["published"])
            if age < timedelta(hours=hours) or age > timedelta(hours=2 * hours + 24) or (h["item"], window) in done:
                continue                 # a reading taken far too late would not be comparable: leave it as a gap
            key = f"reading:{h['item']}:{window}"
            last = book.state(key)
            if last and instant(last["at"]) > at - timedelta(hours=2):
                continue
            try:
                p = book.state("sent:" + h["item"])
                if not (p and "network" in p and "item" in p):
                    p = content.piece(brand, h["item"])
                net = h["network"]
                remotes[net] = remotes.get(net) or connect(net)
                values, gaps = remotes[net].insights(h, p, at)
                book.sample(net, h["item"], SOURCE, window, values | {"gaps": gaps, "hours_after": round(age.total_seconds() / 3600, 1)})
                out.append((h["item"], window))
            except Stop as exc:
                book.state(key, {"at": iso(at), "reason": clean(exc)})
    return out


def accounts(brand, book, connect, linked, at, every=12):
    """Audience totals twice a day, and reconciliation: posts that vanished and posts the ledger does not know."""
    last = book.state("accounts-last")
    if last and instant(last["at"]) > at - timedelta(hours=every):
        return None
    result = {}
    for net in brand.accounts:
        if not linked.get(net):
            continue
        try:
            facts, posts = connect(net).inventory()
            book.snapshot(net, posts, facts)
            known = {h["remote"]: h for h in book.history() if h["network"] == net and h["remote"]}
            live = {x["id"] for x in posts if x["public"]}
            stories = {p["id"] for p in content.pieces(brand) if p["format"] == "Story"}
            result[net] = {"missing": sorted(h["item"] for r, h in known.items() if r not in live and h["state"] == ledger.VERIFIED
                                             and h["item"] not in stories),
                           "unknown": sum(1 for x in posts if x["id"] not in known)}
        except Stop as exc:
            result[net] = {"error": clean(exc)}
    book.state("accounts-last", {"at": iso(at), "result": result})
    return result


def analyse(brand, book, collection=None):
    table = defaultdict(dict)
    for s in book.samples(SOURCE):
        table[s["item"]][s["window"]] = s["values"]
    out = {"schema": "splice87.distribution.findings/1", "brand": brand.slug, "collection": collection, "built": iso(), "platforms": {}}
    pieces = content.pieces(brand)
    for net in brand.accounts:
        rows, hold, gain = [], KEYS[net]["hold"][0], KEYS[net]["gain"][0]
        for p in pieces:
            if p["network"] != net or (collection and p["collection"] != collection) or not table.get(p["id"]):
                continue
            window = next(w for w in ("7d", "72h", "24h") if w in table[p["id"]])
            v, h, length = table[p["id"]][window], book.entry(p["id"]), p["item"].get("duration")
            views = v.get("views")
            when = instant(h["published"]).astimezone(brand.tz)
            rows.append({"id": p["id"], "title": p["item"]["title"] or p["title"], "collection": p["collection"], "url": h["url"],
                         "window": window, "views": views, "hold": v.get(hold), "gain": v.get(gain), "gaps": v.get("gaps", {}),
                         "shared": round(1000 * ((v.get("shares") or 0) + (v.get("saved") or 0)) / views, 1) if views else None,
                         "labels": dict(p["item"]["labels"], time=f"{when:%H:%M}"[:2] + ":00", format=p["format"], collection=p["collection"],
                                        **({"length": "under 15 s" if length < 15 else "15 to 60 s" if length <= 60 else "over 60 s"} if length else {}))})
        full = [r for r in rows if r["window"] == "7d"]
        key, _ = AUDIENCE[net]
        growth = [(s["observed"], s["values"][key]) for s in book.samples("cuenta") if s["network"] == net and not s["item"] and key in s["values"]]
        out["platforms"][net] = {"posts": rows, "growth": growth, "hypotheses": compare(full), "not_reported": list(adapter(net).not_offered),
                                 "ranked": [r["id"] for r in sorted((r for r in full if r["views"] is not None), key=lambda r: -r["views"])]}
    return out


def compare(rows):
    found = []
    for label in sorted({k for r in rows for k in r["labels"]}):
        for figure in ("hold", "views"):
            sides = defaultdict(list)
            for r in rows:
                if r[figure] is not None and label in r["labels"]:
                    sides[str(r["labels"][label])].append(r[figure])
            big = {k: v for k, v in sides.items() if len(v) >= MIN_GROUP}
            if len(big) < 2:
                continue
            best, worst = max(big, key=lambda k: median(big[k])), min(big, key=lambda k: median(big[k]))
            if median(big[best]) > median(big[worst]):
                found.append({"label": label, "figure": figure, "higher": best, "median_higher": round(median(big[best]), 1), "n_higher": len(big[best]),
                              "lower": worst, "median_lower": round(median(big[worst]), 1), "n_lower": len(big[worst])})
    return found


def _sentence(words):
    text = ", ".join(words)
    return text[:1].upper() + text[1:] + "."


def observations(net, d):
    """What the figures show, without a cause."""
    out, full = [], [r for r in d["posts"] if r["window"] == "7d" and r["views"] is not None]
    if len(full) >= 2:
        top, low = max(full, key=lambda r: r["views"]), min(full, key=lambda r: r["views"])
        out.append(f"- At 7 days, “{top['title']}” has the most views ({num(top['views'])}) and “{low['title']}” the fewest "
                   f"({num(low['views'])}). The median of {len(full)} posts is {num(median(r['views'] for r in full))}.")
    if len(d["growth"]) >= 2:
        (first, a), (last, b) = d["growth"][0], d["growth"][-1]
        out.append(f"- {AUDIENCE[net][1]}: {num(a)} on {first[:10]}, {num(b)} on {last[:10]}.")
    return out


def num(v):
    return "not reported" if v is None else f"{v:,.0f}" if float(v).is_integer() else f"{v:,.1f}"


def markdown(brand, out):
    t = [f"# {brand.name}: growth report", "", f"Built {out['built'][:16].replace('T', ' ')}. "
         "Ranked only against posts on the same platform read at the same age, 7 days.", ""]
    for net, d in out["platforms"].items():
        t += [f"## {adapter(net).label}", ""]
        if not d["posts"]:
            t += ["No post has a reading yet. This fills in by itself.", ""]
        else:
            place = {i: n for n, i in enumerate(d["ranked"])}
            t += ["### Measured", "", f"| Post | Views | {KEYS[net]['hold'][1]} | Shares and saves per 1,000 views* | {KEYS[net]['gain'][1]} | Read at |",
                  "|---|---|---|---|---|---|"]
            t += [f"| {r['title'].replace('|', '/')} | {num(r['views'])} | {num(r['hold'])} | {num(r['shared'])} | {num(r['gain'])} | {r['window']} |"
                  for r in sorted(d["posts"], key=lambda r: place.get(r["id"], 1e9))]
            t += ["", "\\* Calculated here from platform figures.", ""]
        t += ["### Observations", "", *(observations(net, d) or ["Not enough readings yet."]), ""]
        t += ["### Not reported by the platform", "", _sentence(d["not_reported"]), "", "### Hypotheses to test", ""]
        t += [f"- Posts with {h['label']} “{h['higher']}” had a higher median {'share watched' if h['figure'] == 'hold' else 'view count'}: "
              f"{num(h['median_higher'])} (n={h['n_higher']}) against {num(h['median_lower'])} (n={h['n_lower']}) for “{h['lower']}”. "
              f"To test it, change only the {h['label']} between two similar posts."
              for h in d["hypotheses"]] or [f"None yet. A comparison needs at least {MIN_GROUP} posts on each side with 7-day readings."]
        t.append("")
    return "\n".join(t)


def report(brand, book, collection=None):
    out, folder = analyse(brand, book, collection), brand.folder / "reports"
    core.private_dir(folder)
    name = f"{core.now():%Y-%m-%d}" + (f"-{collection}" if collection else "")
    out["oldest_reading"] = min([out["built"], *(at for d in out["platforms"].values() for at, _ in d["growth"])], key=instant)
    core.atomic(folder / f"{name}.md", markdown(brand, out))
    core.save(folder / f"{name}.json", out)
    return folder / f"{name}.md"
