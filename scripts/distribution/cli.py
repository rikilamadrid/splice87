"""Commands. Launching, lifting an emergency stop and handling a login need a person at a Terminal. Approvals, resuming and
releasing need a named person's own words."""
from __future__ import annotations

import argparse
import fcntl
import json
import sys
import time
from collections import Counter
from contextlib import closing, contextmanager
from datetime import date
from pathlib import Path

from . import (analytics, approvals, brand as brands, content, control, core, credentials, health, hosting, instagram, ledger,  # noqa: F401
               legacy, link, onboarding, publish, schedule, youtube)
from .core import Stop, clean

HELP = """everyday
  brands                              every brand and whether it may publish
  next BRAND                          what is done, what comes next and who does it
  check BRAND [WHAT] [-v] [--qc]      every post, its state and what it waits for
  doctor BRAND [--live]               find what is wrong; --live reads the real accounts
  report BRAND [COLLECTION]           growth report
setup
  init BRAND --name NAME --youtube HANDLE --instagram HANDLE --root DIR --output DIR --timezone ZONE [--like BRAND]
  set BRAND KEY=VALUE ...             change policy or hosting settings
  pages BRAND [--deploy]              the four public pages
  link BRAND youtube --client-json FILE | link BRAND instagram          (Terminal)
  import-collection BRAND --folder DIR --id ID [--title T] | --manifest FILE [--base DIR]
approve and schedule
  approve BRAND GATE TARGET... --by NAME --words "..."      gates: creative, audio, facts (item); metadata (post)
  withdraw BRAND GATE TARGET --by NAME
  calendar BRAND COLLECTION --start YYYY-MM-DD [--save]     move BRAND ITEM YYYY-MM-DD HH:MM
  rehearse BRAND                      decide everything, send nothing
  autorun BRAND on|off                the ten-minute check
  launch BRAND COLLECTION             authorize publishing                (Terminal)
control
  stop BRAND | stop --all             EMERGENCY STOP                      clear-stop BRAND | --all  (Terminal)
  pause BRAND SCOPE | revoke BRAND COLLECTION               SCOPE: all, a platform, a collection, an item or a post
  resume BRAND SCOPE --by --words     only after the person who decides says so
  release BRAND POST --by --words     clear-copyright BRAND POST --by --words
  retire BRAND POST --by --words      let go of a held video that a new cut replaces
  disconnect BRAND PLATFORM           remove a login and its data         (Terminal)
existing studios
  protect SLUG --profile FILE         keep a running studio's accounts out of reach of new brands
  migrate BRAND plan|apply --profile FILE --ledger FILE --name NAME --timezone ZONE --root DIR ... --output DIR
          --slots HH:MM ... --old-schedule LABEL ...        bring a studio in, with publishing off
  migrate BRAND rollback              until this engine's first post
"""


