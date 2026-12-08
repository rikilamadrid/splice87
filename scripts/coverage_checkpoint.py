#!/usr/bin/env python3
"""Check named proof evidence against current media and explicit retrieval blockers."""
import argparse
from fractions import Fraction
from functools import lru_cache, partial
from html import escape
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze_footage import picture_table, window_report

CHANNELS = frozenset({"photo_library", "camera_archive", "published_archive", "prior_index"})


def media_path(root, value):
    if not isinstance(value, str) or not value.strip() or Path(value).is_absolute():
        raise ValueError("use a media path relative to the approved working root")
    path = (root / value).resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError("media must resolve inside the approved working root")
    return path


def has_text(value):
    return isinstance(value, str) and bool(value.strip())


def source_video(path):
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "V:0", "-show_entries",
         "stream=width,height", "-of", "json", str(path)],
        capture_output=True, text=True, timeout=30, check=True,
    )
    stream = json.loads(probe.stdout)["streams"][0]
    if stream["width"] <= 0 or stream["height"] <= 0:
        raise ValueError("the video stream has no usable dimensions")
    return picture_table(path), [stream["width"], stream["height"]]


def video_window(path, start, end, probe=source_video):
    table, size = probe(path)
    window = window_report(table, Fraction(str(start)), Fraction(str(end)))
    return {"duration": float(table["video_end"]) if table["video_end"] is not None else None,
            "size": size, "first_picture": window["first"], "last_picture": window["last"]}


def verify_proof(path):
    sample = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(path),
         "-map", "0:V:0", "-frames:v", "1", "-vf", "scale=32:18", "-pix_fmt", "gray",
         "-f", "rawvideo", "-"],
        capture_output=True, timeout=30, check=True,
    )
    if len(sample.stdout) != 32 * 18:
        raise ValueError("the proof has no decodable picture")


def check(root, entries, decode=None):
    root = root.resolve(strict=True)
    if decode is None:
        decode = partial(video_window, probe=lru_cache(maxsize=2)(source_video))
    reports = []
    ids = set()
    for entry in entries:
        label = entry.get("id")
        try:
            if not has_text(label) or label in ids:
                raise ValueError("missing or duplicate evidence id")
            ids.add(label)
            status = entry.get("status")
            if status == "blocked":
                outcomes = entry.get("attempts", {})
                if not isinstance(outcomes, dict) or set(outcomes) != CHANNELS or not all(
                    isinstance(value, str) and value.strip() for value in outcomes.values()
                ):
                    raise ValueError("record the result for all four discovery surfaces")
                if not has_text(entry.get("blocker")):
                    raise ValueError("record a specific retrieval blocker")
                reports.append({"id": label, "status": status, "blocker": entry["blocker"]})
                continue
            if status != "recovered":
                raise ValueError("assign recovered or blocked")
            path = media_path(root, entry["media"])
            if not has_text(entry.get("source_basis")):
                raise ValueError("record how the source was attributed")
            start, end = entry["window"]
            if not all(type(value) in (int, float) and math.isfinite(value) for value in (start, end)):
                raise ValueError("window bounds must be finite source seconds")
            if not 0 <= start < end:
                raise ValueError("window requires nonnegative ascending bounds")
            report = {"id": label, "status": status, "window": [start, end]}
            report.update(decode(path, start, end))
            reports.append(report)
        except (OSError, ValueError, KeyError, TypeError, IndexError, OverflowError, subprocess.SubprocessError) as error:
            reports.append({"id": label, "status": "invalid", "issue": str(error)})
    return reports


def write_board(root, output, proof, entries, reports):
    parent = output.parent.resolve(strict=True)
    if not parent.is_relative_to(root):
        raise ValueError("place the board inside the approved working root")

    def player(path, window=None):
        url = quote(os.path.relpath(path, parent))
        if window:
            start, end = window
            url += f"#t={start:g},{end:g}"
        return (f'<video controls playsinline preload="none" src="{url}"></video>'
                f'<a href="{url}">Open video</a>')

    cards = []
    for entry, report in zip(entries, reports, strict=True):
        label = escape(report["id"])
        if report["status"] == "blocked":
            details = escape(report["blocker"])
        else:
            start, end = report["window"]
            details = f"{start:g}–{end:g} s · {escape(entry['source_basis'])}"
            details += player(media_path(root, entry["media"]), report["window"])
        cards.append(f"<li><h3>{label}</h3>{details}</li>")
    brand = Path(__file__).resolve().parents[1] / "docs" / "branding"
    tokens = (brand / "tokens.css").read_text(encoding="utf-8")
    inline_tokens = "\n".join(line for line in tokens.splitlines() if not line.startswith("@font-face"))
    mark = (brand / "symbol.svg").read_text(encoding="utf-8")
    document = (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<title>Creative checkpoint · SPLICE87</title>'
        '<style>' + inline_tokens +
        'body{margin:0 auto;padding:2rem 1rem;max-width:60rem;font:1rem/1.5 var(--s87-font-text);'
        'color:var(--s87-text);background:var(--s87-bg)}h1,h2,h3{line-height:1.15}'
        'header{display:flex;align-items:center;gap:.75rem;font:1rem var(--s87-font-mono)}'
        'header svg{width:3rem;height:3rem}a{color:var(--s87-accent-text)}'
        'video{display:block;width:100%;max-height:65vh;background:var(--s87-darkroom);'
        'margin:.75rem 0}li{padding-bottom:1rem}</style>'
        '<main><header><span aria-hidden="true">' + mark + '</span>SPLICE87</header>'
        '<h1>Creative checkpoint</h1>'
        '<p>Review story, picture, titles and sound in the proof. Source windows and retrieval blockers follow.</p>'
        + player(proof)
        + '<h2>Footage evidence</h2><ul>' + "".join(cards) + '</ul></main></html>\n'
    )
    with (parent / output.name).open("x", encoding="utf-8") as handle:
        handle.write(document)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="authoritative working directory")
    parser.add_argument("--manifest", type=Path, required=True, help="private JSON evidence manifest")
    parser.add_argument("--board", type=Path, help="new local HTML review board, relative to the working root")
    parser.add_argument("--proof", help="proof export relative to the working root, required with --board")
    args = parser.parse_args()
    if bool(args.board) != bool(args.proof):
        parser.error("--board and --proof must be used together")
    try:
        root = args.root.resolve(strict=True)
        entries = json.loads(args.manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        parser.error(str(error))
    if not isinstance(entries, list) or not entries or not all(isinstance(row, dict) for row in entries):
        parser.error("manifest must contain a nonempty array of evidence records")
    reports = check(root, entries)
    print(json.dumps(reports, indent=2))
    if any(row["status"] == "invalid" for row in reports):
        return 2
    if args.board:
        try:
            proof = media_path(root, args.proof)
            verify_proof(proof)
            write_board(root, root / args.board, proof, entries, reports)
        except subprocess.SubprocessError:
            parser.error("could not decode the proof picture")
        except (OSError, ValueError) as error:
            parser.error(str(error))
    return 1 if any(row["status"] == "blocked" for row in reports) else 0


if __name__ == "__main__":
    sys.exit(main())
