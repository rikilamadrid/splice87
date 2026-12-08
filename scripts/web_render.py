#!/usr/bin/env python3
"""SPLICE87 optional procedural web backend: HTML pages rendered frame by frame into editable graphics.

It complements the Swift renderer (motion_kit.py) and Adobe; it never replaces them, and nothing else in SPLICE87
needs it. Needs node, playwright-core (`npm ci --prefix scripts/web`, pinned in scripts/web/package.json) and a
browser already on this Mac (Google Chrome, or a Playwright Chromium cache). Nothing downloads a browser.

  web_render.py check [--json]                         node, playwright-core and a browser; exit 3 with the install hint
  web_render.py stills PAGE T [T ...] --out DIR [--size WxH] [--q 'k=v&..'] [--alpha]
  web_render.py render PAGE --out OUT_DIR [--fps 30] [--size WxH] [--q ...] [--alpha] [--seq-in S] [--no-readcheck]
  web_render.py events PAGE [--q ...] [--out events.json] [--timeline TL.json]
  web_render.py readcheck PAGE [--q ...] [--size WxH] [--step 0.04] [--safe 0.05] [--json]

PAGE is a folder holding index.html or an .html file; an http(s) URL only with --allow-remote. Pages are untrusted code:
Chrome runs sandboxed, a local page is served on loopback from its own folder only (nothing outside it, symlinks
included), and every other request is blocked (no network, no file:// reads; fonts must be local). A remote page can
reach only its own origin. The runner runs in its own process group; a timeout stops node, Chrome and ffmpeg together. The page contract: window.READY, window.render(t)
(deterministic, frame-independent), window.DUR, window.EV (timed events), window.TEXTS(t) (text boxes on screen).

render writes OUT_DIR/<name>.mov (ProRes 4444 with alpha when --alpha, the page drawn over a transparent background;
otherwise ProRes 422 HQ), manifest.json, events.json (window.EV as an av_timeline, see references/creative-lab/
timeline.md) and package.json (a native_build package spec in the same shape motion_kit writes: a graphics_layers entry
with role gfx, so it imports into Premiere / After Effects like kit graphics). It refuses a non-empty OUT_DIR (bump
_vNN), passes the storage gate and claims its space in the shared resource ledger for the length of the render.

readcheck samples TEXTS(t) and applies motion_lifecycle.reading_time (1.0 s + 0.3 s a word, the one reading-time rule
across SPLICE87) to the first continuous stretch each text is fully inside the frame. It also reports text that leaves
the frame (never fully visible) and text outside the title-safe area (--safe, 5 % a side by default). Boxes marked
pass: true are listed, not timed. Exit 0 pass, 1 problems, 2 not checked (no TEXTS or no text at all).
"""
import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import av_timeline  # noqa: E402
import motion_lifecycle as life  # noqa: E402

WEB = HERE / "web"
RUNNER = WEB / "render.mjs"
BACKEND_VERSION = "1"
INSTALL_HINT = ("optional procedural web backend not available. It needs node (>= 20), playwright-core "
                "(npm ci --prefix scripts/web) and Google Chrome or an existing Playwright Chromium; nothing downloads a "
                "browser. Every other SPLICE87 feature works without it.")
EXIT_UNAVAILABLE = 3


class WebError(RuntimeError):
    pass


class Unavailable(WebError):
    pass


# ---------------------------------------------------------------- environment
def node_bin():
    return os.environ.get("SPLICE_WEB_NODE") or shutil.which("node")


def check_env(launch=True, run=True):
    """-> {ok, node, node_version, playwright_core, browser, problems}. launch=False skips starting the browser;
    run=False runs no program at all (node_version stays None; doctor without --deep)."""
    res = {"ok": False, "node": None, "node_version": None, "playwright_core": None, "browser": None, "problems": []}
    node = node_bin()
    if not node or not Path(node).exists() and not shutil.which(node):
        res["problems"].append("node not found (install Node.js 20 or newer)")
        return res
    res["node"] = node
    if run:
        try:
            v = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=20)
            res["node_version"] = v.stdout.strip()
        except (OSError, subprocess.SubprocessError) as e:
            res["problems"].append(f"node does not run: {e}")
            return res
    pkg = WEB / "node_modules" / "playwright-core" / "package.json"
    if not pkg.is_file():
        res["problems"].append("playwright-core not installed: npm ci --prefix scripts/web")
        return res
    res["playwright_core"] = json.loads(pkg.read_text()).get("version")
    if not shutil.which("ffmpeg"):
        res["problems"].append("ffmpeg not found (needed for render)")
    if launch:
        try:
            res["browser"] = run_node("probe", {}, timeout=90)
        except Unavailable as e:
            res["problems"].append(str(e))
            return res
        except WebError as e:
            res["problems"].append(f"browser probe failed: {e}")
            return res
    res["ok"] = not res["problems"]
    return res


