"""Collections: versioned manifests of items; each item yields one piece per platform it has copy for."""
from __future__ import annotations

import copy
import re
from datetime import date, datetime, timedelta

from . import core, instagram, youtube  # noqa: F401  importing the adapters registers them
from .adapters import REGISTRY
from .brand import DAYS, TIME
from .core import Stop

SCHEMA = "splice87.distribution.collection/1"
IDENT = re.compile(r"[a-z0-9][a-z0-9-]{1,80}")
MUSIC = ("original", "cleared", "in-app", "third-party", "undetermined")
VIDEO, IMAGE = (".mp4",), (".jpg", ".jpeg", ".png")
POST = {"format": "", "title": "", "text": "", "hashtags": [], "tags": [], "cite": [], "alt": [], "flags": {}, "manual": ""}
ITEM = {"id": "", "title": "", "duration": None, "media": {}, "sha256": {}, "music": {"mode": "undetermined", "track": ""},
        "facts": {"status": "open", "open": ["Sources have not been recorded"], "sources": []}, "labels": {}, "posts": {}}
BAD = re.compile(r"(localhost|127\.0\.0\.1|file:/|/Volumes/|/Users/|access_token|Bearer |\bTBD\b|\bTODO\b|\{\{|\}\})", re.I)


def folder(brand):
    return brand.folder / "collections"


def collections(brand):
    out = []
    for p in sorted(folder(brand).glob("*.json")):
        try:
            out.append(check(core.read(p)))
        except Stop as exc:
            raise Stop(f"{p.name}: {exc}") from None
        except (ValueError, KeyError, TypeError, AttributeError):
            raise Stop(f"The collection file {p.name} is malformed. Correct it: nothing is published meanwhile") from None
    return out


def collection(brand, ident):
    for c in collections(brand):
        if c["id"] == ident:
            return c
    raise Stop(f"No such collection: {ident}")


def check(c):
    """Refuse a manifest that does not say what it is. Missing optional parts get their empty, blocking defaults."""
    if c.get("schema") != SCHEMA or not IDENT.fullmatch(str(c.get("id", ""))) or not isinstance(c.get("items"), list):
        raise Stop(f"Not a {SCHEMA} manifest")
    c.setdefault("title", c["id"])
    c.setdefault("playlist", None)
    seen = set()
    for n, raw in enumerate(c["items"]):
        item = c["items"][n] = {**copy.deepcopy(ITEM), **raw}
        if not IDENT.fullmatch(str(item["id"])):
            raise Stop(f"Malformed item id: {item['id']}")
        if item["music"].get("mode") not in MUSIC:
            raise Stop(f"{item['id']}: music mode must be one of " + ", ".join(MUSIC))
        if item["facts"].get("status") not in ("sourced", "open", "not-applicable"):
            raise Stop(f"{item['id']}: facts status must be sourced, open or not-applicable")
        for net, post in item["posts"].items():
            if net not in REGISTRY:
                raise Stop(f"{item['id']}: no adapter for {net}")
            if set(post) - set(POST) - {"id"}:
                raise Stop(f"{item['id']}: unknown key in its {net} post: " + ", ".join(sorted(set(post) - set(POST) - {'id'})))
            post = item["posts"][net] = {**copy.deepcopy(POST), **post}
            if post["format"] not in REGISTRY[net].formats:
                raise Stop(f"{item['id']}: {net} format must be one of " + ", ".join(REGISTRY[net].formats))
            ident = piece_id(item, net)
            if not IDENT.fullmatch(ident) or ident in seen:
                raise Stop(f"Repeated or malformed piece id: {ident}")
            seen.add(ident)
        if item["id"] in seen:
            raise Stop(f"Repeated id: {item['id']}")
        seen.add(item["id"])
    return c


def piece_id(item, network):
    return item["posts"][network].get("id") or f"{item['id']}-{REGISTRY[network].code}"


def pieces(brand, only=None):
    out, seen = [], set()
    for c in collections(brand):
        for item in c["items"]:
            for net in sorted(item["posts"]):
                if net not in brand.accounts:
                    continue
                post = item["posts"][net]
                p = {"id": piece_id(item, net), "item": item, "collection": c["id"], "network": net, "format": post["format"],
                     "title": post["title"].strip(), "text": render(item, net), "flags": post["flags"], "tags": post["tags"],
                     "alt": post["alt"], "manual": post["manual"] or ("in-app music" if item["music"]["mode"] == "in-app" else ""),
                     "playlist": c["playlist"] if net == "youtube" else None}
                if p["id"] in seen:
                    raise Stop(f"Two collections use the id {p['id']}")
                seen.add(p["id"])
                if only in (None, c["id"], item["id"], p["id"], net):
                    out.append(p)
    return out


def piece(brand, ident):
    for p in pieces(brand):
        if p["id"] == ident:
            return p
    raise Stop(f"No such piece: {ident}")


def item(brand, ident):
    for c in collections(brand):
        for x in c["items"]:
            if x["id"] == ident:
                return x
    raise Stop(f"No such item: {ident}")


def render(item, network):
    """The public text: copy, cited sources, hashtags. Only sources marked citable can be cited."""
    post = item["posts"][network]
    chosen = [s for s in item["facts"]["sources"] if s.get("url") in post["cite"] and s.get("citable")]
    refs = ""
    if chosen and network == "youtube":
        refs = "Sources\n" + "\n".join(f"{s['cite']}: {s['url']}" for s in chosen)
    elif chosen:
        refs = ("Source: " if len(chosen) == 1 else "Sources: ") + "; ".join(s["cite"] for s in chosen)
    return "\n\n".join(x for x in (post["text"].strip(), refs, " ".join(post["hashtags"])) if x)