@contextmanager
def only_one(b):
    """One writer per brand."""
    with open(core.private_dir(b.folder) / "run.lock", "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise core.Busy("Another run is in progress for this brand") from None
        yield


def confirm(prompt, phrase, ask=input):
    link.person()
    if ask(prompt).strip() != phrase:
        raise Stop("Not confirmed. Nothing changed")


def tick(b, book, store, *, live=True, d=None, out=print):
    """What the schedule runs. It costs almost nothing when nothing is due."""
    legacy.guard(b, book)
    d, linked = d or publish.Distributor(b, book, store), credentials.linked(store)
    if live:
        health.check(b, book, d.connector, linked, alert=d.alert)
        health.retention(b, book, linked, d.clock())
    summary = d.run(live=live)
    for x in summary["items"]:
        out("  " + " · ".join(str(v) for v in x.values() if v))
    if live:
        if book.state("hosting-dirty"):
            d.clear()
        for item, window in analytics.checkpoints(b, book, d.connector, d.clock()):
            out(f"  measured {item} at {window}")
        analytics.accounts(b, book, d.connector, linked, d.clock())
    out(f"{'run' if live else 'rehearsal'} {b.slug} {summary['at']} · {len(summary['items'])} item(s)")
    return summary


def crash(b, exc):
    """A scheduled run that fails must not fail in silence. At most one alert every six hours."""
    stamp = b.folder / "run-alerted"
    if not stamp.exists() or time.time() - stamp.stat().st_mtime > 6 * 3600:
        core.atomic(stamp, core.iso())
        health.notify(f"{b.name}: the scheduled check failed", clean(exc))


def show_steps(b, book, store):
    todo, first = onboarding.steps(b, book, store), True
    print(f"{b.name} ({b.slug})")
    for s in todo:
        print(f"  {'done' if s['done'] else 'todo'}  {s['what']}" + ("" if s["done"] else f"  [{s['who']}]"))
    for s in todo:
        if not s["done"] and first:
            print(f"\nNext, by the {s['who']}: {s['what']}\n  distribution_studio.py {s['how']}")
            first = False
    if first:
        print("\nReady. Approved posts go out at their times.")


def show_board(b, book, store, only, verbose, run_qc):
    board = publish.Distributor(b, book, store, host=object()).board(only, run_qc=run_qc)
    count = Counter(s["state"] for s in board)
    print(f"{b.name}: " + (" · ".join(f"{count[k]} {k}" for k in publish.STATUSES if count[k]) or "no posts"))
    why = control.stopped(b)
    print(why or "Publishing: " + (", ".join(c["id"] for c in content.collections(b) if control.launched(b, book, c["id"])) or "off"))
    for s in board:
        when = f"{s['slot']:%a %d %b %H:%M}" if s["slot"] else "no date"
        print(f"  {s['piece']['id']:<28} {when:<17} {s['state']}")
        if verbose and not s["entry"]:
            for x in s["info"]["problems"]:
                print("      fix:   " + x)
            for x in s["info"]["waiting"]:
                print("      needs: " + x)


def parser():
    ap = argparse.ArgumentParser(prog="distribution_studio.py", description=HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", metavar="COMMAND")

    def cmd(command, /, *args, brand=True, **options):
        s = sub.add_parser(command)
        if brand:
            s.add_argument("brand")
        for a in args:
            s.add_argument(a)
        for k, v in options.items():
            s.add_argument("--" + k.replace("_", "-"), **v)
        return s
    text, need, flag, many = {"default": ""}, {"required": True}, {"action": "store_true"}, {"nargs": "+", "default": []}
    cmd("brands", brand=False)
    cmd("next")
    cmd("check", qc=flag).add_argument("what", nargs="?")
    sub.choices["check"].add_argument("-v", "--verbose", action="store_true")
    cmd("doctor", live=flag)
    cmd("report").add_argument("collection", nargs="?")
    cmd("init", name=need, youtube=text, instagram=text, root=dict(many, required=True), output=need, timezone=text, language=text, like=text,
        slots=many, days=many, contact=text, hosting_account=text, no_audio=text, no_facts=text)
    cmd("set").add_argument("change", nargs="+")
    cmd("pages", deploy=flag)
    cmd("link", client_json=text).add_argument("platform", choices=sorted(link.LINKERS))
    cmd("import-collection", folder=text, id=text, title=text, manifest=text, base=text)
    s = cmd("approve", by=need, words=need)
    s.add_argument("gate", choices=approvals.GATES)
    s.add_argument("target", nargs="+")
    s = cmd("withdraw", by=need)
    s.add_argument("gate", choices=approvals.GATES)
    s.add_argument("target")
    cmd("calendar", "collection", start=need, save=flag)
    cmd("move", "item", "date", "time")
    cmd("run")
    cmd("rehearse")
    cmd("autorun").add_argument("switch", choices=("on", "off"))
    cmd("launch", "collection", by=dict(default="founder"))
    cmd("revoke", "collection", by=dict(default="not named"))
    for name in ("stop", "clear-stop"):
        s = cmd(name, brand=False, all=flag, why=text)
        s.add_argument("brand", nargs="?")
    cmd("pause", "scope", by=dict(default="not named"), why=text)
    cmd("resume", "scope", by=need, words=need)
    cmd("retire", "piece", by=need, words=need)
    cmd("release", "piece", by=need, words=need)
    cmd("clear-copyright", "piece", by=need, words=need)
    cmd("disconnect").add_argument("platform", choices=sorted(link.LINKERS))
    cmd("protect", profile=need)
    s = cmd("migrate", profile=text, ledger=text, name=text, timezone=text, root=many, output=text, slots=many, contact=text, hosting_account=text,
            old_schedule=many)
    s.add_argument("step", choices=("plan", "apply", "rollback"))
    return ap


def main(argv=None):
    ap = parser()
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 0
    try:
        return act(a) or 0
    except Stop as exc:
        print("Stopped: " + clean(exc), file=sys.stderr)
        return 2


def act(a):
    if a.cmd == "brands":
        return cmd_brands()
    if a.cmd == "init":
        b = onboarding.create(a.brand, name=a.name, youtube=a.youtube, instagram=a.instagram, roots=a.root, output=a.output, like=a.like,
                              timezone=a.timezone, language=a.language, slots=a.slots, days=a.days, contact=a.contact, account=a.hosting_account,
                              no_audio=a.no_audio, no_facts=a.no_facts)
        print(f"{b.name} is set up. Publishing is off.")
        a.cmd = "next"
    if a.cmd == "protect":
        ident = brands.protect(a.brand, legacy.identity_of(legacy.profile(a.profile)))
        print(f"Protected {a.brand}: " + ", ".join(sorted(ident)))
        return 0
    if a.cmd in ("stop", "clear-stop"):
        return cmd_stop(a)
    if a.cmd == "migrate" and a.step != "rollback":
        return cmd_migrate(a)
    try:
        b = brands.load(a.brand)
    except Stop:
        if a.cmd not in ("run", "pause", "revoke", "withdraw"):
            raise
        b = brands.load(a.brand, check=False)              # this brand is readable; another one is not. Holding still works
        if a.cmd == "run":
            with closing(ledger.Ledger(b.ledger_path)) as book:
                hold_only(b, book, credentials.Keychain(b.config["credentials"]["service"]))
            crash(b, "another brand's configuration cannot be read, so nothing is published")
            raise
    if a.cmd == "migrate":
        legacy.reversible(b)
        schedule.remove(b)
        print(f"Set aside in {legacy.rollback(b).name}. The old studio was never changed; its own schedule can run again.")
        return 0
    store = credentials.Keychain(b.config["credentials"]["service"])
    core.private_dir(b.folder)
    with closing(ledger.Ledger(b.ledger_path)) as book:
        return act_on(a, b, book, store)


def scope_of(b, book, scope, collection=False):
    """A mistyped name must fail, not look like a pause that worked. A broken collection file must not prevent a real one."""
    known = {e["item"] for e in book.events("Launch", "Import")}
    if not collection:
        known |= {"all", *b.accounts, *(h["item"] for h in book.history())}
    if scope in known:
        return
    try:
        for c in content.collections(b):
            known |= {c["id"]} | (set() if collection else {x["id"] for x in c["items"]} | {content.piece_id(x, n) for x in c["items"] for n in x["posts"]})
    except Stop as exc:
        raise Stop(f"NOTHING WAS CHANGED: {scope} could not be checked. Use {b.slug} all, or a platform. {exc}") from None
    if scope not in known:
        raise Stop(f"Nothing here is called {scope}. NOTHING WAS CHANGED. Use all, {', '.join(b.accounts)}, or an id shown by check")


def hold_only(b, book, store):
    """When a run is refused, videos already on YouTube must still be held. This can never set a date."""
    try:
        hold(b, book, store)
    except Exception as exc:                                 # noqa: BLE001  the reason for the refusal matters more
        print("Scheduled videos could not be checked: " + clean(exc))


def act_on(a, b, book, store):
    health.expire(b, book, core.now())
    if a.cmd in ("next", "check", "doctor", "report"):
        health.retention(b, book, credentials.linked(store), core.now())
    if a.cmd == "next":
        show_steps(b, book, store)
    elif a.cmd == "check":
        show_board(b, book, store, a.what, a.verbose, a.qc)
    elif a.cmd == "doctor":
        if a.live:
            health.check(b, book, publish.Distributor(b, book, store).connector, credentials.linked(store), alert=lambda *_: None, force=True)
        found = onboarding.diagnose(b, book, store)
        for ok, what, detail in found:
            print(f"  {'ok ' if ok else 'FIX'}  {what}" + (f": {detail}" if detail else ""))
        return 0 if all(ok for ok, *_ in found) else 1
    elif a.cmd == "report":
        print(analytics.report(b, book, a.collection))
    elif a.cmd == "set":
        changes = {}
        for x in a.change:
            key, eq, value = x.partition("=")
            if not eq:
                raise Stop("Write settings as KEY=VALUE")
            try:
                changes[key] = json.loads(value)
            except ValueError:
                changes[key] = value
        before = b.policy()
        b = onboarding.configure(b, changes)
        book.event("studio", "Settings", {"changed": sorted(changes), "policy": b.policy()})
        if b.policy() != before:
            print("Saved. The approval rules changed, so every launch must be authorized again.")
            return 0 if hold(b, book, store) else 1
        print("Saved.")
    elif a.cmd == "pages":
        site = hosting.pages(b)
        if a.deploy:
            publish.Distributor(b, book, store).clean_host()
            book.state("pages", {"digest": onboarding.pages_digest(b), "at": core.iso()})
            origin = hosting.Vercel(b).origin
            print("\n".join([origin, *(f"{origin}/{n}" for n in site if n != "index")]))
        else:
            folder = core.private_dir(b.folder / "pages-preview")
            for n, text in site.items():
                core.atomic(folder / f"{n}.html", text)
            print(f"Preview only, nothing is public: {folder}")
    elif a.cmd == "link":
        if a.platform == "youtube":
            if not a.client_json:
                raise Stop("Add --client-json FILE, the Desktop client from Google Cloud")
            link.google(b, store, a.client_json)
        else:
            link.instagram(b, store)
        book.event(a.platform, "Linked", {"id": b.accounts[a.platform]["id"]})
        book.state("withdrawn:" + a.platform, "")
    elif a.cmd == "import-collection":
        if a.manifest:
            doc = core.read(a.manifest)
            c = doc if doc.get("schema") == content.SCHEMA else legacy.convert(doc, a.base)
        else:
            if not a.folder or not a.id:
                raise Stop("Give --folder DIR and --id ID, or --manifest FILE")
            c = content.draft(b, a.folder, a.id, a.title)
        c = content.bring(b, book, c)
        print(f"{len(c['items'])} item(s) imported into {c['id']}. Media was only read.\nWrite the copy in {content.folder(b) / (c['id'] + '.json')}")
    elif a.cmd == "approve":
        for t in a.target:
            approvals.decide(b, book, a.gate, t, a.by, a.words)
            print(f"{approvals.GATES[a.gate]} recorded for {t}")
    elif a.cmd == "withdraw":
        if (a.gate, a.target) not in approvals.decisions(book):
            raise Stop(f"NOTHING WAS CHANGED: {a.target} has no {a.gate} approval. Creative, audio and facts belong to an item; metadata to a post")
        approvals.withdraw(book, a.gate, a.target, a.by)
        print("Withdrawn.")
        return 0 if hold(b, book, store) else 1
    elif a.cmd == "calendar":
        cmd_calendar(a, b, book)
    elif a.cmd == "move":
        content.item(b, a.item)
        when = content.local(b, date.fromisoformat(a.date), a.time)
        if when <= core.now():
            raise Stop("That time has passed")
        place(book, a.item, when)
        print(f"{a.item}: {when:%a %d %b %Y %H:%M %Z}")
    elif a.cmd in ("run", "rehearse"):
        try:
            with only_one(b):
                tick(b, book, store, live=a.cmd == "run")
        except core.Busy:
            raise                                            # that run does the work, and a hold here would trip over it
        except Exception as exc:
            if a.cmd == "run":
                hold_only(b, book, store)
                crash(b, exc)
            raise
    elif a.cmd == "autorun":
        if a.switch == "on":
            schedule.install(b)
            print("On, every ten minutes. It sends only approved posts of an authorized launch.")
        else:
            schedule.remove(b)
            print("Off. Videos already scheduled on YouTube still publish at their time; use stop to hold them.")
    elif a.cmd == "launch":
        content.collection(b, a.collection)
        legacy.guard(b, book, strict=True)
        show_board(b, book, store, a.collection, False, False)
        phrase = "PUBLISH " + b.slug.upper()
        confirm(f"Approved posts go public on {', '.join('@' + x['handle'] for x in b.accounts.values())} at their times. Type {phrase} to authorize: ", phrase)
        control.launch(b, book, a.collection, a.by, phrase)
        print(f"Publishing is authorized for {a.collection}.")
    elif a.cmd in ("revoke", "pause"):
        scope_of(b, book, a.collection if a.cmd == "revoke" else a.scope, collection=a.cmd == "revoke")
        control.revoke(book, a.collection, a.by) if a.cmd == "revoke" else control.pause(book, a.scope, a.by, a.why)
        print("Publishing is off." if a.cmd == "revoke" else f"Paused: {a.scope}")
        return 0 if hold(b, book, store) else 1
    elif a.cmd == "resume":
        control.named(a.by, a.words)
        if a.scope not in control.pauses(book):
            raise Stop(f"{a.scope} is not paused. Paused now: " + (", ".join(control.pauses(book)) or "nothing"))
        control.resume(book, a.scope, f"{a.by}: {a.words}")
        print(f"Resumed: {a.scope}")
    elif a.cmd == "release":
        with only_one(b):
            publish.Distributor(b, book, store).release(a.piece, a.by, a.words)
        print("Released and paused. Give it a new date, then resume it.")
    elif a.cmd == "retire":
        with only_one(b):
            publish.Distributor(b, book, store).retire(a.piece, a.by, a.words)
        print("Retired. Delete the old upload in YouTube Studio: while it exists, the new cut counts as a duplicate.")
    elif a.cmd == "clear-copyright":
        control.named(a.by, a.words)
        if not (book.entry(a.piece) or {}).get("remote"):
            raise Stop("First let the private upload finish and check it in YouTube Studio")
        book.state("copyright:" + a.piece, {"by": a.by, "words": a.words, "at": core.iso()})
        book.event(a.piece, "Copyright cleared", {"by": a.by, "words": a.words})
        print("Recorded.")
    elif a.cmd == "disconnect":
        confirm(f"This removes {b.name}'s {a.platform} login and its readings. Type {b.slug} to confirm: ", b.slug)
        for c in content.collections(b):
            control.revoke(book, c["id"], "founder")
        if not hold(b, book, store):
            raise Stop("The login was kept, because it is the only way to hold those videos. Make them private in YouTube Studio, then try again")
        store.remove(a.platform)
        book.forget(network=a.platform)
        health.clear_reports(b)
        book.event(a.platform, "Disconnected", {})
        print("Removed. Also remove the app's access in the platform's own settings. The record of what was published stays.")
    return 0


def place(book, item, when):
    book.state("slot:" + item, {"date": when.date().isoformat(), "time": f"{when:%H:%M}"})
    book.event(item, "Schedule", {"date": when.date().isoformat(), "time": f"{when:%H:%M}"})


def cmd_calendar(a, b, book):
    if date.fromisoformat(a.start) < core.now().astimezone(b.tz).date():
        raise Stop("That day has passed")
    c = content.collection(b, a.collection)
    c["items"] = [x for x in c["items"] if not any(book.entry(content.piece_id(x, n)) for n in x["posts"])]
    dates = content.plan(b, c, a.start, after=core.now())
    names = {x["id"]: x["title"] for x in c["items"]}
    for item, when in dates:
        print(f"  {when:%a %d %b %Y %H:%M}  {item}  {names[item]}")
        if a.save:
            place(book, item, when)
    print("Saved. Nothing goes out without approvals and a launch." if a.save else "A draft. Add --save to use it.")


def hold(b, book, store):
    """Videos already on YouTube publish by themselves, so a stop has to pull them back."""
    done, lost, gone = publish.Distributor(b, book, store).hold_all()
    if done:
        print("Made private on YouTube: " + ", ".join(done))
    if gone:
        print("YouTube says these were deleted, so there was nothing to hold. Check in YouTube Studio: " + ", ".join(gone))
    for x in lost:
        print("COULD NOT HOLD, make it private in YouTube Studio now: " + x)
    return not lost


def cmd_brands():
    root = core.home()
    if control.global_file(root).exists():
        print("EMERGENCY STOP for all brands is on")
    for slug in brands.slugs():
        try:
            b = brands.load(slug)
            with closing(ledger.Ledger(b.ledger_path)) as book:
                on = [c["id"] for c in content.collections(b) if control.launched(b, book, c["id"])]
            print(f"  {slug:<20} " + (control.stopped(b) or ("publishing " + ", ".join(on) if on else "publishing off")))
        except Stop as exc:
            print(f"  {slug:<20} FIX: {clean(exc)}")
    for slug in brands.protected():
        if slug not in brands.slugs():
            print(f"  {slug:<20} existing studio, outside this engine")
    if not brands.slugs() and not brands.protected():
        print("No brands yet. Start with: init BRAND --name NAME ...")
    return 0


def cmd_stop(a):
    if bool(a.all) == bool(a.brand):
        raise Stop("Name one brand, or use --all")
    root = core.private_dir(core.home())
    files = [control.global_file(root)] if a.all else [brands.folder(a.brand) / "EMERGENCY-STOP"]
    if a.brand and not (brands.folder(a.brand) / "brand.json").is_file():
        raise Stop(f"No brand called {a.brand}")
    if a.cmd == "clear-stop":
        confirm("Type RESUME to lift the emergency stop: ", "RESUME")
        files[0].unlink(missing_ok=True)
        print("Lifted.")
        return 0
    control.stop(files[0], "founder", a.why)                 # the file first: it works even if everything below fails
    print("EMERGENCY STOP is on. Nothing new can be sent.")
    fine = True
    for slug in brands.slugs() if a.all else [a.brand]:
        try:
            b = brands.load(slug, check=False)
            with closing(ledger.Ledger(b.ledger_path)) as book:
                book.event("studio", "EmergencyStop", {"why": a.why, "all": bool(a.all)})
                fine &= hold(b, book, credentials.Keychain(b.config["credentials"]["service"]))
        except Exception as exc:                             # noqa: BLE001  one broken brand must not hide the others
            fine = False
            print(f"{slug}: the stop is on, but its scheduled videos could not be checked: {clean(exc)}")
    outside = [s for s in brands.protected() if s not in brands.slugs()] if a.all else []
    if outside:
        print("NOT covered, stop these in their own studios: " + ", ".join(outside))
    return 0 if fine else 1


def cmd_migrate(a):
    if not (a.profile and a.ledger):
        raise Stop("Give the old studio's --profile and --ledger files")
    c = legacy.configure(legacy.profile(a.profile), a.brand, name=a.name or a.brand, timezone=a.timezone, roots=a.root, output=a.output,
                         slots=a.slots or ["18:00"], contact=a.contact, account=a.hosting_account, schedules=a.old_schedule, db=Path(a.ledger).absolute())
    p = legacy.plan(c, a.ledger)
    f = p["ledger"]
    print(f"Ledger intact: {f['events']} events, {f['permissions']} permissions, {f['decisions']} approvals, posts " + (", ".join(f"{v} {k}" for k, v in f["posts"].items()) or "none"))
    for x in p["blockers"]:
        print("  in the way: " + x)
    if a.step == "apply":
        legacy.apply(c, a.ledger)
        print("Copied with publishing off. The old studio is unchanged. Turn its schedule off before this one runs.")
    elif not p["blockers"]:
        print("Nothing stands in the way. Nothing was written.")
    return 0 if a.step == "apply" or not p["blockers"] else 1
