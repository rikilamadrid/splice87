#!/usr/bin/env python3
"""Tests for scripts/audio_qa.py and the audio defaults of scripts/verify_export.py.
Standard library + ffmpeg. Synthetic signals only; writes nothing outside a temporary folder.

    python3 ~/.agents/skills/film-editor/tests/test_audio.py
"""
import json, os, shutil, subprocess, sys, tempfile, time
from pathlib import Path

S = Path(__file__).resolve().parent.parent / "scripts"


def run(*a):
    return subprocess.run([sys.executable, "-I", *map(str, a)], capture_output=True, text=True)


def check(name, v):
    print(("PASS  " if v else "FAIL  ") + name)
    return bool(v)


def integrated(path):
    e = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-i", str(path), "-af", "ebur128", "-f", "null", "-"],
                       capture_output=True, text=True).stderr
    return float(e[e.rfind("Summary:"):].split("I:")[1].split("LUFS")[0])


def audio_aware(td):
    """2026-11-27 audio-aware additions: loudness ranges, passage mode, feedback log, cached profiles."""
    ok = True
    pink = td / "pink.wav"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "anoisesrc=c=pink:a=0.1:r=48000:s=3",
                    "-t", "12", "-af", "pan=stereo|c0=c0|c1=c0", "-c:a", "pcm_f32le", str(pink)], check=True)
    g = integrated(pink)
    levels = {}
    for lab, want in (("a165", -16.5), ("a155", -15.5)):
        mp4 = td / f"{lab}.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:s=1080x1920:r=30:d=12",
                        "-i", str(pink), "-af", f"volume={want - g:.2f}dB", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                        "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-c:a", "aac", "-b:a", "320k",
                        "-shortest", str(mp4)], check=True)
        for plat in ("youtube", "reel"):
            run(S / "verify_export.py", mp4, td / "qa2", "--platform", plat)
            j = json.loads((td / "qa2" / f"{lab}.qa.json").read_text())
            levels[(lab, plat)] = {x["check"]: x["level"] for x in j["results"]}["loudness"]
    ok &= check("verify_export youtube: -16.5 accepted, -15.5 warned",
                levels[("a165", "youtube")] == "INFO" and levels[("a155", "youtube")] == "WARN")
    ok &= check("verify_export reel: -16.5 and -15.5 both accepted (-17 to -15)",
                levels[("a165", "reel")] == "INFO" and levels[("a155", "reel")] == "INFO")
    run(S / "verify_export.py", td / "a155.mp4", td / "qa3", "--platform", "youtube", "--lufs-range", "-16", "-15")
    j = json.loads((td / "qa3" / "a155.qa.json").read_text())
    ok &= check("verify_export --lufs-range override", {x["check"]: x["level"] for x in j["results"]}["loudness"] == "INFO")
    # passage mode CLI keeps the file timeline and writes the passage block
    r = run(S / "audio_qa.py", pink, "--start", "6", "--end", "8", "--context", "3", "--out", td / "aqp")
    js = next((td / "aqp").glob("*.audio-qa.json"), None)
    j = json.loads(js.read_text()) if js else {}
    ok &= check("audio_qa --start/--end: passage on the file timeline",
                r.returncode == 0 and j.get("passage", {}).get("start") == 6.0 and j["summary"]["t0"] == 3.0)
    # feedback CLI appends to FILM_EDITOR_HOME/listening-feedback.jsonl
    home = td / "fe-home"
    env = dict(os.environ, FILM_EDITOR_HOME=str(home))
    r = subprocess.run([sys.executable, "-I", str(S / "audio_qa.py"), "feedback", str(pink), "--start", "5", "--end", "7",
                        "--note", "a bit harsh", "--context", "4"], capture_output=True, text=True, env=env)
    fb = home / "listening-feedback.jsonl"
    rec = json.loads(fb.read_text().splitlines()[-1]) if fb.exists() else {}
    ok &= check("audio_qa feedback appends a record", r.returncode == 0 and rec.get("categories") == ["harsh"] and rec.get("before"))
    # cached profiles: measured once, then cached until the file changes
    proj = td / "proj"; proj.mkdir(); (proj / "CLAUDE.md").write_text("test project\n")
    src = proj / "pink.wav"; shutil.copy(pink, src)
    outs = []
    for i in range(3):
        if i == 2:
            os.utime(src, (time.time() + 5, time.time() + 5))
        outs.append(run(S / "audio_profile.py", src, "--no-music").stdout)
    prof = next((proj / ".film-editor" / "audio-profiles").glob("pink-*.json"), None)
    pj = json.loads(prof.read_text()) if prof else {}
    ok &= check("audio_profile: measured, cached, re-measured after mtime change",
                "0 cached" in outs[0] and "1 cached" in outs[1] and "0 cached" in outs[2])
    ok &= check("audio_profile: keyed JSON with series and floor",
                pj.get("key", {}).get("size") == src.stat().st_size and len(pj.get("series_1s", {}).get("S", [])) >= 10
                and pj.get("noise_floor_dbfs") is not None)
    return ok


