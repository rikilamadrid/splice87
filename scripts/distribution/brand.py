"""Versioned brand configuration and isolation between brands. Every operation names its brand explicitly."""
from __future__ import annotations

import copy
import re
from pathlib import Path
from zoneinfo import ZoneInfo, available_timezones

from . import core
from .core import Stop

SCHEMA = "splice87.distribution.brand/1"
SLUG = re.compile(r"[a-z][a-z0-9-]{1,40}")
TIME = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
IDS = {"youtube": re.compile(r"UC[A-Za-z0-9_-]{22}"), "instagram": re.compile(r"\d{3,25}")}
HANDLE = re.compile(r"[A-Za-z0-9._-]{2,60}")
NAMES = {"youtube": "YouTube", "instagram": "Instagram"}
DEFAULTS = {
    "schema": SCHEMA, "brand": "", "name": "", "language": "en", "timezone": "",
    "accounts": {},
    "credentials": {"service": ""},
    "content": {"roots": [], "output": ""},
    "hosting": {"provider": "vercel", "project": "", "account": "", "contact": "", "pages": ""},
    "publishing": {"days": list(DAYS), "slots": ["18:00"], "grace_minutes": 90, "retry_minutes": [5, 15, 40],
                   "daily_cap": 3, "breaker_failures": 3, "breaker_hours": 6, "video_lead_days": 2},
    "approvals": {"splice_gate": "final", "audio": {"required": True, "why": ""}, "facts": {"required": True, "why": ""}},
    "legacy": None,
}
NUMBERS = {"grace_minutes": (10, 720), "daily_cap": (1, 25), "breaker_failures": (1, 10), "breaker_hours": (1, 72),
           "video_lead_days": (1, 14)}