def lint(brand, p):
    """Problems someone must fix before anybody can approve the copy."""
    out, text, item = [], p["title"] + "\n" + p["text"], p["item"]
    if BAD.search(text):
        out.append("The copy contains a local path, a placeholder or credential-like text")
    if p["format"] != "Story" and not p["text"].strip():
        out.append("The copy is empty")
    usable = {s.get("url") for s in item["facts"]["sources"] if s.get("citable")}
    out += [f"Cites a source that is not verified: {u}" for u in item["posts"][p["network"]]["cite"] if u not in usable]
    mode = item["music"]["mode"]
    if mode == "undetermined":
        out.append("Say where the music comes from: original, cleared, in-app or third-party")
    elif mode == "third-party" and p["format"] != "Video":
        out.append("A third-party recording cannot go inside this format: use a licence or the app's music")
    elif mode == "in-app" and not item["music"].get("track"):
        out.append("Name the in-app track")
    return out + REGISTRY[p["network"]].lint(REGISTRY[p["network"]], p)


# ---- dates ----
def local(brand, day, time):
    """Wall-clock time in the brand's zone. An hour that is skipped or repeated by a clock change is refused."""
    if not TIME.fullmatch(time):
        raise Stop("Time must be HH:MM")
    dt = datetime.fromisoformat(f"{day.isoformat()}T{time}").replace(tzinfo=brand.tz)
    if dt.replace(fold=1).utcoffset() != dt.utcoffset():
        raise Stop(f"{day} {time} does not exist or happens twice because of the clock change: choose another time")
    return dt


def slot(brand, book, p):
    s = book.state("slot:" + p["item"]["id"])
    return local(brand, date.fromisoformat(s["date"]), s["time"]) if s else None


def plan(brand, c, start, after=None):
    """Fill the brand's own days and times in the collection's order, never at a time already past. Nothing is saved here."""
    day, times, out = date.fromisoformat(start), brand.publishing["slots"], []
    todo = list(c["items"])
    for _ in range(3660):
        if not todo:
            break
        if DAYS[day.weekday()] in brand.publishing["days"]:
            for t in times:
                when = local(brand, day, t)
                if todo and (after is None or when > after):
                    out.append((todo.pop(0)["id"], when))
        day += timedelta(days=1)
    return out


# ---- import ----
def draft(brand, source, ident, title):
    """A collection from a folder of finished files: name.mp4 with name.png or .jpg (cover) and name.srt beside it."""
    source, items = brand.media(source), []
    files = sorted(f for f in source.iterdir() if f.is_file() and not f.name.startswith("."))
    videos = [f for f in files if f.suffix.lower() in VIDEO]
    if not videos:
        raise Stop("No finished .mp4 file in that folder")
    for v in videos:
        media = {"video": str(v)}
        for role, kinds in (("cover", IMAGE), ("captions", (".srt",))):
            twin = next((f for f in files if f.stem == v.stem and f.suffix.lower() in kinds), None)
            if twin:
                media[role] = str(twin)
        slug = re.sub(r"[^a-z0-9]+", "-", v.stem.lower()).strip("-")[:50] or "item"
        posts = {n: {"format": {"youtube": "Short", "instagram": "Reel"}[n]} for n in brand.accounts}
        items.append({"id": f"{ident}-{slug}", "title": v.stem, "media": media, "posts": posts})
    return {"schema": SCHEMA, "id": ident, "title": title or ident, "playlist": None, "items": items}


def bring(brand, book, c):
    """Validate, hash every file and save. Media stays where production delivered it. Copy written before is kept."""
    c = check(copy.deepcopy(c))
    path = folder(brand) / f"{c['id']}.json"
    old = {x["id"]: x for x in core.read(path)["items"]} if path.is_file() else {}
    for x in c["items"]:
        before = old.get(x["id"], {})
        if before and not any(post["text"] or post["title"] for post in x["posts"].values()):
            x["posts"] = copy.deepcopy(before["posts"])         # a folder scan knows the files, not the copy or the formats
        for net, post in x["posts"].items():
            earlier = before.get("posts", {}).get(net)
            if earlier and not post["text"] and not post["title"]:
                x["posts"][net] = dict(earlier, format=post["format"])
        for key in ("music", "facts", "labels"):
            if before and x[key] == ITEM[key]:
                x[key] = before[key]
        x["hashes"] = {}
        for role, path_ in roles(x):
            full = brand.media(path_)
            if not full.is_file() or full.is_symlink():
                raise Stop(f"{x['id']}: {role} file not found")
            x["hashes"][role] = core.sha(full)
            if x["sha256"].get(role, x["hashes"][role]) != x["hashes"][role]:
                raise Stop(f"{x['id']}: the {role} file is not the one the manifest declares")
    new = {piece_id(x, n): x["posts"][n]["format"] for x in c["items"] for n in x["posts"]}
    for x in old.values():
        for n, post in x["posts"].items():
            ident = piece_id(x, n)
            if book.entry(ident) and new.get(ident) != post["format"]:
                raise Stop(f"The new manifest drops or changes the format of {ident}, which was already sent")
    core.private_dir(folder(brand))
    core.save(path, c)
    book.event(c["id"], "Import", {"items": len(c["items"]), "digest": core.digest(c["items"])})
    return c


def roles(item):
    m = item["media"]
    out = [(r, m[r]) for r in ("video", "cover", "captions") if m.get(r)]
    return out + [(f"image{n:02}", f) for n, f in enumerate(m.get("images", []), 1)]