def available():
    """True when the whole backend runs here (used by the tests to skip cleanly)."""
    try:
        return check_env(launch=True)["ok"]
    except Exception:  # noqa: BLE001 - a probe must never raise
        return False


LAST_RUN = {"pid": None}


def _stop_group(p, grace=6.0):
    """SIGTERM the runner's process group (node closes Chrome and kills ffmpeg), then SIGKILL whatever is left."""
    for sig, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, 2.0)):
        try:
            os.killpg(p.pid, sig)
        except (ProcessLookupError, PermissionError):
            break
        try:
            p.communicate(timeout=wait)
            break
        except subprocess.TimeoutExpired:
            continue


def run_node(cmd, opts, timeout=1800):
    node = node_bin()
    if not node:
        raise Unavailable(INSTALL_HINT)
    try:                                   # its own process group, so a timeout takes node, Chrome and ffmpeg down
        p = subprocess.Popen([node, str(RUNNER), cmd, json.dumps(opts)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, cwd=str(WEB), start_new_session=True)
    except FileNotFoundError:
        raise Unavailable(INSTALL_HINT)
    LAST_RUN["pid"] = p.pid
    try:
        stdout, stderr = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _stop_group(p)
        raise WebError(f"the browser runner did not finish {cmd} within {timeout} s (stopped)")
    except BaseException:
        _stop_group(p)
        raise
    if p.returncode == EXIT_UNAVAILABLE:
        raise Unavailable(f"{stderr.strip()}\n{INSTALL_HINT}")
    if p.returncode:
        raise WebError((stderr or stdout).strip()[-2000:] or f"runner exit {p.returncode}")
    lines = [ln for ln in stdout.splitlines() if ln.strip()]
    if not lines:
        raise WebError("the browser runner printed nothing")
    return json.loads(lines[-1])


# ---------------------------------------------------------------- pages
def page_spec(page, q="", allow_remote=False):
    """A folder with index.html or an .html file -> {root, rel, query}: the runner serves only that folder on loopback
    and blocks every other request. An http(s) URL -> {url, allow_remote}, refused unless allow_remote."""
    s = str(page)
    q = (q or "").lstrip("?")
    if re.match(r"https?://", s):
        if not allow_remote:
            raise WebError(f"{page} is a remote page: pass --allow-remote to render untrusted remote content "
                           "(only its own origin will be reachable)")
        return {"url": s + (("&" if "?" in s else "?") + q if q else ""), "allow_remote": True}
    if s.startswith("file:"):
        raise WebError("give a local page as a folder or .html path, not a file:// URL")
    p = Path(s).expanduser().resolve()
    if p.is_dir():
        p = p / "index.html"
    if not p.is_file():
        raise WebError(f"no page at {page} (a folder with index.html, an .html file or an http(s) URL)")
    return {"root": str(p.parent), "rel": p.name, "query": q}


def page_name(page):
    s = str(page).rstrip("/")
    p = Path(s)
    return (p.parent.name if p.name == "index.html" else p.stem if p.suffix else p.name) or "page"


def page_hash(page):
    s = str(page)
    if re.match(r"https?://", s):
        return None
    p = Path(s).resolve()
    p = p / "index.html" if p.is_dir() else p
    return hashlib.sha256(p.read_bytes()).hexdigest()


def parse_size(s):
    m = re.fullmatch(r"(\d{2,5})x(\d{2,5})", s or "")
    if not m:
        raise WebError("--size must look like 1920x1080")
    w, h = int(m.group(1)), int(m.group(2))
    if w % 2 or h % 2:
        raise WebError("--size must be even in both directions (ProRes)")
    return w, h


# ---------------------------------------------------------------- commands
def stills(page, times, out_dir, size=(1920, 1080), q="", alpha=False, allow_remote=False):
    r = run_node("stills", {**page_spec(page, q, allow_remote), "w": size[0], "h": size[1], "times": [float(t) for t in times],
                            "out_dir": str(Path(out_dir).resolve()), "alpha": bool(alpha)})
    return r["files"]


def events(page, q="", size=(1920, 1080), allow_remote=False):
    """-> (raw {dur, ev}, av_timeline)."""
    r = run_node("info", {**page_spec(page, q, allow_remote), "w": size[0], "h": size[1]})
    raw = {"dur": r["dur"], "ev": r["ev"]}
    tl = av_timeline.from_web(raw, source=f"web:{page_name(page)}")
    return raw, tl


def analyse_texts(samples, w, h, step, safe=0.05):
    """TEXTS samples -> {seen, partial, unsafe, passing, problems}. The reading rule is motion_lifecycle.reading_time."""
    seen, partial, unsafe, passing = {}, {}, {}, {}
    sx, sy = w * safe, h * safe
    for s in samples:
        t = s["t"]
        vis = set()
        for b in s["boxes"]:
            key = (b["id"], b["text"])                  # new text under the same id is a new piece
            if b.get("pass"):
                passing.setdefault(key, {"id": b["id"], "text": b["text"], "t0": t})
                continue
            if not (b["x0"] >= -0.5 and b["y0"] >= -0.5 and b["x1"] <= w + 0.5 and b["y1"] <= h + 0.5):
                partial.setdefault(key, {"id": b["id"], "text": b["text"], "t0": t})
                continue
            if not (b["x0"] >= sx - 0.5 and b["y0"] >= sy - 0.5 and b["x1"] <= w - sx + 0.5 and b["y1"] <= h - sy + 0.5):
                unsafe.setdefault(key, {"id": b["id"], "text": b["text"], "t0": t,
                                        "box": [round(b[k], 1) for k in ("x0", "y0", "x1", "y1")]})
            vis.add(key)
            e = seen.setdefault(key, {"id": b["id"], "text": b["text"], "t0": t, "held": 0.0, "done": False})
            if not e["done"]:
                e["held"] = round(t + step - e["t0"], 6)
        for k, e in seen.items():
            if k not in vis:
                e["done"] = True                         # only the first continuous stretch counts
    problems = []
    for k, e in seen.items():
        words = len(e["text"].split())
        need = life.reading_time(words)
        e.update(words=words, need_s=round(need, 3), ok=e["held"] + 1e-6 >= need)
        e.pop("done", None)
        if not e["ok"]:
            problems.append({"kind": "short-hold", "id": e["id"], "text": e["text"],
                             "detail": f"readable for {e['held']:.2f} s from {e['t0']:.2f} s; {words} words need {need:.1f} s"})
    for k, e in partial.items():
        if k not in seen:
            problems.append({"kind": "outside-frame", "id": e["id"], "text": e["text"],
                             "detail": f"never fully inside the frame (first at {e['t0']:.2f} s)"})
    for k, e in unsafe.items():
        problems.append({"kind": "outside-safe", "id": e["id"], "text": e["text"],
                         "detail": f"outside the {safe * 100:g} % title-safe area at {e['t0']:.2f} s, box {e['box']}"})
    return {"seen": list(seen.values()), "partial": [e for k, e in partial.items() if k not in seen],
            "unsafe": list(unsafe.values()), "passing": list(passing.values()), "problems": problems}


def readcheck(page, q="", size=(1920, 1080), step=0.04, safe=0.05, allow_remote=False):
    r = run_node("texts", {**page_spec(page, q, allow_remote), "w": size[0], "h": size[1], "step": step})
    if r.get("no_texts"):
        return {"checked": False, "reason": "the page has no window.TEXTS(t); this is not a pass", "problems": []}
    res = analyse_texts(r["samples"], size[0], size[1], step, safe)
    if not (res["seen"] or res["partial"] or res["passing"]):
        return dict(res, checked=False, reason="window.TEXTS(t) never returned any text; this is not a pass")
    return dict(res, checked=True, rule="motion_lifecycle.reading_time: 1.0 s + 0.3 s a word", safe=safe, step=step)


def ffmpeg_args(fps, size, alpha, mov):
    enc = (["-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le", "-alpha_bits", "16"] if alpha else
           ["-c:v", "prores_ks", "-profile:v", "3", "-pix_fmt", "yuv422p10le"])
    return ["-y", "-v", "error", "-f", "image2pipe", "-c:v", "png", "-framerate", str(fps), "-i", "-",
            "-vf", f"scale={size[0]}:{size[1]}:flags=bicubic", *enc, "-vendor", "apl0", "-r", str(fps),
            *(["-metadata", f"comment=splice-web-tag={os.environ['SPLICE_WEB_TAG']}"] if os.environ.get("SPLICE_WEB_TAG") else []),
            str(mov)]


def render(page, out, fps=30, size=(1920, 1080), q="", alpha=False, seq_in=0.0, do_readcheck=True, log=print,
           allow_remote=False):
    import resource_ledger
    import storage
    import storage_plan
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        raise WebError(f"{out} is not empty: render into a new folder (bump _vNN) so a cached render in Premiere is "
                       "never replaced in place")
    spec = page_spec(page, q, allow_remote)
    info = run_node("info", {**spec, "w": size[0], "h": size[1]})
    dur = float(info["dur"] or 0)
    if not dur > 0:
        raise WebError(f"window.DUR must be a positive number of seconds (got {info['dur']!r})")
    name = out.name
    out.mkdir(parents=True, exist_ok=True)
    mov = out / f"{name}.mov"
    workload = "prores4444_alpha" if alpha else "prores422hq"
    try:
        storage.gate(out, "package", need_gb=max(0.1, dur * 0.05))
        est = storage_plan.estimate(workload, max(dur, 0.1), size[0], size[1], fps)
        need = int((est["output_bytes"] + est["scratch_bytes"]) * storage_plan.MARGIN)
        with contextlib.ExitStack() as stack:
            try:
                stack.enter_context(resource_ledger.claim("web_render", name, need, str(out)))
            except ValueError as e:
                raise WebError(f"not enough room to render {name} safely alongside other jobs: {e}")
            r = run_node("frames", {**spec, "w": size[0], "h": size[1], "fps": fps, "alpha": bool(alpha),
                                    "ffmpeg": ffmpeg_args(fps, size, alpha, mov)})
        raw = {"dur": dur, "ev": r.get("ev") or []}
        tl = av_timeline.from_web(raw, source=f"web:{name}")
        (out / "events.json").write_text(json.dumps(tl, indent=1))
        rc = readcheck(page, q, size, allow_remote=allow_remote) if do_readcheck else None
        warnings = []
        if rc and rc.get("checked") and rc["problems"]:
            warnings += [f"readcheck {p['kind']}: {p['id']} {p['detail']}" for p in rc["problems"]]
        elif rc and not rc.get("checked"):
            warnings.append(f"readcheck not run: {rc['reason']}")
        frames = r["frames"]
        man = {"backend": "web", "backend_version": BACKEND_VERSION, "component": page_name(page), "name": name,
               "page": str(page), "page_sha256": page_hash(page), "query": q or "", "size": list(size), "fps": fps,
               "frames": frames, "duration_s": round(frames / fps, 3), "page_dur_s": dur,
               "codec": "prores_4444_alpha" if alpha else "prores_422_hq", "alpha": bool(alpha),
               "movie": mov.name, "events": "events.json", "event_count": len(tl["events"]),
               "readcheck": None if rc is None else {"checked": rc.get("checked"), "problems": rc.get("problems", []),
                                                      "texts": len(rc.get("seen", []))},
               "renderer": {"browser": r.get("version"), "launched_by": r.get("how"),
                            "playwright_core": r.get("playwright_core"), "deterministic": "render(t) per frame; "
                            "software raster unless SPLICE_WEB_GPU=1; Math.random seeded"},
               "warnings": warnings, "honesty": {"generated": True, "assets": "page code only; no footage"}}
        (out / "manifest.json").write_text(json.dumps(man, indent=1))
        d = round(frames / fps, 4)
        pkg = {"note": f"native_build package spec for {name}: pass with --pkg; place seq_in/seq_out to taste",
               "graphics_layers": [{"file": mov.name, "role": "gfx", "z_order": 0, "seq_in": round(seq_in, 4),
                                    "seq_out": round(seq_in + d, 4), "src_in": 0, "src_out": d}]}
        (out / "package.json").write_text(json.dumps(pkg, indent=1))
        log(f"rendered {name}: {frames} frames, {d:.2f} s, {'ProRes 4444 + alpha' if alpha else 'ProRes 422 HQ'} -> {mov}")
        return man
    except BaseException:
        if out.exists() and not (out / "manifest.json").is_file():
            shutil.rmtree(out, ignore_errors=True)
        raise


# ---------------------------------------------------------------- CLI
def _print_readcheck(rc):
    if not rc.get("checked"):
        print(f"readcheck: NOT CHECKED — {rc['reason']}")
        return 2
    for e in rc["seen"]:
        print(f"{'OK ' if e['ok'] else 'BAD'} {e['id']:<16} at {e['t0']:.2f} s  {e['words']} words  need {e['need_s']:.2f} s"
              f"  held {e['held']:.2f} s  {json.dumps(e['text'][:32])}")
    for p in rc["problems"]:
        if p["kind"] != "short-hold":
            print(f"BAD {p['id']:<16} {p['kind']}: {p['detail']}")
    for e in rc["passing"]:
        print(f"--  {e['id']:<16} at {e['t0']:.2f} s  pass: true (not timed)")
    print(f"readcheck: {'OK' if not rc['problems'] else str(len(rc['problems'])) + ' problem(s)'}")
    return 1 if rc["problems"] else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Optional procedural web backend (node + playwright-core + local Chrome)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--json", action="store_true")
    s = sub.add_parser("stills")
    s.add_argument("page")
    s.add_argument("times", nargs="+", type=float)
    s.add_argument("--out", required=True)
    r = sub.add_parser("render")
    r.add_argument("page")
    r.add_argument("--out", required=True)
    r.add_argument("--fps", type=int, default=30)
    r.add_argument("--seq-in", type=float, default=0.0)
    r.add_argument("--no-readcheck", action="store_true")
    e = sub.add_parser("events")
    e.add_argument("page")
    e.add_argument("--out")
    e.add_argument("--timeline")
    k = sub.add_parser("readcheck")
    k.add_argument("page")
    k.add_argument("--step", type=float, default=0.04)
    k.add_argument("--safe", type=float, default=0.05)
    k.add_argument("--json", action="store_true")
    for p in (s, r, e, k):
        p.add_argument("--q", default="", help="query string passed to the page (k=v&k2=v2)")
        p.add_argument("--allow-remote", action="store_true", help="accept an http(s) page (untrusted remote content)")
        p.add_argument("--size", default="1920x1080")
    for p in (s, r):
        p.add_argument("--alpha", action="store_true", help="transparent background (ProRes 4444 with alpha)")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "check":
            res = check_env()
            if a.json:
                print(json.dumps(res, indent=1))
            else:
                b = res.get("browser") or {}
                print(f"node {res['node_version'] or 'missing'}; playwright-core {res['playwright_core'] or 'missing'}; "
                      f"browser {b.get('version') or 'missing'} ({b.get('how') or '-'})")
                for p in res["problems"]:
                    print(f"  problem: {p}")
            if not res["ok"]:
                print(INSTALL_HINT, file=sys.stderr)
                return EXIT_UNAVAILABLE
            return 0
        size = parse_size(a.size)
        if a.cmd == "stills":
            for f in stills(a.page, a.times, a.out, size, a.q, a.alpha, a.allow_remote):
                print(f)
            return 0
        if a.cmd == "render":
            man = render(a.page, a.out, a.fps, size, a.q, a.alpha, a.seq_in, not a.no_readcheck,
                         allow_remote=a.allow_remote)
            for w in man["warnings"]:
                print(f"  warning: {w}", file=sys.stderr)
            return 0
        if a.cmd == "events":
            raw, tl = events(a.page, a.q, size, a.allow_remote)
            if a.timeline:
                Path(a.timeline).write_text(json.dumps(tl, indent=1))
            text = json.dumps(raw, indent=1)
            if a.out:
                Path(a.out).write_text(text)
                print(f"events {len(raw['ev'])}, dur {raw['dur']} -> {a.out}")
            else:
                print(text)
            return 0
        if a.cmd == "readcheck":
            rc = readcheck(a.page, a.q, size, a.step, a.safe, a.allow_remote)
            if a.json:
                print(json.dumps(rc, indent=1))
                return 2 if not rc.get("checked") else 1 if rc["problems"] else 0
            return _print_readcheck(rc)
    except Unavailable as e:
        print(f"web_render: {e}", file=sys.stderr)
        return EXIT_UNAVAILABLE
    except WebError as e:
        print(f"web_render: {e}", file=sys.stderr)
        return 2
    except Exception as e:  # storage refusals and the like
        if type(e).__name__ == "StorageRefused":
            print(f"web_render: {e}", file=sys.stderr)
            return 2
        raise
    return 0


if __name__ == "__main__":
    sys.exit(main())
