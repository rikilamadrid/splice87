#!/usr/bin/env python3
"""Regression tests for the production capabilities added in 1.1.0. Standard library (+ ffmpeg where noted).

Synthetic media only (ffmpeg testsrc2/sine/color, generated in a temporary folder and deleted) and synthetic
JSON fixtures. No Premiere, no harness, no network: the VLM server is a mock bound to 127.0.0.1 on a free port.
macOS-only Swift tools are type-checked only where swiftc exists.

    python3 tests/test_production.py            # all cases
    python3 tests/test_production.py -k render  # cases whose name contains "render"
"""
import contextlib
import importlib.util
import io
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import os
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fe_testkit import ModuleEnv, cases_testcase  # noqa: E402
# storage gate: tests are not a low-disk production. Applied while the tests run, never at import (fe_testkit)
ENV = ModuleEnv(FILM_EDITOR_STORAGE_POLICY=os.environ.get("FILM_EDITOR_STORAGE_POLICY") or str(Path(__file__).resolve().parent / "fixtures" / "storage-policy-tests.json"))
ENV.install(globals())

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
CASES = []
HAVE_FF = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


class Skip(Exception):
    pass


def case(fn):
    CASES.append(fn)
    return fn


def needs_ffmpeg():
    if not HAVE_FF:
        raise Skip("ffmpeg/ffprobe not on PATH")


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run(*cmd, cwd=None):
    p = subprocess.run([sys.executable, "-I", *map(str, cmd)], capture_output=True, text=True, cwd=cwd, timeout=600)
    return p.returncode, p.stdout + p.stderr


def ff(*args):
    p = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str, args)], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr[-800:]


def clip(path, w, h, seconds, fps=30, tone=440, vol_db=-6, pattern="testsrc2"):
    ff("-f", "lavfi", "-i", f"{pattern}=size={w}x{h}:rate={fps}:duration={seconds}",
       "-f", "lavfi", "-i", f"sine=frequency={tone}:sample_rate=48000:duration={seconds}",
       "-af", f"volume={vol_db + 18}dB", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
       "-g", "15", "-c:a", "aac", "-ac", "2", "-shortest", path)
    return str(path)


# ---------------------------------------------------------------- edit_build

def build_fixture(t):
    a = clip(t / "a.mp4", 640, 360, 6)
    b = clip(t / "b.mp4", 360, 640, 4, tone=660)
    card = t / "card.mov"
    ff("-f", "lavfi", "-i", "color=c=white:s=640x360:r=30:d=2", "-c:v", "libx264", "-pix_fmt", "yuv420p", card)
    music = t / "music.wav"
    ff("-f", "lavfi", "-i", "sine=frequency=220:sample_rate=48000:duration=20", "-ac", "2", music)
    intent = {
        "name": "Synthetic YT v001", "size": [640, 360], "fps": 30, "peak_ceiling_db": -3, "card_track": 4,
        "media": {"A": a, "B": b},
        "chapters": [{"name": "One",
                      "music": {"path": str(music), "gain_db": -10, "offset": 0.5, "fade_out": 1.0},
                      "items": [
                          {"card": str(card), "len": 1.0},
                          {"clip": "A", "len": 2.0, "at": 1.0, "audio": "sync", "gain": 20, "note": "peak cap"},
                          {"clip": "B", "len": 1.5, "frame": "fill", "y": 0.3, "audio": "bed"},
                          {"card": str(card), "len": 1.0, "over": True},
                          {"len": 1.5, "stack": [
                              {"clip": "A", "track": 2, "fit_h": 0.5, "x": 0.25, "y": 0.5, "audio": "sync", "at": 0.5},
                              {"clip": "B", "track": 3, "fit_h": 0.5, "x": 0.75, "y": 0.5, "delay": 0.4,
                               "audio": "mute", "at": 0.5}]},
                          {"clip": "A", "len": 1.0, "at": 3.0, "a_lead": 0.5, "v_delay": 0.2, "audio": "sync"},
                          {"clip": "A", "len": 2.0, "at": 5.5, "audio": "bed", "note": "asks past the end"}]}]}
    p = t / "intent.json"
    p.write_text(json.dumps(intent))
    return p, intent


