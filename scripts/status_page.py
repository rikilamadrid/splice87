#!/usr/bin/env python3
"""Local, self-refreshing HTML dashboard of a production (SPLICE87). Never published.

  status_page.py PROJECT_ROOT [--title TEXT] [--config PRODUCTION.json] [--catalog FILE]
                 [--triage-dir DIR] [--out FILE] [--loop SECONDS]

Reads the catalogue (default <root>/.film-editor/catalog/catalog.sqlite, opened read-only), the triage
sheets (default <root>/.film-editor/analysis/triage), <root>/exports and <root>/editing/state.md, and
writes one self-contained page (default <root>/.film-editor/STATUS.html) with no external resources.
The title comes from --title, else the config's "production", else the project folder's name.
The page shows the resume point and moment titles: it is for the director's browser, not for an agent
session or any upload. With --loop it rebuilds every N seconds (the page reloads itself every 30 s).
"""
import argparse, html, json, os, sqlite3, sys, time
from pathlib import Path

CSS = """
:root{--bg:#141311;--fg:#ede6d8;--mut:#9d968a;--acc:#e0613f;--card:#1e1c19;--line:#2f2c28}
@media (prefers-color-scheme: light){:root{--bg:#f6f2ea;--fg:#1c1a17;--mut:#6b655c;--card:#fffdf8;--line:#e2dccf}}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.45 -apple-system,Helvetica,sans-serif}
main{max-width:1100px;margin:0 auto;padding:24px 16px 60px}
h1{font:400 34px/1.1 Georgia,serif;margin:0 0 4px} h2{font:600 13px/1 -apple-system,Helvetica,sans-serif;letter-spacing:.12em;text-transform:uppercase;color:var(--mut);margin:30px 0 10px}
.sub{color:var(--mut)} .grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:10px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px}
.n{font:400 28px/1 Georgia,serif} .l{color:var(--mut);font-size:12px;margin-top:4px}
.bar{height:6px;background:var(--line);border-radius:3px;overflow:hidden;margin-top:8px}.bar i{display:block;height:100%;background:var(--acc)}
.scroll{overflow-x:auto} table{width:100%;border-collapse:collapse;font-size:13px} td,th{padding:6px 8px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
th{color:var(--mut);font-weight:500} a{color:var(--acc)} .sheets{display:flex;flex-wrap:wrap;gap:6px}
.sheets a{font-size:12px;padding:3px 7px;border:1px solid var(--line);border-radius:6px;text-decoration:none}
pre{white-space:pre-wrap;background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px;font-size:12.5px}
"""


def card(n, label, frac=None):
    bar = f'<div class="bar"><i style="width:{min(100, frac * 100):.0f}%"></i></div>' if frac is not None else ""
    return f'<div class="card"><div class="n">{n}</div><div class="l">{html.escape(label)}</div>{bar}</div>'


def rel(target, out):
    return html.escape(os.path.relpath(target, out.parent).replace(os.sep, "/"), quote=True)


def title_for(a, root):
    if a.title:
        return a.title
    if a.config and Path(a.config).exists():
        t = json.loads(Path(a.config).read_text()).get("production")
        if t:
            return t
    return root.name


