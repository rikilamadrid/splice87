"""Create a brand, find what is already done, and name the one next step and who must do it."""
from __future__ import annotations

import copy
from collections import Counter
from pathlib import Path

from . import approvals, brand as brands, content, control, core, credentials, hosting, legacy, publish, schedule
from .core import Stop, instant

FOUNDER, AGENT = "founder", "agent"


def create(slug, *, name, youtube="", instagram="", roots=(), output="", like=None, timezone="", language="", slots=None, days=None,
           contact="", account="", no_audio="", no_facts=""):
    """A new brand, isolated and with publishing off. `like` copies another brand's policies, never its accounts or secrets."""
    home = brands.folder(slug)
    if (home / "brand.json").exists():
        raise Stop(f"{slug} already exists. Nothing was changed. See its next step with: next {slug}")
    c = copy.deepcopy(brands.DEFAULTS)
    if like:
        source = brands.load(like).config
        for key in ("timezone", "language", "publishing", "approvals"):
            c[key] = copy.deepcopy(source[key])
        c["hosting"].update(account=source["hosting"]["account"], contact=source["hosting"]["contact"])
    c.update(brand=slug, name=name)
    c["timezone"], c["language"] = timezone or c["timezone"], language or c["language"]
    if youtube:
        c["accounts"]["youtube"] = {"handle": youtube.lstrip("@"), "id": "", "category": "27"}
    if instagram:
        c["accounts"]["instagram"] = {"handle": instagram.lstrip("@"), "id": ""}
    c["credentials"]["service"] = "com.splice87.distribution." + slug
    c["content"] = {"roots": [str(Path(r).expanduser().absolute()) for r in roots], "output": str(Path(output).expanduser().absolute()) if output else ""}
    c["hosting"]["project"] = slug + "-delivery"
    c["hosting"]["contact"], c["hosting"]["account"] = contact or c["hosting"]["contact"], account or c["hosting"]["account"]
    if slots:
        c["publishing"]["slots"] = sorted(set(slots))
    if days:
        c["publishing"]["days"] = [d for d in brands.DAYS if d in days]
    for gate, why in (("audio", no_audio), ("facts", no_facts)):
        if why:
            c["approvals"][gate] = {"required": False, "why": why}
    b = brands.Brand(c, home)
    brands.isolated(c)
    core.private_dir(core.home())
    core.private_dir(home)
    core.save(home / "brand.json", c)
    return b


FIXED = {"schema", "brand", "accounts", "credentials", "legacy"}


def configure(b, changes):
    """Change policy or hosting settings. Identities are fixed: they are pinned by linking, not edited."""
    c = copy.deepcopy(b.config)
    for path, value in changes.items():
        keys = path.split(".")
        if keys[0] in FIXED or (path == "accounts"):
            raise Stop(f"{keys[0]} cannot be edited here")
        at = c
        for k in keys[:-1]:
            at = at.get(k) if isinstance(at, dict) else None
        if not isinstance(at, dict) or keys[-1] not in at:
            raise Stop(f"No such setting: {path}")
        at[keys[-1]] = value
    new = brands.Brand(c, b.folder)
    brands.isolated(c, b.folder.parent.parent)
    core.save(b.folder / "brand.json", c)
    return new


def pages_digest(b):
    """What the public site should say today, ignoring its date."""
    try:
        return core.digest(hosting.pages(b, core.datetime(2000, 1, 1)))
    except Stop:
        return None


def pages_live(b, book):
    """Whether the published pages are the ones this brand needs today. Nothing published is never a match."""
    want, live = pages_digest(b), book.state("pages")
    return bool(want and live and live.get("digest") == want)