def problems(c):
    """Everything wrong with a configuration. Unknown keys are refused, so a typo cannot silently switch a rule off."""
    out = []
    if not isinstance(c, dict) or c.get("schema") != SCHEMA:
        return [f"schema must be {SCHEMA}"]

    def keys(value, wanted, where):
        if not isinstance(value, dict):
            out.append(f"{where} must be an object")
            return False
        for k in sorted(set(value) ^ set(wanted)):
            out.append(f"{where}: " + ("unknown key " if k in value else "missing key ") + k)
        return set(wanted) <= set(value)
    if not keys(c, DEFAULTS, "brand") or not all(
            keys(c[k], DEFAULTS[k], k) for k in ("credentials", "content", "hosting", "publishing", "approvals")):
        return out
    if not isinstance(c["brand"], str) or not SLUG.fullmatch(c["brand"]):
        out.append("brand must be a short lowercase name, such as my-brand")
    if not str(c["name"]).strip():
        out.append("name is empty")
    if not re.fullmatch(r"[a-z]{2}(-[A-Z]{2})?", str(c["language"])):
        out.append("language must be a code such as en or es")
    if c["timezone"] not in available_timezones():
        out.append("timezone must be a name such as Europe/London")
    if not isinstance(c["accounts"], dict) or not c["accounts"]:
        out.append("accounts needs at least one platform")
    else:
        for net, a in c["accounts"].items():
            if net not in IDS:
                out.append(f"accounts: no adapter for {net}")
                continue
            if not keys(a, ("handle", "id", "category") if net == "youtube" else ("handle", "id"), f"accounts.{net}"):
                continue
            if not HANDLE.fullmatch(str(a["handle"])):
                out.append(f"accounts.{net}.handle is missing or malformed (no @)")
            if a["id"] and not IDS[net].fullmatch(str(a["id"])):
                out.append(f"accounts.{net}.id is malformed")
            if net == "youtube" and not re.fullmatch(r"\d{1,2}", str(a["category"])):
                out.append("accounts.youtube.category must be a YouTube category number")
    if not re.fullmatch(r"[A-Za-z0-9.-]{6,100}", str(c["credentials"]["service"])):
        out.append("credentials.service must name this brand's own Keychain service")
    roots = c["content"]["roots"]
    if not isinstance(roots, list) or not roots or not all(isinstance(r, str) and Path(r).is_absolute() for r in roots):
        out.append("content.roots needs at least one absolute folder")
    if not Path(str(c["content"]["output"])).is_absolute():
        out.append("content.output must be an absolute folder")
    if c["hosting"]["provider"] != "vercel":
        out.append("hosting.provider: only vercel is supported")
    if "instagram" in c["accounts"] and not re.fullmatch(r"[a-z0-9][a-z0-9-]{2,90}", str(c["hosting"]["project"])):
        out.append("hosting.project must name this brand's own hosting project")
    p = c["publishing"]
    if not isinstance(p["slots"], list) or not p["slots"] or not all(isinstance(s, str) and TIME.fullmatch(s) for s in p["slots"]) \
            or p["slots"] != sorted(set(p["slots"])):
        out.append("publishing.slots must be different HH:MM times in order")
    if not isinstance(p["days"], list) or not p["days"] or not set(map(str, p["days"])) <= set(DAYS):
        out.append("publishing.days must use " + ", ".join(DAYS))
    if not isinstance(p["retry_minutes"], list) or len(p["retry_minutes"]) > 6 or \
            not all(type(m) is int and 1 <= m <= 240 for m in p["retry_minutes"]):
        out.append("publishing.retry_minutes must be up to six numbers of minutes")
    for k, (low, high) in NUMBERS.items():
        if type(p[k]) is not int or not low <= p[k] <= high:
            out.append(f"publishing.{k} must be between {low} and {high}")
    if c["approvals"]["splice_gate"] != "final":
        out.append("approvals.splice_gate must stay final")
    for gate in ("audio", "facts"):
        g = c["approvals"][gate]
        if keys(g, ("required", "why"), f"approvals.{gate}"):
            if type(g["required"]) is not bool:
                out.append(f"approvals.{gate}.required must be true or false")
            elif not g["required"] and not str(g["why"]).strip():
                out.append(f"approvals.{gate} can only be off with the founder's reason in why")
    old = c["legacy"]
    if old is not None and not (isinstance(old, dict) and set(old) == {"ledger", "schedules", "tip"} and isinstance(old["schedules"], list)
                                and old["schedules"] and all(isinstance(s, str) and s.strip() for s in old["schedules"])):
        out.append("legacy must name the old studio's ledger and its launchd schedules")
    return out


class Brand:
    """One brand: its configuration, private folder and the paths it may use."""

    def __init__(self, config, folder):
        found = problems(config)
        if found:
            raise Stop(f"Brand configuration refused: {found[0]}" + (f" (and {len(found) - 1} more)" if len(found) > 1 else ""))
        self.config, self.folder = config, Path(folder)
        self.slug, self.name = config["brand"], config["name"]
        if self.folder.name != self.slug:
            raise Stop("The brand's folder and its configuration name different brands")
        self.tz = ZoneInfo(config["timezone"])
        self.accounts, self.publishing = config["accounts"], config["publishing"]
        self.output = Path(config["content"]["output"])
        self.agent = "".join(w.title() for w in self.slug.split("-")) + "Distribution/1.0"

    @property
    def ledger_path(self):
        return self.folder / "studio.sqlite"

    @property
    def stop_file(self):
        return self.folder / "EMERGENCY-STOP"

    def policy(self):
        """What a launch authorization covers: which accounts, under which approvals. A change needs a new launch."""
        return core.digest({"accounts": {n: [a["handle"].casefold(), a["id"]] for n, a in self.accounts.items()},
                            "approvals": self.config["approvals"], "service": self.config["credentials"]["service"]})

    def media(self, path):
        """A file inside this brand's own content folders, never a link that leads out of them."""
        p = Path(path)
        roots = [Path(r) for r in self.config["content"]["roots"]] + [self.output]
        found = [p] if p.is_absolute() else [r / p for r in roots if (r / p).is_file()] or [roots[0] / p]
        full = found[0]
        if ".." in p.parts or not any(full.resolve().is_relative_to(r.resolve()) for r in roots):
            raise Stop(f"Media outside {self.name}'s content folders: {p.name}")
        return full

    def pin(self, network, ident):
        """The first link fixes the account. A pinned account is never replaced."""
        if not IDS[network].fullmatch(str(ident)):
            raise Stop(f"{NAMES[network]} returned a malformed account id")
        current = self.accounts[network]["id"]
        if current and current != str(ident):
            raise Stop(f"{self.name} is already pinned to another {NAMES[network]} account")
        config = copy.deepcopy(self.config)
        config["accounts"][network]["id"] = str(ident)
        isolated(config, self.folder.parent.parent)
        core.save(self.folder / "brand.json", config)
        self.config, self.accounts = config, config["accounts"]


