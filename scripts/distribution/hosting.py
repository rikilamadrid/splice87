"""Public pages every platform app needs, and the brief public hosting Instagram needs to fetch media. One project per brand."""
from __future__ import annotations

import html
import json
import re
import shutil
import subprocess as sp
import time
from datetime import date
from pathlib import Path
from string import Template

from . import core, transport
from .core import Stop

TEMPLATES = Path(__file__).resolve().parents[2] / "assets" / "distribution" / "legal"
PAGES = {"index": ("home", None), "privacy": ("privacy", "Privacy policy"), "terms": ("terms", "Terms of service"),
         "data-deletion": ("data-deletion", "Data deletion")}
HEADERS = {"headers": [{"source": "/(.*)", "headers": [{"key": "X-Robots-Tag", "value": "noindex, nofollow, noarchive"},
                                                       {"key": "Cache-Control", "value": "public, max-age=300"}]}],
           "cleanUrls": True, "trailingSlash": False}
READING_DAYS = 29


def a(href, text):
    return f'<a href="{html.escape(href, quote=True)}">{html.escape(text)}</a>'


def pages(brand, updated=None):
    """The pages as this brand actually works: only the platforms it uses, and the retention the code enforces."""
    h, nets = brand.config["hosting"], brand.accounts
    contact = h["contact"].strip()
    if not re.fullmatch(r"[^@\s<>\"]+@[^@\s<>\"]+\.[a-z]{2,}", contact, re.I):
        raise Stop("Set hosting.contact first. It is shown on the public privacy page, so the founder must choose the address")
    if h["pages"]:
        folder = Path(h["pages"])
        out = {n: (folder / f"{n}.html") for n in PAGES}
        lost = [n for n, f in out.items() if not f.is_file()]
        if lost:
            raise Stop(f"hosting.pages has no {lost[0]}.html")
        return {n: f.read_text(encoding="utf-8") for n, f in out.items()}
    if not brand.config["language"].startswith("en"):
        raise Stop("The built-in pages are in English. Write this brand's four pages in its language and set hosting.pages")
    yt, ig = nets.get("youtube"), nets.get("instagram")

    def both(first, second, joiner=" and "):
        return joiner.join(x for x in (first if yt else "", second if ig else "") if x)
    google = a("https://security.google.com/settings/security/permissions", "Google security settings page")
    name, app = html.escape(brand.name), html.escape(brand.name) + " Distribution"
    values = {
        "name": name, "app": app, "mail": a("mailto:" + contact, contact), "days": READING_DAYS,
        "updated": f"{updated or date.today():%-d %B %Y}",
        "accounts": both(f"the @{yt['handle']} YouTube channel" if yt else "", f"the @{ig['handle']} Instagram account" if ig else ""),
        "accounts_linked": both("the " + a(f"https://www.youtube.com/@{yt['handle']}", f"@{yt['handle']} YouTube channel") if yt else "",
                                "the " + a(f"https://www.instagram.com/{ig['handle']}/", f"@{ig['handle']} Instagram account") if ig else ""),
        "services": both("<b>YouTube API Services</b>", "the Instagram API"),
        "platform_policies": both("The " + a("https://policies.google.com/privacy", "Google Privacy Policy") + " covers how Google handles data.",
                                  "The " + a("https://privacycenter.instagram.com/policy", "Meta Privacy Policy") + " covers how Meta handles data.", " "),
        "hosting_note": " For the minutes Instagram needs to fetch a post, it hosts that post's media." if ig else "",
        "revoke": both(f"For Google and YouTube, open the {google} and remove {app}.",
                       f"For Instagram, open Settings, then Apps and websites, and remove {app}. If the owner's Meta Business account issued the "
                       "access, remove it there.", " "),
        "terms_links": both("It uses YouTube API Services. By using it, the user agrees to be bound by the "
                            + a("https://www.youtube.com/t/terms", "YouTube Terms of Service") + ". Its use follows the "
                            + a("https://developers.google.com/terms/api-services-user-data-policy", "Google API Services User Data Policy") + ".",
                            "Its use follows the " + a("https://developers.facebook.com/terms/", "Meta Platform Terms") + ".", " ")}
    layout = Template((TEMPLATES / "layout.html").read_text(encoding="utf-8"))
    return {n: layout.substitute(title=t or app, app=app, body=Template((TEMPLATES / f"{f}.html").read_text(encoding="utf-8")).substitute(values))
            for n, (f, t) in PAGES.items()}


def run(*cmd):
    try:
        return sp.run(cmd, capture_output=True, text=True, timeout=600, check=True).stdout.strip()
    except FileNotFoundError:
        raise Stop("The vercel command is not installed") from None
    except (sp.CalledProcessError, sp.TimeoutExpired):
        raise Stop(f"Hosting: '{' '.join(cmd[:2])}' failed. Run it in Terminal to see why") from None


class Vercel:
    def __init__(self, brand, *, run=run, served=transport.served, pause=time.sleep):
        self.brand, self.run, self.served, self.pause = brand, run, served, pause
        self.project = brand.config["hosting"]["project"]
        self.origin = f"https://{self.project}.vercel.app"

    def account(self):
        """The logged-in hosting account must be the one the founder chose for this brand, never whichever is active."""
        found, want = self.run("vercel", "whoami").splitlines()[-1].strip(), self.brand.config["hosting"]["account"]
        if not want:
            raise Stop(f"Set hosting.account first. The account logged in on this Mac is {found}: the founder confirms it is the right one")
        if found != want:
            raise Stop(f"Hosting is logged in as {found}, not {want}. Nothing was deployed")

    def discard(self, address):
        """Remove an earlier deployment, which keeps an address of its own. `--safe` never removes the live one."""
        host = address.removeprefix("https://").rstrip("/")
        if host == self.origin.removeprefix("https://") or not re.fullmatch(re.escape(self.project) + r"-[a-z0-9-]+\.vercel\.app", host):
            return                       # never pass anything that could name the whole project
        self.run("vercel", "remove", host, "--safe", "--yes")

    def deploy(self, media=None, seen=lambda address: None):
        """Pages plus exactly these files, named by their hash; then read every byte back from the public address."""
        self.account()
        folder = core.private_dir(self.brand.folder / "delivery")
        try:
            for n, text in pages(self.brand).items():
                (folder / f"{n}.html").write_text(text, encoding="utf-8")
            (folder / "vercel.json").write_text(json.dumps(HEADERS), encoding="utf-8")
            (folder / ".vercelignore").write_text("._*\n.DS_Store\n.env*\n", encoding="utf-8")
            urls = {}
            for role, (path, digest) in (media or {}).items():
                name = digest + path.suffix.lower()
                shutil.copyfile(path, folder / name)
                urls[role] = (f"{self.origin}/{name}", digest, path.stat().st_size)
            self.run("vercel", "link", "--yes", "--project", self.project, "--cwd", str(folder))
            for leftover in folder.glob(".env*"):
                leftover.unlink()                       # vercel link writes a token here: never keep or upload it
            answer = self.run("vercel", "deploy", "--prod", "--yes", "--cwd", str(folder)).split()
            if media:
                seen(next((x for x in reversed(answer) if x.startswith("https://")), ""))
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        for address, digest, size in urls.values():
            for _ in range(8):
                if self.served(address, digest, size):
                    break
                self.pause(5)
            else:
                raise Stop("Hosting does not serve the approved file yet")
        return {role: u[0] for role, u in urls.items()}