@case
def edit_build_intent_to_plan_xml_and_native_ops():
    needs_ffmpeg()
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        p, intent = build_fixture(t)
        rc, out = run(SCRIPTS / "edit_build.py", p, t / "out")
        assert rc == 0, out
        assert "beyond the media end" in out, "a requested out-point past the end must be reported"
        plan = json.loads((t / "out" / "Synthetic_YT_v001.plan.json").read_text())
        shots = plan["shots"]
        assert len(shots) == 6 and len(plan["cards"]) == 2 and len(plan["music"]) == 1
        # source-duration validation: the last shot was shifted inside the 6 s media
        assert shots[-1]["src_out"] <= 6 - 1 / 30 + 1e-3 and plan["warnings"]
        # peak cap: +20 dB requested is capped so the window's sample peak stays under the -3 dBFS ceiling
        e = subprocess.run(["ffmpeg", "-nostdin", "-ss", "1", "-t", "2", "-i", intent["media"]["A"], "-vn", "-af",
                            "astats=measure_overall=Peak_level:measure_perchannel=none", "-f", "null", "-"],
                           capture_output=True, text=True).stderr
        peak = max(float(x.split(":")[1]) for x in e.splitlines() if "Peak level dB" in x)
        assert shots[0]["gain_db"] < 20 and abs(shots[0]["gain_db"] - (-3 - peak)) < 0.15, (shots[0]["gain_db"], peak)
        # sound bridge: a_lead and v_delay recorded
        lead = shots[4]
        assert lead["a_lead"] == 0.5 and lead["v_delay"] == 0.2
        # stack tiles: on their own tracks, scaled to half height, positioned left and right
        tiles = [s for s in shots if s["frame"] == "tile"]
        assert {s["track"] for s in tiles} == {2, 3} and abs(tiles[0]["scale"] - 50.0) < 0.01, tiles
        assert tiles[0]["x"] == 160 and tiles[1]["x"] == 480 and tiles[1]["v_delay"] == 0.4
        # the over-card lands at the stack's start; cards sit on the card track
        assert abs(plan["cards"][1]["rec_in"] - tiles[0]["rec_in"]) < 1e-6
        # music starts at chapter start + offset and carries duck keys under sync shots
        m = plan["music"][0]
        assert abs(m["rec_in"] - 0.5) < 1e-6 and min(v for _, v in m["keys"][1:-1]) <= m["gain_db"] - 13 + 0.01
        # XML: parses, duration, card track, music start frame, centre-only Basic Motion
        root = ET.parse(t / "out" / "Synthetic_YT_v001.xml").getroot()
        seq = root.find("sequence")
        assert int(seq.find("duration").text) == round(plan["duration"] * 30)
        vtracks = seq.findall("media/video/track")
        assert any(c.find("name").text == "card.mov" for c in vtracks[3].findall("clipitem")), "cards not on track 4"
        centres = [(c.find("horiz").text, c.find("vert").text) for c in root.iter("value") if c.find("horiz") is not None]
        assert centres and set(centres) == {("0", "0")}, "FCP centre must stay 0,0; positions go native"
        a_items = [c for c in seq.findall("media/audio/track/clipitem") if c.find("name").text == "A"]
        v_items = [c for c in vtracks[0].findall("clipitem") if c.find("name").text == "A"]
        rec = lead["rec_in"]                                              # J-led sound 0.5 s, picture delayed 0.2 s
        assert round((rec - 0.5) * 30) in {int(c.find("start").text) for c in a_items}, "audio does not lead"
        assert round((rec + 0.2) * 30) in {int(c.find("start").text) for c in v_items}, "picture is not delayed"
        music_items = [c for c in seq.findall("media/audio/track/clipitem") if c.find("name").text == "music.wav"]
        assert int(music_items[0].find("start").text) == 15
        ops = json.loads((t / "out" / "Synthetic_YT_v001.native.json").read_text())
        assert any(o["clip"] == "B" and o["track"] == 1 for o in ops) and any(o["clip"] == "B" and o["track"] == 3 for o in ops)
        rc, out = run(SCRIPTS / "edit_build.py", p, t / "strict", "--strict")
        assert rc == 1, "--strict must refuse a plan with warnings"


@case
def edit_build_warns_on_two_audible_tiles_and_validates_plans():
    needs_ffmpeg()
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        a = clip(t / "a.mp4", 640, 360, 3)
        intent = {"name": "Tiles", "size": [640, 360], "fps": 30, "media": {"A": a},
                  "chapters": [{"items": [{"len": 1.0, "stack": [
                      {"clip": "A", "track": 2, "fit_h": 0.5, "x": 0.25, "audio": "sync"},
                      {"clip": "A", "track": 3, "fit_h": 0.5, "x": 0.75, "audio": "bed"}]}]}]}
        (t / "i.json").write_text(json.dumps(intent))
        rc, out = run(SCRIPTS / "edit_build.py", t / "i.json", t / "o")
        assert rc == 0 and "audible tiles" in out, out
        plan = json.loads((t / "o" / "Tiles.plan.json").read_text())
        rc, out = run(SCRIPTS / "edit_build.py", "--validate", t / "o" / "Tiles.plan.json")
        assert rc == 0, out
        plan["shots"][0]["src_out"] = 3.5                       # an out-point past the media end
        (t / "bad.json").write_text(json.dumps(plan))
        rc, out = run(SCRIPTS / "edit_build.py", "--validate", t / "bad.json")
        assert rc == 1 and "beyond the media end" in out, out


# ---------------------------------------------------------------- render_match and the edge scan

def rm_plan(t, src, **shot):
    s = {"clip": "A", "path": src, "src_in": 1.0, "src_out": 3.0, "rec_in": 0.0, "rec_out": 2.0,
         "scale": 100.0, "x": 320.0, "y": 180.0, "frame": "fill"}
    s.update(shot)
    p = t / f"plan_{len(list(t.glob('plan_*')))}.json"
    p.write_text(json.dumps({"size": [640, 360], "fps": 30, "shots": [s]}))
    return p


def rm(plan, export, *extra):
    rc, out = run(SCRIPTS / "render_match.py", plan, export, "--json", Path(export).with_suffix(".rm.json"), *extra)
    rep = json.loads(Path(export).with_suffix(".rm.json").read_text())
    return rc, rep["shots"][0], out


def enc(src, out, vf, ss=1.0, d=2.0):
    ff("-ss", ss, "-i", src, "-t", d, "-vf", vf, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
       "-an", "-r", 30, out)
    return out


@case
def render_match_detects_sideways_and_misplaced_shots():
    needs_ffmpeg()
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        src = clip(t / "src.mp4", 640, 360, 5)
        plan = rm_plan(t, src)
        good = enc(src, t / "good.mp4", "null")
        side = enc(src, t / "side.mp4", "transpose=1,scale=640:360")
        moved = enc(src, t / "moved.mp4", "pad=640:540:0:180,crop=640:360:0:0")
        rc, g, out = rm(plan, good)
        assert rc == 0 and g["r"] > 0.9, out
        rc, s, out = rm(plan, side)
        assert rc == 1 and s["r"] < 0.6, out
        rc, m, out = rm(plan, moved, "--edge", "0")
        assert rc == 1 and m["r"] < 0.6, out


@case
def render_match_asymmetric_crops_and_keyframed_positions():
    needs_ffmpeg()
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        src = clip(t / "src.mp4", 640, 360, 5)
        # asymmetric top/bottom crop (10 % / 40 %): Premiere keeps the anchor, the rest is black
        plan = rm_plan(t, src, crop=[10, 40])
        cropped = enc(src, t / "cropped.mp4", "drawbox=0:0:640:36:black:t=fill,drawbox=0:216:640:144:black:t=fill")
        rc, c, out = rm(plan, cropped)
        assert rc == 0 and c["r"] > 0.9 and not c["black_edges"], out
        # left/right crop
        plan_lr = rm_plan(t, src, crop_lr=[25, 0])
        lr = enc(src, t / "lr.mp4", "drawbox=0:0:160:360:black:t=fill")
        rc, c, out = rm(plan_lr, lr)
        assert rc == 0 and c["r"] > 0.9, out
        # a keyframed pan: the clip at 150 % moves from x=480 to x=160 over the shot
        pan = enc(src, t / "pan.mp4", "scale=960:540,crop=640:360:'min(320,160*t)':90")
        keyed = rm_plan(t, src, scale=150.0, keys={"x": [[0.0, 480.0], [2.0, 160.0]]})
        reverse = rm_plan(t, src, scale=150.0, keys={"x": [[0.0, 160.0], [2.0, 480.0]]})
        rc, k, out = rm(keyed, pan, "--samples", "3")
        assert rc == 0 and k["r"] > 0.85, out
        rc, r, out = rm(reverse, pan, "--samples", "3")
        assert r["r"] < k["r"] - 0.2, (k, r)


