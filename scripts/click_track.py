#!/usr/bin/env python3
"""Click track for confirming a music map by ear (SPLICE87 skill). Standard library + ffmpeg.

Mixes clicks over a song at the positions music_analysis.py assumed, so the director can hear in a
minute whether bar 1 and the phrases are right: a high click on each bar start, a double click on
each phrase start, a soft low click on the other beats. The editor cannot hear; this is how the
map gets confirmed.

Usage:
  click_track.py TRACK MUSIC_JSON OUT.wav [--shift-beats N] [--seconds S]
  click_track.py TRACK MUSIC_JSON --confirm [--shift-beats N]

  --shift-beats N   move the assumed bar start N beats later (try 1, 2 or 3 if bar 1 sounds wrong)
  --seconds S       only render the first S seconds (default: whole track)
  --confirm         the director has listened and this bar start is right: write it into MUSIC_JSON
                    (bars and phrases recomputed, marked confirmed) and rewrite the matching
                    .markers.json if it sits next to it. Run it only after they have said so.
"""
import argparse, array, json, math, subprocess, sys, tempfile, wave
from pathlib import Path

SR = 44100


def burst(freq, ms, gain):
    n = int(SR * ms / 1000)
    return [gain * math.sin(2 * math.pi * freq * i / SR) * (1 - i / n) ** 2 for i in range(n)]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("track"); ap.add_argument("music_json"); ap.add_argument("out", nargs="?")
    ap.add_argument("--shift-beats", type=int, default=0); ap.add_argument("--seconds", type=float)
    ap.add_argument("--confirm", action="store_true")
    a = ap.parse_args()
    track = Path(a.track)
    if not track.is_file():  # local files only: never let ffmpeg open a URL
        sys.exit(f"not a local file: {track}")
    mpath = Path(a.music_json)
    m = json.loads(mpath.read_text())
    beats, per_bar = m["beats"], m["beats_per_bar_assumed"]
    per_phrase = per_bar * m["bars_per_phrase_assumed"]
    if a.confirm:
        import datetime
        k = a.shift_beats % per_bar
        m["bars"], m["phrases"] = beats[k::per_bar], beats[k::per_phrase]
        m["bar_start_shift_beats"] = k
        m["map_confirmed_by_ear"] = datetime.date.today().isoformat()
        m.setdefault("notes", []).append(f"Bar start confirmed by ear on {m['map_confirmed_by_ear']} (shifted {k} beat(s) from the estimate).")
        mpath.write_text(json.dumps(m, indent=1))
        mk = mpath.with_name(mpath.name.replace(".music.json", ".markers.json"))
        if mk.exists() and mk != mpath:
            sections = [{"time": sec["start"], "name": f"section {i + 1}"} for i, sec in enumerate(m.get("sections", [])) if sec["start"] > 0]
            mk.write_text(json.dumps([{"time": t, "name": f"phrase {i + 1}"} for i, t in enumerate(m["phrases"])] + sections, indent=1))
        print(f"{mpath}: bar start confirmed, shifted by {k} beat(s); {len(m['bars'])} bars, {len(m['phrases'])} phrases"
              + (f"; markers rewritten in {mk.name}" if mk.exists() and mk != mpath else ""))
        return
    if not a.out:
        sys.exit("give an output .wav path, or --confirm")
    if Path(a.out).exists() and not Path(a.out).name.endswith(".click.wav"):
        sys.exit(f"{a.out} exists and is not a click track (*.click.wav); choose another name")
    has_audio = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=index", "-of", "csv=p=0", str(track)],
                               capture_output=True, text=True).stdout.strip()
    if not has_audio:
        sys.exit(f"no audio stream in {track}")
    dur = min(a.seconds or m["duration_s"], m["duration_s"])
    buf = array.array("h", [0]) * int(SR * dur)
    kinds = {"beat": burst(800, 25, 0.25), "bar": burst(1600, 45, 0.6), "phrase": burst(2200, 45, 0.7)}

    def add(samples, t):
        start = int(t * SR)
        for i, v in enumerate(samples):
            if 0 <= start + i < len(buf):
                buf[start + i] = max(-32767, min(32767, buf[start + i] + int(v * 32767)))

    for i, t in enumerate(beats):
        if t >= dur:
            break
        k = i - a.shift_beats
        if k >= 0 and k % per_phrase == 0:
            add(kinds["phrase"], t); add(kinds["phrase"], t + 0.09)
        elif k >= 0 and k % per_bar == 0:
            add(kinds["bar"], t)
        else:
            add(kinds["beat"], t)

    with tempfile.TemporaryDirectory() as tmp:
        clicks = Path(tmp) / "clicks.wav"
        with wave.open(str(clicks), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes(buf.tobytes())
        p = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-t", f"{dur:.3f}", "-i", str(track), "-i", str(clicks),
                            "-filter_complex", "[0:a]volume=0.6[a];[1:a]pan=stereo|c0=c0|c1=c0[c];[a][c]amix=inputs=2:normalize=0:duration=first,alimiter=limit=0.9",
                            "-vn", "-ar", str(SR), str(a.out)], stdin=subprocess.DEVNULL, capture_output=True, text=True)
        if p.returncode:
            sys.exit(f"ffmpeg failed: {p.stderr[-300:]}")
    print(f"{a.out}: {dur:.1f} s, {m['bpm']} BPM, bar start shifted by {a.shift_beats} beat(s). "
          "High click = assumed bar start, double click = assumed phrase start.")


if __name__ == "__main__":
    import shutil as _shutil
    _missing = [t for t in ("ffmpeg", "ffprobe") if not _shutil.which(t)]
    if _missing and not {"-h", "--help"} & set(sys.argv[1:]):
        sys.exit(f"missing dependency: {', '.join(_missing)} not found on PATH. Install ffmpeg (macOS: brew install ffmpeg) and retry.")
    main()