def identity(c):
    """The things two brands may never share."""
    out = {"credential store": c["credentials"]["service"], "output folder": str(Path(c["content"]["output"])) if c["content"]["output"] else "",
           "hosting project": c["hosting"]["project"]}
    for net, a in c["accounts"].items():
        out[f"{NAMES.get(net, net)} handle"], out[f"{NAMES.get(net, net)} account"] = a["handle"].casefold(), str(a["id"])
    return {k: v for k, v in out.items() if v}


def protected(root=None):
    """Identities of brands that still run outside this engine. New brands cannot take them."""
    path = (root or core.home()) / "protected.json"
    return core.read(path) if path.is_file() else {}


def protect(slug, ident, root=None):
    root = root or core.home()
    if not SLUG.fullmatch(slug) or not ident:
        raise Stop("Name the brand and at least one identity to protect")
    data = protected(root)
    data[slug] = {k: v.casefold() if "handle" in k else str(v) for k, v in ident.items() if v}
    core.save(root / "protected.json", data)
    return data[slug]


def isolated(config, root=None):
    """Fail closed: an overlap, or another brand whose configuration cannot be read, stops this brand."""
    root, mine = root or core.home(), identity(config)
    others, folders = {}, {}
    for path in sorted((root / "brands").glob("*/brand.json")):
        if path.parent.name == config["brand"]:
            continue
        try:
            other = core.read(path)
            others[path.parent.name] = identity(other)
            folders[path.parent.name] = [Path(r).resolve() for r in (*other["content"]["roots"], other["content"]["output"])]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise Stop(f"Cannot check isolation: the configuration of {path.parent.name} is unreadable") from None
    for slug, ident in protected(root).items():
        if not (slug == config["brand"] and config["legacy"]):
            others[slug + " (existing studio)"] = ident
    for slug, ident in others.items():
        for k, v in mine.items():
            if ident.get(k) == v:
                raise Stop(f"Brand isolation: {config['brand']} shares its {k} with {slug}")
    for ours in (Path(r).resolve() for r in (*config["content"]["roots"], config["content"]["output"])):
        for slug, theirs in folders.items():
            if any(ours.is_relative_to(t) or t.is_relative_to(ours) for t in theirs):
                raise Stop(f"Brand isolation: {config['brand']} shares a content folder with {slug}")


def folder(slug, root=None):
    if not SLUG.fullmatch(slug or ""):
        raise Stop("Name the brand, such as my-brand")
    return (root or core.home()) / "brands" / slug


def load(slug, root=None, check=True):
    """check=False only for stopping and holding: another brand's broken file must never prevent an emergency stop."""
    path = folder(slug, root) / "brand.json"
    if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
        known = ", ".join(slugs(root)) or "none yet"
        raise Stop(f"No brand called {slug}. Known brands: {known}")
    try:
        config = core.read(path)
    except ValueError:
        raise Stop(f"{slug}: brand.json is not valid JSON") from None
    brand = Brand(config, path.parent)
    if check:
        isolated(config, root)
    return brand


def slugs(root=None):
    return sorted(p.parent.name for p in ((root or core.home()) / "brands").glob("*/brand.json"))