@case
def edge_scan_flags_letterbox_where_the_shot_should_fill():
    needs_ffmpeg()
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        src = clip(t / "src.mp4", 640, 360, 5)
        plan = rm_plan(t, src)
        boxed = enc(src, t / "boxed.mp4", "drawbox=0:0:640:24:black:t=fill,drawbox=0:336:640:24:black:t=fill")
        rc, b, out = rm(plan, boxed)
        assert rc == 1 and b["black_edges"] == ["bottom", "top"], out
        rc, b, out = rm(plan, boxed, "--edge", "0")
        assert rc == 0, "with the edge scan off, a slightly letterboxed but correct shot still matches"


# ---------------------------------------------------------------- frame_track (synthetic detections)

def dets(fn, n=20, fps=5, w=540, h=960):
    return [{"clip": "P", "t": round(1.0 + i / fps, 3), "w": w, "h": h, "humans": fn(i)} for i in range(n)]


SHOT = {"clip": "P", "frame": "fill", "src_in": 1.0, "src_out": 5.0, "rec_in": 10.0, "rec_out": 14.0, "x": 960, "y": 540}


@case
def frame_track_eased_keys_speed_limit_and_leading_gap():
    ft = load("frame_track")
    # a small subject travelling down the frame
    frames = dets(lambda i: [[0.4, 0.2 + 0.015 * i, 0.15, 0.12]])
    r = ft.analyse(SHOT, frames, 1920, 1080, 5)
    assert r["axis"] == "y" and r["fits"] and "keys" in r and len(r["keys"]) <= 4 and r["interpolation"] == "ease", r
    assert r["coverage"] >= 0.9 and r["verdict"] == "ok", r
    L = 1920 * 960 / 540
    vis = 1080 / L
    for (t0, p0), (t1, p1) in zip(r["keys"], r["keys"][1:]):
        assert abs(p1 - p0) / L <= ft.SPEED * vis * (t1 - t0) + 0.02, "speed limit exceeded"
    # leading gap: no detection for the first second, then the subject low in frame -> hold that position
    frames = dets(lambda i: [] if i < 5 else [[0.4, 0.75, 0.15, 0.12]])
    r = ft.analyse(SHOT, frames, 1920, 1080, 5)
    assert "static" in r and r["static"] < 540 - 300, f"leading gap must hold the first detection, got {r}"


@case
def frame_track_upper_body_rule_and_recompose():
    ft = load("frame_track")
    tall = dets(lambda i: [[0.3, 0.1, 0.4, 0.6]])           # taller than the visible band; upper body fits
    r = ft.analyse(SHOT, tall, 1920, 1080, 5)
    assert not r["fits"] and r["rule"] == "upper body" and r["coverage"] >= 0.9, r
    # the subject races up and down the whole frame: a speed-limited crop cannot follow it
    jump = dets(lambda i: [[0.4, 0.85 * abs((i / 8) % 2 - 1), 0.15, 0.12]], n=30)
    r = ft.analyse(SHOT, jump, 1920, 1080, 5)
    assert r["verdict"] == "recompose" and r["coverage"] < 0.8, r
    none = dets(lambda i: [])
    assert ft.analyse(SHOT, none, 1920, 1080, 5)["verdict"] == "no-subject"


@case
def frame_track_asymmetric_band_crop():
    ft = load("frame_track")
    band = dict(SHOT, frame="band", crop=[20, 20], x=540, y=960)
    frames = dets(lambda i: [[0.45, 0.05, 0.1, 0.25]], w=960, h=540)   # subject near the top of a landscape band
    r = ft.analyse(band, frames, 1080, 1920, 5)
    top, bottom = r["crop"]
    assert r["axis"] == "band" and top < bottom and abs(top + bottom - 40) < 0.5, r
    assert r["y"] > band["y"], "the clip moves down so the kept strip stays where the band was"


@case
def frame_track_cli_on_detection_file():
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        (t / "plan.json").write_text(json.dumps({"size": [1920, 1080], "shots": [SHOT]}))
        (t / "d.jsonl").write_text("".join(json.dumps(d) + "\n" for d in dets(lambda i: [[0.4, 0.3, 0.15, 0.12]])))
        rc, out = run(SCRIPTS / "frame_track.py", t / "plan.json", t / "o.json", "--detections", t / "d.jsonl")
        res = json.loads((t / "o.json").read_text())
        assert rc == 0 and "P@10.000" in res and res["P@10.000"]["verdict"] == "ok", out


# ---------------------------------------------------------------- action_events (synthetic sound events)

def cheer_series():
    ev = [{"t": round(i * 0.75, 2), "c": {"speech": 0.3}} for i in range(40)]
    for t, v in ((19.5, 0.2), (20.25, 0.5), (21.0, 0.9), (21.75, 0.7), (22.5, 0.3)):
        ev.append({"t": t, "c": {"cheering": v * 0.7, "applause": v * 0.3}})
    ev.append({"t": 5.25, "c": {"laughter": 0.5}})
    ev.append({"t": 29.25, "c": {"cheering": 0.8}})
    return ev