def steps(b, book, store):
    """The whole road to launch as (done, who, what, how). State is read, never assumed, so an interrupted setup resumes."""
    links, health = credentials.linked(store), book.state("health") or {}
    h, out = b.config["hosting"], []

    def add(done, who, what, how=""):
        out.append({"done": bool(done), "who": who, "what": what, "how": how})
    add(h["contact"], FOUNDER, "Choose the contact address shown on the public privacy page", f"set {b.slug} hosting.contact=ADDRESS")
    add(h["account"], FOUNDER, "Confirm which Vercel account hosts this brand's pages", f"set {b.slug} hosting.account=NAME")
    add(pages_live(b, book), AGENT, "Publish the home, privacy, terms and data-deletion pages", f"pages {b.slug} --deploy")
    how = {"youtube": f"link {b.slug} youtube --client-json FILE", "instagram": f"link {b.slug} instagram"}
    what = {"youtube": "Create the Google Cloud project and Desktop client, then give consent",
            "instagram": "Create the Meta app with publishing and insights permission, then paste its token"}
    for net, a in b.accounts.items():
        add(links[net] and a["id"], FOUNDER, what[net], how[net] + "   (in Terminal)")
    well = [n for n in b.accounts if (health.get(n) or {}).get("status") == "ok"]
    add(len(well) == len(b.accounts), AGENT, "Read every account back and check its permissions", f"doctor {b.slug} --live")
    cols = content.collections(b)
    add(cols, AGENT, "Import the first collection", f"import-collection {b.slug} --folder DIR --id c001 --title TITLE")
    board = publish.Distributor(b, book, store, host=object()).board() if cols else []
    count = Counter(s["state"] for s in board)
    blocked = count[publish.BLOCKED] + count[publish.DRAFT]
    add(board and not blocked, FOUNDER, f"Fix and approve every post ({blocked} not ready)" if board else "Fix and approve every post", f"check {b.slug} -v")
    add(board and all(s["slot"] or s["entry"] for s in board), AGENT, "Prepare the calendar", f"calendar {b.slug} COLLECTION --start DATE")
    try:
        on = schedule.loaded(schedule.label(b))
    except Stop:
        on = False
    add(on, AGENT, "Turn on the ten-minute check (it sends nothing before launch)", f"autorun {b.slug} on")
    add(cols and all(control.launched(b, book, c["id"]) for c in cols), FOUNDER, "Authorize the launch", f"launch {b.slug} COLLECTION   (in Terminal)")
    return out


def diagnose(b, book, store, ctl=schedule.launchctl):
    """Everything that can stop a post, checked in order. (ok, what, detail)."""
    out = []

    def test(what, fn):
        try:
            out.append((True, what, fn() or ""))
        except (Stop, OSError) as exc:
            out.append((False, what, core.clean(exc)))

    def fail(text):
        raise Stop(text)
    test("Isolation from every other brand", lambda: brands.isolated(b.config, b.folder.parent.parent))
    test("Ledger", lambda: f"{len(book.verify()) and book.db.execute('SELECT count(*) FROM events').fetchone()[0]} events, chain intact")
    test("Emergency stop", lambda: fail(control.stopped(b)) if control.stopped(b) else "off")
    for r in b.config["content"]["roots"]:
        test(f"Content folder {Path(r).name}", lambda r=r: None if Path(r).is_dir() else fail("not found: is its drive connected?"))
    links, health = credentials.linked(store), book.state("health") or {}
    for net in b.accounts:
        info = health.get(net) or {}
        test(f"{brands.NAMES[net]} login", lambda net=net, info=info: fail("not linked") if not links[net] else
             fail(info.get("reason") or "not checked yet: run with --live") if info.get("status") != "ok" else
             f"{info['account']}, {info['id']}" + (f", {info['days_left']} days left" if "days_left" in info else ""))
        br = control.breaker(book, net)
        test(f"{brands.NAMES[net]} circuit breaker", lambda br=br: fail(f"open until {br['until'][:16]}: {br.get('reason', '')}")
             if br.get("until") and instant(br["until"]) > core.now() else "closed")
    test("Public pages", lambda: None if pages_live(b, book) else fail("not published, or out of date"))
    test("Media hosting", lambda: fail("media may still be public: run pages --deploy") if book.state("hosting-dirty") else "clear")
    test("Old studio's schedule", lambda: legacy.guard(b, book, ctl, strict=True))
    test("Ten-minute check", lambda: "on" if schedule.loaded(schedule.label(b), ctl) else fail("off"))
    last = book.state("last-run")
    test("Last run", lambda: f"{last['at'][:16]}, {len(last['items'])} item(s)" if last else fail("never"))
    paused = control.pauses(book)
    test("Pauses", lambda: fail(", ".join(paused)) if paused else "none")
    open_ = [h["item"] for h in book.history() if h["state"] == "conciliar"]
    test("Posts to check by hand", lambda: fail(", ".join(open_)) if open_ else "none")
    return out


