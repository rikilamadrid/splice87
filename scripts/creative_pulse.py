#!/usr/bin/env python3
"""SPLICE87 creative pulse: an on-demand, bounded refresh of the creative references. No daemon, no schedule.

Standard library only. See references/creative-pulse.md.

  creative_pulse.py status             dates of the creative library, the reference study and the private pulse log;
                                       says whether a refresh is due (more than 90 days since the latest)
  creative_pulse.py plan               the bounded worklist for one refresh
  creative_pulse.py log --note TEXT    append a dated line to FILM_EDITOR_HOME/research/pulse-log.md (private)

Dates are read from the first lines of references/creative-library.md ("checked 2026-11-27") and the study
("December 2026"), and from the `## YYYY-MM-DD` headings of the pulse log. Exit 0 always for status and plan.
"""
import argparse
import datetime
import os
from pathlib import Path
import re
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from splice_home import data_home  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
LIBRARY = ROOT / "references" / "creative-library.md"
STUDY = ROOT / "references" / "research" / "reference-study-documentary-explainers.md"
DUE_DAYS = 90
MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                      "september", "october", "november", "december"], 1)}
ISO = re.compile(r"\b(20\d\d)-(\d\d)-(\d\d)\b")
MONTH_YEAR = re.compile(r"\b(" + "|".join(MONTHS) + r")\s+(20\d\d)\b", re.I)


def home():
    return data_home()


def pulse_log():
    return home() / "research" / "pulse-log.md"


def header_date(path, lines=12):
    """The first date in the first lines of a file: ISO, else 'Month YYYY' (the 1st of it), else None."""
    if not path.exists():
        return None
    head = "\n".join(path.read_text(encoding="utf-8").splitlines()[:lines])
    m = ISO.search(head)
    try:
        if m:
            return datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        m = MONTH_YEAR.search(head)
        if m:
            return datetime.date(int(m.group(2)), MONTHS[m.group(1).lower()], 1)
    except ValueError:
        pass
    return None


def log_date():
    path = pulse_log()
    if not path.exists():
        return None
    dates = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            m = ISO.search(line)
            if m:
                try:
                    dates.append(datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
                except ValueError:
                    pass
    return max(dates) if dates else None


def status(today=None):
    today = today or datetime.date.today()
    found = {"creative library": header_date(LIBRARY), "reference study": header_date(STUDY),
             "pulse log": log_date()}
    known = [d for d in found.values() if d]
    latest = max(known) if known else None
    age = (today - latest).days if latest else None
    due = latest is None or age > DUE_DAYS
    return {"dates": found, "latest": latest, "age_days": age, "due": due}


def format_status(st):
    lines = [f"  {k:<17}{v.isoformat() if v else 'no date found'}" for k, v in st["dates"].items()]
    if st["latest"] is None:
        verdict = "refresh due: no dated reference found"
    elif st["due"]:
        verdict = f"refresh due: latest is {st['age_days']} days old (limit {DUE_DAYS})"
    else:
        verdict = f"not due: latest is {st['age_days']} days old (limit {DUE_DAYS})"
    return "\n".join(lines + [verdict, "no schedule is set; refresh only when the director asks."])


PLAN = """creative pulse: one bounded refresh (stop when the three parts are done; more is hoarding)

1. VERIFY 2 existing references (max 2)
   Pick the two oldest entries in references/creative-library.md or the study. Open each source again: is it still
   up, is the claim still true, is the measurement still what you see? Mark each "still valid", "changed: <what>" or
   "gone". Fix or retire; do not leave a stale claim.

2. ADD at most 3 new references, OUTSIDE the usual circle
   Look in: documentary, travel, short-form, motion design, cartography, music videos, typography, music supervision,
   sound design. Prefer a field you have not studied this quarter. Each gets one entry: what it does, one
   timestamped moment, and what transfers (or "does not transfer: <why>"). No bookmark lists.

3. TURN at most 2 discoveries into cards or capabilities
   A card (references/techniques/, with its Use when / Leave out when) or a build capability (a motion_kit
   component, a renderer property, a script). If nothing earns it, turn nothing into anything and say so.

LABEL EVIDENCE, every claim, with a date:
  [obs]   observed: you watched it and saw it (give the timestamp)
  [meas]  measured: a tool or a count produced the number (say which)
  [inf]   inferred: your reading of why; say it is a guess
Enduring principles (story, rhythm, sound, honesty) outrank passing trends; record a trend as a trend, dated.

Then: creative_pulse.py log --note "what changed, in one line"
"""


def log(note):
    path = pulse_log()
    path.parent.mkdir(parents=True, exist_ok=True)
    today = datetime.date.today().isoformat()
    new = not path.exists()
    with path.open("a", encoding="utf-8") as f:
        if new:
            f.write("# Creative pulse log (private)\n\n")
        f.write(f"## {today}\n{note.strip()}\n\n")
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("plan")
    p = sub.add_parser("log")
    p.add_argument("--note", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "status":
        print(format_status(status()))
    elif a.cmd == "plan":
        print(PLAN)
    else:
        print(f"logged in {log(a.note)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