@case
def action_events_onset_windows_and_montage_run():
    ae = load("action_events")
    res = ae.find_events(cheer_series(), dur=30.0)
    cheers = [e for e in res if e["kind"] == "cheer"]
    big = max(cheers, key=lambda e: e["score"])
    assert big["peak"] == 21.0 and big["t"] == 20.25, big          # onset: where the rise first reaches half the peak
    assert big["window"] == [17.25, 21.85], big["window"]           # onset - 3.0 ... onset + 1.6
    late = [e for e in cheers if e["t"] >= 29]
    assert late and late[0]["window"][1] <= 30.0, "windows stop at the media end"
    laugh = [e for e in res if e["kind"] == "laugh"]
    assert laugh and laugh[0]["window"] == [3.75, 7.75], laugh
    assert ae.run_lengths(4) == [2.2, 1.9, 1.6, 1.3]
    items = ae.draft_run({"A": res, "B": ae.find_events(cheer_series(), dur=30.0)}, 3)
    assert len(items) == 3 and items[-1]["len"] == 2.8 and items[0]["len"] == 2.2, items
    for it in items:
        assert it["audio"] == "sync" and it["at"] >= 0


@case
def action_events_cli_with_event_file():
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        (t / "media.json").write_text(json.dumps({"A": str(t / "absent.mp4")}))
        (t / "ev.jsonl").write_text(json.dumps({"clip": "A", "events": cheer_series()}) + "\n")
        rc, out = run(SCRIPTS / "action_events.py", t / "media.json", t / "out.json", "--events", t / "ev.jsonl",
                      "--draft-run", "2")
        assert rc == 0 and json.loads((t / "out.json").read_text())["A"], out
        assert len(json.loads((t / "out.run.json").read_text())) == 2


# ---------------------------------------------------------------- subject_qa (synthetic attributes)

PROFILE = {"protagonist": {"person": "child", "sex": "boy", "age": [6, 8], "glasses": "yes"},
           "sibling": {"person": "child", "sex": "girl", "age": [3, 5], "glasses": "no"}}
P = {"person": "child", "sex": "boy", "age": 7, "glasses": "yes"}
P_WEAK = {"person": "child", "sex": "unsure", "age": 7, "glasses": "unsure"}
S = {"person": "child", "sex": "girl", "age": 4, "glasses": "no"}
ADULT = {"person": "adult", "sex": "woman", "age": 38}


def attrs_fixture():
    rows = []
    def add(clip, t0, t1, *answers):
        for k, r in enumerate(answers):
            rows.append({"clip": clip, "t": t0 + 0.5 + k, "window": [t0, t1], "r": r})
    add("C1", 0, 3, P, P)                  # P-strong
    add("C2", 0, 3, P_WEAK)                # P-likely
    add("C3", 0, 3, S, S)                  # S-only
    add("C4", 0, 3, P, S)                  # P+S
    add("C5", 0, 3, ADULT)                 # adults
    add("C7", 0, 3, {"error": "timeout"})  # an error answer is no evidence
    return rows


@case
def subject_qa_window_verdicts_and_cut_qa():
    sq = load("subject_qa")
    assert sq.verdict([sq.label(P, PROFILE), sq.label(P, PROFILE)]) == "P-strong"
    assert sq.label(P_WEAK, PROFILE) == "P?" and sq.label(S, PROFILE) == "S" and sq.label(ADULT, PROFILE) == "adult"
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        (t / "attrs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in attrs_fixture()))
        (t / "profile.json").write_text(json.dumps(PROFILE))
        rc, out = run(SCRIPTS / "subject_qa.py", "verdicts", t / "attrs.jsonl", "--profile", t / "profile.json",
                      "--json", t / "v.json")
        got = {r["clip"]: r["verdict"] for r in json.loads((t / "v.json").read_text())}
        assert got == {"C1": "P-strong", "C2": "P-likely", "C3": "S-only", "C4": "P+S", "C5": "adults",
                       "C7": "no-face"}, got
        shots = [{"clip": c, "src_in": 0.2, "src_out": 2.8, "rec_in": i * 3.0, "rec_out": i * 3.0 + 2.6}
                 for i, c in enumerate(["C1", "C2", "C3", "C4", "C5", "C6"])]
        shots[4]["subject"] = "adults-ok"
        (t / "plan.json").write_text(json.dumps({"size": [1920, 1080], "shots": shots}))
        qa = lambda *x: run(SCRIPTS / "subject_qa.py", "qa", t / "plan.json", t / "attrs.jsonl", "--profile",
                            t / "profile.json", "--corrections", t / "corr.jsonl", "--json", t / "qa.json", *x)
        rc, out = qa()
        assert rc == 1 and "FAIL  shot 3" in out and "shot 5" not in out, out
        # the director says shot 3's window does show the protagonist: the correction wins and is protected
        rc, out = run(SCRIPTS / "subject_qa.py", "correct", t / "corr.jsonl", "--clip", "C3", "--window", "0", "3",
                      "--verdict", "P-strong", "--note", "director: it is the protagonist from behind")
        assert rc == 0, out
        rc, out = qa()
        rep = json.loads((t / "qa.json").read_text())
        s3 = rep["shots"][2]
        assert rc == 0 and s3["verdict"] == "P-strong" and s3["source"] == "director" and s3["rules_said"] == "S-only", out
        rc, out = run(SCRIPTS / "subject_qa.py", "correct", t / "corr.jsonl", "--clip", "C3", "--window", "0", "3",
                      "--verdict", "S-only")
        assert rc == 2 and "REFUSED" in out, "a protected correction is never overwritten without --supersede"
        rc, out = run(SCRIPTS / "subject_qa.py", "correct", t / "corr.jsonl", "--clip", "C3", "--window", "0", "3",
                      "--verdict", "P+S", "--supersede")
        assert rc == 0 and json.loads((t / "corr.jsonl").read_text().splitlines()[-1])["supersedes"] == "P-strong"


# ---------------------------------------------------------------- polite VLM client (mock server)

class Mock:
    def __init__(self, busy=3, fail=1, model=None):
        self.busy, self.fail, self.log, self.model = busy, fail, [], model
        mock = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj):
                b = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                mock.log.append("slots")
                processing = mock.busy > 0
                mock.busy -= 1
                self._send(200, [{"id": 0, "is_processing": processing}])

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                mock.log.append("chat")
                if mock.fail != 0:
                    mock.fail -= 1
                    return self._send(500, {"error": "model loading"})
                self._send(200, {"choices": [{"message": {"content": '{"person":"child","glasses":"yes"}'}}],
                                 **({"model": mock.model} if mock.model else {})})

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@case
def vlm_client_waits_for_idle_slots_retries_and_never_caches_errors():
    vc = load("vlm_client")
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        img = t / "x.jpg"
        img.write_bytes(b"not really a jpeg; the mock does not look")
        m = Mock(busy=3, fail=1)
        try:
            cl = vc.Client(m.url, polite=True, poll=0.01, max_wait=5, tries=3)
            r = cl.ask([str(img)], "q")
            assert r == {"person": "child", "glasses": "yes"}, r
            first_chat = m.log.index("chat")
            assert m.log[:first_chat].count("slots") >= 4, f"sent while a slot was busy: {m.log}"
            assert m.log.count("chat") == 2, "one failure, one retry"
        finally:
            m.close()
        # an unreachable server: wait (bounded), then an error answer, never an exception
        cl = vc.Client("http://127.0.0.1:9", polite=True, poll=0.05, max_wait=0.3, tries=1)
        t0 = time.time()
        r = cl.ask([str(img)], "q")
        assert "error" in r and time.time() - t0 >= 0.3, r
        # error answers are written as errors and retried on the next run
        out = t / "answers.jsonl"
        out.write_text(json.dumps({"key": "k1", "r": {"error": "boom"}}) + "\n" +
                       json.dumps({"key": "k2", "r": {"ok": 1}}) + "\n")
        assert vc.done_keys(str(out)) == {"k2"}