def export_measurement_evidence(td):
    summary = "Summary:\n  Integrated loudness:\n    I: -16.5 LUFS\n  Loudness range:\n    LRA: 1.0 LU\n"
    peak = "  True peak:\n    Peak: -3.0 dBFS"
    ok = True
    for label, stderr, status in (
        ("partial decode", summary + peak, 1),
        ("missing summary", "I: -16.5 LUFS\n" + peak, 0),
        ("missing integrated loudness", "Summary:\n  Loudness range:\n    LRA: 1.0 LU\n" + peak, 0),
        ("missing true peak", summary, 0),
        ("split measurement", summary + peak + "\n" + summary + peak, 0),
    ):
        out = td / f"qa-{label}"
        env = dict(os.environ, PATH=fake_audio_meter(td, stderr, status))
        p = subprocess.run([sys.executable, "-I", str(S / "verify_export.py"), str(td / "tone.mp4"), str(out)],
                           capture_output=True, text=True, env=env)
        report = json.loads((out / "tone.qa.json").read_text())
        rows = {r["check"]: r["level"] for r in report["results"]}
        ok &= check(f"verify_export blocks {label}",
                    p.returncode == 1 and report["verdict"] == "FAIL" and rows.get("audio measurement") == "FAIL"
                    and rows.get("abrupt audio change") != "PASS" and rows.get("true peak") != "PASS")

    out = td / "measurement-qa"
    dropout = "\nsilence_start: 2\nsilence_end: 3\n"
    env = dict(os.environ, PATH=fake_audio_meter(td, summary + peak + dropout))
    subprocess.run([sys.executable, "-I", str(S / "verify_export.py"), str(td / "tone.mp4"), str(out)],
                   capture_output=True, text=True, env=env, check=True)
    report = json.loads((out / "tone.qa.json").read_text())
    rows = {r["check"]: r["level"] for r in report["results"]}
    ok &= check("verify_export reports a measured dropout even if momentary samples are missing",
                rows.get("true peak") == "PASS" and rows.get("audio silence") == "WARN"
                and rows.get("abrupt audio change") == "WARN")

    for label, audio, warning in (
        ("silent", ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-c:a", "pcm_s16le"], "audio silence"),
        ("video-only", [], "audio stream"),
    ):
        file = td / f"{label}.mkv"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=30:d=1",
                        *audio, "-c:v", "libx264", "-shortest", str(file)], check=True)
        p = run(S / "verify_export.py", file, out)
        report = json.loads((out / f"{label}.qa.json").read_text())
        ok &= check(f"verify_export reports {label} without a measurement failure",
                    p.returncode == 0 and report["verdict"] == "PASS with warnings"
                    and any(r["level"] == "WARN" and r["check"] == warning for r in report["results"]))

    intact = td / "intact.mkv"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=30:d=2",
                    "-f", "lavfi", "-i", "sine=r=48000:d=2", "-c:v", "libx264", "-c:a", "pcm_s16le",
                    "-shortest", str(intact)], check=True)
    truncated = td / "truncated.mkv"
    payload = intact.read_bytes()
    truncated.write_bytes(payload[:len(payload) * 3 // 4])
    p = run(S / "verify_export.py", truncated, out)
    report = json.loads((out / "truncated.qa.json").read_text())
    ok &= check("verify_export blocks real truncated audio even when FFmpeg prints a plausible summary",
                p.returncode == 1 and any(r["check"] == "audio measurement" and r["level"] == "FAIL"
                for r in report["results"]))

    multitrack = td / "multitrack.mkv"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=30:d=1",
                    "-f", "lavfi", "-i", "sine=r=48000:d=1", "-f", "lavfi", "-i",
                    "aevalsrc=0.95*sin(2*PI*440*t)|0.95*sin(2*PI*440*t):s=48000:d=1",
                    "-map", "0:v", "-map", "1:a", "-map", "2:a", "-disposition:a:0", "0",
                    "-disposition:a:1", "default", "-c:v", "libx264", "-c:a", "pcm_s16le",
                    str(multitrack)], check=True)
    p = run(S / "verify_export.py", multitrack, out)
    report = json.loads((out / "multitrack.qa.json").read_text())
    ok &= check("verify_export measures the default mix instead of a quieter alternate audio stream",
                p.returncode == 1 and report["spec"]["audio"]["channels"] == 2
                and any(r["check"] == "true peak" and r["level"] == "FAIL" for r in report["results"]))
    return ok