def build(a):
    root = Path(a.root).resolve()
    fe = root / ".film-editor"
    cat = Path(a.catalog) if a.catalog else fe / "catalog" / "catalog.sqlite"
    out = Path(a.out) if a.out else fe / "STATUS.html"
    tri_dir = Path(a.triage_dir) if a.triage_dir else fe / "analysis" / "triage"
    if not cat.exists():
        sys.exit(f"no catalogue at {cat}: create it with media_catalog.py or pass --catalog")
    con = sqlite3.connect(f"file:{cat}?mode=ro", uri=True, timeout=30)
    cols = {r[1] for r in con.execute("PRAGMA table_info(assets)")}
    q = lambda s: con.execute(s).fetchall()
    one = lambda s: (q(s) or [[0]])[0][0] or 0
    dur = "coalesce(json_extract(meta,'$.duration'), duration)" if "meta" in cols else "duration"
    vids = one("SELECT count(*) FROM assets WHERE kind='video'")
    photos = one("SELECT count(*) FROM assets WHERE kind='photo'")
    mins = one(f"SELECT round(sum({dur})/60) FROM assets WHERE kind='video'")
    fetched = one("SELECT count(*) FROM assets WHERE kind='video' AND fetch_state='done'")
    gb = one("SELECT round(sum(filesize)/1e9,1) FROM assets WHERE kind='video' AND fetch_state='done'")
    tr = one("SELECT count(*) FROM assets WHERE kind='video' AND transcribe_state='done'")
    tech = one("SELECT count(*) FROM assets WHERE kind='video' AND tech_state='done'")
    vis = one("SELECT count(DISTINCT asset_id) FROM visual")
    tri = one("SELECT count(*) FROM assets WHERE triage IS NOT NULL") if "triage" in cols else 0
    hold = one("SELECT count(*) FROM assets WHERE privacy!='ok'")
    moments = q("SELECT tier, count(*) FROM moments GROUP BY 1 ORDER BY 1")
    cards = "".join([card(vids, f"videos catalogued · {mins:.0f} min"), card(photos, "photos catalogued"),
                     card(tri, "triaged from posters", tri / vids if vids else 0),
                     card(fetched, f"originals available · {gb} GB", fetched / vids if vids else 0),
                     card(tech, "technical analysis", tech / vids if vids else 0),
                     card(tr, "transcribed locally", tr / vids if vids else 0),
                     card(vis, "visual notes cached"), card(hold, "privacy holds (never viewed)")])
    mt = "".join(f"<tr><td>{html.escape(str(t))}</td><td>{n}</td></tr>" for t, n in moments) or "<tr><td colspan=2 class=sub>none yet</td></tr>"
    code = "a.code" if "code" in cols else "a.id"
    top = q(f"SELECT {code}, substr(a.created,1,10), m.tier, m.title, m.categories, round(m.t_in,1), round(m.t_out,1) FROM moments m "
            "JOIN assets a ON a.id=m.asset_id WHERE m.tier IN ('essential','strong') ORDER BY a.created LIMIT 80")
    tt = "".join("<tr>" + "".join(f"<td>{html.escape(str(c or ''))}</td>" for c in r) + "</tr>" for r in top)
    sheets = "".join(f'<a href="{rel(p, out)}">{html.escape(p.stem.replace("sheet_", ""))}</a>' for p in sorted(tri_dir.glob("*sheet_*.jpg")))
    exports = sorted((root / "exports").rglob("*.mp4")) if (root / "exports").is_dir() else []
    ex = "".join(f'<tr><td><a href="{rel(p, out)}">{html.escape(p.name)}</a></td><td>{p.stat().st_size / 1e6:.0f} MB</td>'
                 f'<td>{time.strftime("%Y-%m-%d %H:%M", time.localtime(p.stat().st_mtime))}</td></tr>' for p in exports) \
        or "<tr><td class=sub>no exports yet</td></tr>"
    state = root / "editing" / "state.md"
    st = html.escape(state.read_text()[:3500]) if state.exists() else ""
    runs = q("SELECT at, cmd, detail FROM runs ORDER BY at DESC LIMIT 8")
    rt = "".join(f"<tr><td>{html.escape(r[0][5:16])}</td><td>{html.escape(r[1])}</td><td>{html.escape((r[2] or '')[:160])}</td></tr>" for r in runs)
    title = html.escape(title_for(a, root))
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="30"><title>{title} status</title><style>{CSS}</style></head><body><main>
<h1>{title}</h1><div class="sub">Living production status · local only · refreshed {time.strftime("%Y-%m-%d %H:%M:%S")} (reloads every 30 s)</div>
<h2>Footage intelligence</h2><div class="grid">{cards}</div>
<h2>Selects by tier</h2><div class="scroll"><table>{mt}</table></div>
<h2>Essential and strong moments</h2><div class="scroll"><table><tr><th>code</th><th>date</th><th>tier</th><th>moment</th><th>categories</th><th>in</th><th>out</th></tr>{tt}</table></div>
<h2>Triage contact sheets</h2><div class="sheets">{sheets or '<span class=sub>none yet</span>'}</div>
<h2>Exports</h2><div class="scroll"><table>{ex}</table></div>
<h2>Recent pipeline runs</h2><div class="scroll"><table>{rt}</table></div>
<h2>Resume point (editing/state.md)</h2><pre>{st}</pre>
</main></body></html>"""
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp"); tmp.write_text(page); os.replace(tmp, out)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("root"); ap.add_argument("--title"); ap.add_argument("--config"); ap.add_argument("--catalog")
    ap.add_argument("--triage-dir"); ap.add_argument("--out"); ap.add_argument("--loop", type=int)
    a = ap.parse_args()
    if not a.loop:
        print(build(a)); return
    while True:
        try: build(a)
        except (OSError, sqlite3.Error) as e: print("status_page:", e, flush=True)
        time.sleep(a.loop)


if __name__ == "__main__":
    main()