@case
def vlm_client_records_the_endpoint_and_reported_model_for_the_production():
    vc = load("vlm_client")
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        img = t / "x.jpg"
        img.write_bytes(b"not really a jpeg; the mock does not look")
        m = Mock(busy=0, fail=0, model="/synthetic/models/vision-7b-q4.gguf")
        try:
            cl = vc.Client(m.url, polite=False, poll=0.01, max_wait=1, tries=1)
            assert vc.record_provenance(cl, m.url, t) is None, "nothing answered: nothing used, nothing recorded"
            assert not (t / ".film-editor" / "model_provenance.json").exists()
            assert cl.ask([str(img)], "q") == {"person": "child", "glasses": "yes"}
            rec = vc.record_provenance(cl, m.url + "/?api_key=secret", t)
        finally:
            m.close()
        ledger = json.loads((t / ".film-editor" / "model_provenance.json").read_text())
        assert ledger["entries"] == [rec], ledger
        assert rec["endpoint"] == m.url and rec["model"] == "vision-7b-q4.gguf", rec
        assert rec["source"] == "user-supplied, unverified" and rec["licence_status"] == "unverified", rec
        assert "secret" not in json.dumps(ledger) and "/synthetic/" not in json.dumps(ledger), ledger
        # a ledger that cannot be written is a warning, never the run's result
        blocked = t / "not-a-folder"
        blocked.write_text("a file where the project folder should be")
        cl.answered = 1
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            assert vc.record_provenance(cl, m.url, blocked) is None
        assert "provenance was not recorded" in err.getvalue(), err.getvalue()
        assert vc.default_project(".film-editor/vision") == Path(".")
        assert vc.default_project(str(t / "frames")) == t


@case
def vlm_client_scan_retries_error_entries_on_rerun():
    needs_ffmpeg()
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        src = clip(t / "src.mp4", 320, 180, 3)
        m = Mock(busy=0, fail=-1)                 # fails every request
        out = t / "scan.jsonl"
        try:
            args = ["--url", m.url, "--poll", "0.01", "--tries", "1", "--frames", t / "frames",
                    "scan", src, "0.5", "1.5", "0.5", out, "--question", "Where is the child looking? JSON"]
            rc, o = run(SCRIPTS / "vlm_client.py", *args)
            lines = [json.loads(x) for x in out.read_text().splitlines()]
            assert rc == 2 and len(lines) == 3 and all("error" in x["r"] for x in lines), o
            m.fail = 0
            rc, o = run(SCRIPTS / "vlm_client.py", *args)
            lines = [json.loads(x) for x in out.read_text().splitlines()]
            assert rc == 0 and len(lines) == 6 and all("error" not in x["r"] for x in lines[3:]), o
            rc, o = run(SCRIPTS / "vlm_client.py", *args)
            assert len(out.read_text().splitlines()) == 6, "answered frames are cached"
            ledger = json.loads((t / ".film-editor" / "model_provenance.json").read_text())
            assert [(e["endpoint"], e["model"]) for e in ledger["entries"]] == [(m.url, None)], ledger
        finally:
            m.close()


# ---------------------------------------------------------------- frame_sample

@case
def frame_sample_single_pass_on_a_time_grid():
    needs_ffmpeg()
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        src = clip(t / "portrait.mp4", 360, 640, 6)
        rc, out = run(SCRIPTS / "frame_sample.py", t / "frames", src, "--step", "1.5", "--size", "128")
        names = sorted(p.name for p in (t / "frames" / "portrait").glob("*.jpg"))
        assert rc == 0 and names == ["f_0000400.jpg", "f_0001900.jpg", "f_0003400.jpg", "f_0004900.jpg"], (names, out)
        mtimes = [p.stat().st_mtime_ns for p in (t / "frames" / "portrait").glob("*.jpg")]
        rc, out = run(SCRIPTS / "frame_sample.py", t / "frames", src, "--step", "1.5", "--size", "128")
        assert rc == 0 and mtimes == [p.stat().st_mtime_ns for p in (t / "frames" / "portrait").glob("*.jpg")]
        rc, out = run(SCRIPTS / "frame_sample.py", t / "01 - Footage" / "x", src)
        assert rc != 0 and "REFUSING" in out


# ---------------------------------------------------------------- Swift tools (macOS only)

@case
def swift_detectors_typecheck():
    if sys.platform != "darwin" or not shutil.which("swiftc"):
        raise Skip("swiftc on macOS needed")
    for name in ("vision_dense.swift", "sound_events.swift"):
        p = subprocess.run(["swiftc", "-typecheck", str(SCRIPTS / name)], capture_output=True, text=True, timeout=300)
        assert p.returncode == 0, f"{name}: {p.stderr[-600:]}"

# ---------------------------------------------------------------- layouts + per-chapter grounds + window search