def picture_only_continuity(td):
    ffmpeg = ["ffmpeg", "-nostdin", "-v", "error"]
    before = td / "continuity-before.mp4"
    picture = td / "continuity-picture.mp4"
    audio = td / "continuity-audio.mp4"
    shifted = td / "continuity-shifted.mp4"
    switched = td / "continuity-switched.mp4"
    silent = td / "continuity-silent.mp4"
    subprocess.run(ffmpeg + ["-f", "lavfi", "-i", "testsrc2=s=64x64:r=10:d=1",
                             "-f", "lavfi", "-i", "sine=r=48000:d=1",
                             "-f", "lavfi", "-i", "sine=f=613:r=48000:d=1",
                             "-map", "0:v", "-map", "1:a", "-map", "2:a",
                             "-disposition:a:0", "default", "-disposition:a:1", "0",
                             "-c:v", "mpeg4", "-c:a", "aac", str(before)], check=True)
    base = ffmpeg + ["-i", str(before)]
    subprocess.run(base + ["-map", "0", "-vf", "negate", "-c:v", "mpeg4", "-c:a", "copy", str(picture)], check=True)
    subprocess.run(base + ["-map", "0", "-c", "copy", "-c:a:1", "aac", "-filter:a:1", "volume=0.5",
                           str(audio)], check=True)
    subprocess.run(base + ["-itsoffset", "0.25", "-i", str(before), "-map", "0:v", "-map", "1:a",
                           "-c", "copy", str(shifted)], check=True)
    subprocess.run(base + ["-map", "0", "-c", "copy", "-disposition:a:0", "0", "-disposition:a:1", "default",
                           str(switched)], check=True)
    subprocess.run(base + ["-map", "0:v", "-c", "copy", str(silent)], check=True)

    def compare(other):
        return run(S / "audio_qa.py", "continuity", before, other)

    result = compare(picture)
    report = json.loads(result.stdout)
    ok = check("continuity binds unchanged decoded audio to two different exports",
               result.returncode == 0 and report["matched"] and report["before"]["sha256"] != report["after"]["sha256"]
               and len(report["after"]["streams"]) == 2)
    result = compare(audio)
    report = json.loads(result.stdout)
    first, second = report["before"]["streams"], report["after"]["streams"]
    ok &= check("continuity detects a change on the alternate audio stream",
                result.returncode == 1 and not report["matched"] and first[0] == second[0] and first[1] != second[1])
    ok &= check("continuity detects retimed audio", compare(shifted).returncode == 1)
    result = compare(switched)
    report = json.loads(result.stdout)
    first, second = report["before"]["streams"], report["after"]["streams"]
    ok &= check("continuity detects a switched playback default even when both decoded tracks match",
                result.returncode == 1 and not report["matched"]
                and [row["default"] for row in first] == [True, False]
                and [row["default"] for row in second] == [False, True]
                and [row["sha256"] for row in first] == [row["sha256"] for row in second])
    result = compare(silent)
    ok &= check("continuity rejects a missing audio stream", result.returncode == 2 and not result.stdout)
    return ok


def main():
    ok = True
    r = run(S / "audio_qa.py", "--self-test")
    print(r.stdout.strip())
    ok &= r.returncode == 0
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        mp4 = td / "tone.mp4"
        # 6 s 1080p30 black + sine at -6 dBFS peak (true peak above -2: must FAIL by default, PASS with --tp-limit 0)
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:s=1920x1080:r=30:d=6",
                        "-f", "lavfi", "-i", "aevalsrc=0.9*sin(2*PI*440*t)|0.9*sin(2*PI*440*t):s=48000:d=6",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-color_primaries", "bt709", "-color_trc", "bt709",
                        "-colorspace", "bt709", "-c:a", "aac", "-shortest", str(mp4)], check=True)
        def tp_level(*extra):
            out = td / "qa"
            run(S / "verify_export.py", mp4, out, "--platform", "youtube", *extra)
            j = json.loads((out / "tone.qa.json").read_text())
            return {x["check"]: x["level"] for x in j["results"]}
        d = tp_level()
        c1 = d.get("true peak") == "FAIL" and d.get("loudness") == "WARN"
        d = tp_level("--tp-limit", "0", "--lufs-target", "-3")
        c2 = d.get("true peak") == "PASS"
        for name, v in (("verify_export default: -2 dBTP limit and loudness range WARN", c1),
                        ("verify_export backward-compatible flags", c2)):
            print(("PASS  " if v else "FAIL  ") + name)
            ok &= v
        r = run(S / "audio_qa.py", mp4, "--out", td / "aq", "--platform", "youtube")
        j = json.loads((td / "aq" / "tone.audio-qa.json").read_text())
        c3 = r.returncode == 0 and j["summary"]["integrated_lufs"] is not None and len(j["series_1s"]["S"]) >= 5
        print(("PASS  " if c3 else "FAIL  ") + "audio_qa on a video file")
        ok &= c3
        ok &= export_measurement_evidence(td)
        ok &= picture_only_continuity(td)
        ok &= audio_aware(td)
    print("tests", "PASSED" if ok else "FAILED")
    return 0 if ok else 1


# the same run under unittest discovery (python3 -m unittest discover -s tests)
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fe_testkit import fake_audio_meter, main_testcase  # noqa: E402
Main = main_testcase(__name__, main)


if __name__ == "__main__":
    sys.exit(main())