@case
def layouts_compositions_fit_the_frame_and_flag_collisions():
    L = load("layouts")
    P, LS = 16 / 9, 9 / 16                                  # portrait / landscape display aspects (h/w)
    asp = {c: P for c in "ABCDEF"}
    for item in (L.diptych("A", "B", 3), L.triptych(["A", "B", "C"], 3), L.quad(["A", "B", "C", "D"], 4)):
        assert L.check(item["stack"], 1920, 1080, asp) == [], item
    for item in (L.bands(["A", "B"], 4), L.bands(["A", "B", "C"], 4), L.tiles(["A", "B", "C", "D"], 4)):
        assert L.check(item["stack"], 1080, 1920, asp) == [], item
    bad = L.diptych("A", "B", 3, fit_h=1.0, x=(0.45, 0.55))
    assert any("overlap" in p for p in L.check(bad["stack"], 1920, 1080, asp))
    wide = L.tiles(["A", "B", "C", "E"], 4)                 # a landscape source in a 9:16 tile spills out
    assert any("leaves the frame" in p for p in L.check(wide["stack"], 1080, 1920, dict(asp, E=LS)))
    two = L.diptych("A", "B", 3); two["stack"][1]["audio"] = "sync"
    assert "more than one audible panel" in L.check(two["stack"], 1920, 1080, asp)
    seq = L.sequence("A", 2.0, peak=1.0, duration=6.0, beat=0.5)
    ats = [s["at"] for s in seq["stack"]]
    assert ats == sorted(ats) and ats[0] >= 0.25 and ats[-1] <= 6.0 - 2.0 - 0.4 + 1e-9, ats
    assert [s["audio"] for s in seq["stack"]] == ["mute", "sync", "mute"] and seq["stack"][2]["delay"] == 1.0
    off = L.offset("A", 3, side="left")
    assert off["frame"] == "paper" and off["x"] < 0.5
    with tempfile.TemporaryDirectory() as t:                # the CLI: exit 1 and one line per problem
        t = Path(t)
        intent = {"size": [1920, 1080], "chapters": [{"name": "One", "items": [L.diptych("A", "B", 3), bad]}]}
        (t / "i.json").write_text(json.dumps(intent))
        rc, out = run(SCRIPTS / "layouts.py", "check", t / "i.json", "--aspect", "A=1.7778", "--aspect", "B=1.7778")
        assert rc == 1 and "One: A / B: panels overlap" in out and "2 compositions checked, 1 problems" in out, out
        src = t / "v.mp4"                                    # a panel given by path: aspect from ffprobe
        if shutil.which("ffmpeg"):
            ff("-f", "lavfi", "-i", "color=c=gray:s=360x640:r=30:d=1", "-c:v", "libx264", "-pix_fmt", "yuv420p", src)
            by_path = L.diptych("A", "B", 3)
            by_path["stack"][0] = {k: v for k, v in by_path["stack"][0].items() if k != "clip"}
            by_path["stack"][0]["path"] = str(src)
            (t / "p.json").write_text(json.dumps({"size": [1920, 1080], "chapters": [{"items": [by_path]}]}))
            rc, out = run(SCRIPTS / "layouts.py", "check", t / "p.json")
            assert rc == 0 and "1 compositions checked, 0 problems" in out, out


@case
def edit_build_per_chapter_grounds_and_caption_track():
    needs_ffmpeg()
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        p, intent = build_fixture(t)
        g1, g2 = t / "g1.mov", t / "g2.mov"
        for g, c in ((g1, "red"), (g2, "blue")):
            ff("-f", "lavfi", "-i", f"color=c={c}:s=640x360:r=30:d=10", "-c:v", "libx264", "-pix_fmt", "yuv420p", g)
        card = intent["chapters"][0]["items"][0]["card"]
        intent["paper"] = str(g1)
        intent["chapters"].append({"name": "Two", "paper": str(g2), "items": [
            {"card": card, "len": 1.0, "over": True, "delay": 0.5, "track": 5},
            {"len": 1.5, "stack": [{"clip": "B", "track": 2, "fit_h": 0.9, "x": 0.5, "y": 0.5, "audio": "mute"}]}]})
        p.write_text(json.dumps(intent))
        rc, out = run(SCRIPTS / "edit_build.py", p, t / "out")
        assert rc == 0, out
        plan = json.loads((t / "out" / "Synthetic_YT_v001.plan.json").read_text())
        grounds = {r[2] for r in plan["paper_ranges"]}
        assert grounds == {str(g1), str(g2)}, plan["paper_ranges"]
        cap = plan["cards"][-1]
        last = [s for s in plan["shots"] if s["clip"] == "B"][-1]
        assert cap["track"] == 5 and abs(cap["rec_in"] - (last["rec_in"] + 0.5)) < 1e-6, cap
        root = ET.parse(t / "out" / "Synthetic_YT_v001.xml").getroot()
        vt = root.find("sequence").findall("media/video/track")
        assert len(vt) >= 5 and any(c.find("name").text == "card.mov" for c in vt[4].findall("clipitem"))
        names = [c.find("file/pathurl").text for c in vt[0].findall("clipitem") if c.find("name").text == "paper"]
        assert any("g1.mov" in n for n in names) and any("g2.mov" in n for n in names), names


@case
def frame_track_search_suggests_a_window_that_keeps_the_subject():
    ft = load("frame_track")
    # 12 s clip: for 0-6 s the subject jumps between the top and the bottom of a portrait frame every frame (no
    # speed-limited 16:9 crop can hold it), then stays central
    frames = [{"clip": "P", "t": round(i / 5, 3), "w": 540, "h": 960,
               "humans": ([[0.4, 0.0, 0.2, 0.12]] if i % 2 else [[0.4, 0.86, 0.2, 0.12]]) if i < 30 else [[0.4, 0.45, 0.2, 0.12]]}
              for i in range(60)]
    shot = dict(SHOT, src_in=1.0, src_out=4.0)
    first = ft.analyse(shot, [f for f in frames if 1.0 <= f["t"] <= 4.0], 1920, 1080, 5)
    best = ft.search_window(shot, frames, 1920, 1080, 5, None, 0.8, step=0.5)
    assert first["frames"] < first["sampled"], first      # the subject is lost in half the window
    assert best and best["at"] >= 6.0 and best["coverage"] >= 0.9, (first, best)

    # CLI: the current window keeps the subject in 4 of the 5 frames where it is detected (coverage 0.8) but has no
    # subject in the other 11; a window later on with the subject central in every other frame scores 0.5 and must
    # be suggested (scores compare frames without a subject the same way on both sides)
    ys = [0.0, 0.0, 0.0, 0.05, 0.1]
    gappy = [{"clip": "P", "t": round(i / 5, 3), "w": 540, "h": 960,
              "humans": ([[0.4, ys[i - 5], 0.2, 0.25]] if 5 <= i < 10 else []) if i < 30
              else ([[0.4, 0.4, 0.2, 0.25]] if i % 2 else [])} for i in range(60)]
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        (t / "plan.json").write_text(json.dumps({"size": [1920, 1080], "shots": [dict(shot, rec_in=10.0)]}))
        (t / "d.jsonl").write_text("".join(json.dumps(d) + "\n" for d in gappy))
        rc, out = run(SCRIPTS / "frame_track.py", t / "plan.json", t / "o.json", "--detections", t / "d.jsonl", "--search")
        rec = json.loads((t / "o.json").read_text())["P@10.000"]
        assert rc == 0 and rec["verdict"] == "low" and rec["coverage"] == 0.8, (out, rec)
        assert rec.get("suggest", {}).get("at", 0) >= 6.0 and "try at" in out, (out, rec)


# ---------------------------------------------------------------- counting structures, track allocation, key margin, offset scan

@case
def layouts_count_structure_grows_and_lands_on_cues():
    L = load("layouts")
    P = 16 / 9
    asp = {c: P for c in "ABCDEFGHIJ"}
    groups = [["A"], ["B", "C"], ["D", "E", "F"], ["G", "H", "I", "J"]]
    cues = [0.0, 2.4, 4.8, 7.2, 9.6]                       # one bar of 100 bpm 4/4 per count
    v = L.count_structure(groups, cues, size=(1080, 1920), cards=["one.mov", "two.mov", "three.mov", "four.mov"],
                          card_track=6)
    assert v["warnings"] == [], v["warnings"]
    assert [s["count"] for s in v["sections"]] == [1, 2, 3, 4]
    assert [s["start"] for s in v["sections"]] == cues[:-1] and all(abs(s["len"] - 2.4) < 1e-9 for s in v["sections"])
    shots = [it for it in v["items"] if "card" not in it]
    cards = [it for it in v["items"] if "card" in it]
    assert len(cards) == 4 and all(c["over"] and c["track"] == 6 for c in cards)
    assert shots[0]["frame"] == "fill" and shots[0]["audio"] == "sync"
    assert [len(it["stack"]) for it in shots[1:]] == [2, 3, 4]
    assert "band_h" in shots[1]["stack"][0] and shots[1]["stack"][0]["band_h"] == 960     # vertical: bands
    assert all("fit_h" in s for s in shots[3]["stack"])                                  # then a 2 x 2 grid
    for it in shots[1:]:
        assert [s["audio"] for s in it["stack"]].count("sync") == 1
        assert L.check(it["stack"], 1080, 1920, asp) == [], it
        delays = [s["delay"] for s in it["stack"]]
        assert delays == sorted(delays) and delays[-1] < it["len"] - 0.8, delays
    h = L.count_structure(groups, cues, size=(1920, 1080))                    # horizontal: diptych, triptych, quad
    for it in h["items"][1:]:
        assert L.check(it["stack"], 1920, 1080, asp) == [], it
    short = L.count_structure([["A"], ["B", "C", "D", "E"], ["F", "G"]], [0, 1.0, 2.0, 4.0], beat=0.5)
    assert any("does not grow" in w for w in short["warnings"]) and any("holds" in w for w in short["warnings"])
    for bad in (([["A"]], [0.0]), ([["A"], ["B"]], [0, 2, 1]), ([["A", "B", "C", "D", "E"]], [0, 2])):
        try:
            L.count_structure(*bad)
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad}")
    with tempfile.TemporaryDirectory() as t:                # the CLI writes the same items and sections
        t = Path(t)
        (t / "spec.json").write_text(json.dumps({"size": [1080, 1920], "groups": groups, "cues": cues}))
        rc, out = run(SCRIPTS / "layouts.py", "count", t / "spec.json", "--out", t / "items.json")
        got = json.loads((t / "items.json").read_text())
        assert rc == 0 and "count 4: 7.20s +2.40s" in out and [s["count"] for s in got["sections"]] == [1, 2, 3, 4], out
    # cues off the frame grid: lengths are whole frames and the boundaries never drift from the cues
    odd = [0.0, 2.35, 4.7, 7.05, 9.4, 11.75]                     # 70.5 frames per cell at 30 fps
    c = L.count_structure([["A"], ["B", "C"], ["D", "E", "F"], ["G", "H", "I", "J"], ["A", "B", "C", "D"]], odd,
                          fps=30)
    lens = [s["len"] for s in c["sections"]]
    assert all(abs(x * 30 - round(x * 30)) < 1e-4 for x in lens), lens
    edges = [sum(lens[:k]) for k in range(len(lens) + 1)]
    assert all(abs(e - q) <= 0.5 / 30 + 1e-5 for e, q in zip(edges, odd)), (edges, odd)
    assert all(abs(s["start"] - e) < 1e-4 for s, e in zip(c["sections"], edges)), c["sections"]
    try:
        L.count_structure([["A"], ["B", "C"]], [0, 1.0, 1.01], fps=30)
    except ValueError:
        pass
    else:
        raise AssertionError("accepted two cues on one frame")
    same = L.diptych("A", "B", 2); same["stack"][1]["track"] = same["stack"][0]["track"]
    assert any("share a video track" in p for p in L.check(same["stack"], 1920, 1080, asp))


@case
def edit_build_allocates_tracks_for_overlapping_cards_and_sound():
    needs_ffmpeg()
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        a = clip(t / "a.mp4", 360, 640, 6)
        b = clip(t / "b.mp4", 360, 640, 6, tone=660)
        card = t / "card.mov"
        ff("-f", "lavfi", "-i", "color=c=white:s=640x360:r=30:d=4", "-c:v", "libx264", "-pix_fmt", "yuv420p", card)
        intent = {"name": "Alloc", "size": [640, 360], "fps": 30, "card_track": 4, "media": {"A": a, "B": b},
                  "chapters": [{"items": [
                      {"card": str(card), "len": 2.0, "over": True, "track": 5},
                      {"card": str(card), "len": 1.0, "over": True, "delay": 0.5, "track": 5},   # overlaps the first
                      {"len": 2.0, "stack": [
                          {"clip": "A", "track": 2, "fit_h": 0.9, "x": 0.3, "y": 0.5, "audio": "sync", "at": 0.5},
                          {"clip": "B", "track": 3, "fit_h": 0.9, "x": 0.7, "y": 0.5, "audio": "sync", "at": 0.5}]},
                      {"clip": "A", "len": 1.0, "at": 3.0, "a_lead": 0.5, "audio": "sync", "frame": "fit"}]}]}
        (t / "i.json").write_text(json.dumps(intent))
        rc, out = run(SCRIPTS / "edit_build.py", t / "i.json", t / "o")
        assert rc == 0 and "moved to V6" in out, out
        plan = json.loads((t / "o" / "Alloc.plan.json").read_text())
        assert sorted(c["track"] for c in plan["cards"]) == [5, 6], plan["cards"]
        tr = plan["tracks"]
        # two audible tiles, and a J-cut whose lead overlaps both of them: three stereo lanes
        assert tr["sync_lanes"] == 3 and tr["music_lanes"] == 1, tr
        tiles = [s for s in plan["shots"] if s["frame"] == "tile"]
        assert {s["a_lane"] for s in tiles} == {0, 1} and plan["shots"][-1]["a_lane"] == 2, plan["shots"]
        root = ET.parse(t / "o" / "Alloc.xml").getroot()
        atr = root.find("sequence").findall("media/audio/track")
        assert len(atr) == 2 * (tr["sync_lanes"] + tr["music_lanes"]), len(atr)
        for track in atr:                               # no two clips overlap on any audio track
            spans = sorted((int(c.find("start").text), int(c.find("end").text)) for c in track.findall("clipitem"))
            assert all(b0 <= a1 for (_, b0), (a1, _) in zip(spans, spans[1:])), spans
        vtr = root.find("sequence").findall("media/video/track")
        for track in vtr:
            spans = sorted((int(c.find("start").text), int(c.find("end").text)) for c in track.findall("clipitem"))
            assert all(b0 <= a1 for (_, b0), (a1, _) in zip(spans, spans[1:])), spans


@case
def frame_track_eased_keys_stay_inside_the_crop_limit():
    ft = load("frame_track")
    # the subject climbs to the very top of a portrait frame and stays there: the raw keys reach the crop limit,
    # where an eased (bezier) segment between two near-equal keys overshoots and uncovers black rows
    frames = dets(lambda i: [[0.4, max(0.0, 0.45 - 0.05 * i), 0.15, 0.12]])
    L = 1920 * 960 / 540
    limit = (L - 1080) / 2
    raw = ft.analyse(SHOT, frames, 1920, 1080, 5, key_margin=0)
    assert "keys" in raw and max(abs(v - 540) for _, v in raw["keys"]) > limit - 24, raw["keys"]
    r = ft.analyse(SHOT, frames, 1920, 1080, 5)
    assert r["key_margin"] == 24 and all(abs(v - 540) <= limit - 24 + 0.05 for _, v in r["keys"]), (limit, r["keys"])
    assert [t for t, _ in r["keys"]] == [t for t, _ in raw["keys"]], "clamping keeps the key times"
    assert ft.clamp_keys([[0, 10.0], [1, 1000.0]], 500, 100, 24) == [[0, 424.0], [1, 576.0]]


@case
def render_match_offset_scan_tells_timing_from_framing():
    needs_ffmpeg()
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        # every frame differs (Game of Life generations), so a few frames of slip decorrelate the picture
        src = t / "life.mp4"
        ff("-f", "lavfi", "-i", "life=s=80x45:rate=30:ratio=0.5:mold=0:seed=87,scale=640:360:flags=neighbor", "-t", 5,
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast", "-g", 15, src)
        plan = rm_plan(t, str(src))
        late = enc(src, t / "late.mp4", "null", ss=1.1)                         # 3 frames of timing slip
        moved = enc(src, t / "moved.mp4", "pad=640:540:0:180,crop=640:360:0:0") # right time, wrong position
        rc, s, out = rm(plan, late, "--offset-scan", "4", "--edge", "0")
        sc = s["offset_scan"]
        assert rc == 1 and s["r"] < 0.6 and sc["diagnosis"] == "offset" and sc["best_offset"] in (2, 3), out
        rc, m, out = rm(plan, moved, "--offset-scan", "4", "--edge", "0")
        assert rc == 1 and m["offset_scan"]["diagnosis"] == "framing", (out, m)
        rm_ = load("render_match")
        assert rm_.diagnose({-1: 0.2, 0: 0.5, 1: 0.2}, 0.6)[0] == "motion"
        rc, g, out = rm(plan, enc(src, t / "good.mp4", "null"), "--offset-scan", "4")
        assert rc == 0 and "offset_scan" not in g, "only low shots are scanned"


def main():
    ENV.apply()
    only = sys.argv[sys.argv.index("-k") + 1] if "-k" in sys.argv else ""
    passed = failed = skipped = 0
    for fn in CASES:
        if only not in fn.__name__:
            continue
        try:
            fn()
            print(f"PASS  {fn.__name__}")
            passed += 1
        except Skip as e:
            print(f"SKIP  {fn.__name__}: {e}")
            skipped += 1
        except Exception as e:                         # noqa: BLE001 - report every failure and continue
            print(f"FAIL  {fn.__name__}: {type(e).__name__}: {e}")
            failed += 1
    print(f"\n{passed} passed, {failed} failed, {skipped} skipped")
    return 1 if failed else 0


# the same cases under unittest discovery (python3 -m unittest discover -s tests)
Cases = cases_testcase(__name__, CASES, Skip)


if __name__ == "__main__":
    sys.exit(main())
