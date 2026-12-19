#!/usr/bin/env python3
"""Local, cached, timestamped multilingual transcription of catalogued videos (SPLICE87).

Optional capability. Needs whisper.cpp's `whisper-cli` (macOS: `brew install whisper-cpp`, MIT), ffmpeg,
and a ggml model the director downloads. Discovery is shared with song_manifest.py (whisper_local.py): model
--model, else FILM_EDITOR_WHISPER_MODEL, else <data home>/models/ggml-large-v3-turbo.bin; binary --whisper-cli,
else FILM_EDITOR_WHISPER_CLI, else whisper-cli; the VAD model ggml-silero-v5.1.2.bin in models/ is optional.
Audio never leaves the machine. Nothing is written next to the media.

  transcribe.py CATALOG [OUTDIR] [--ids-file F] [--limit N] [--workers 2] [--threads 6] [--lang auto|<code>]
                [--prompt TEXT] [--model PATH] [--vad-model PATH] [--whisper-cli PATH] [--force] [--min-dur 1.5]

For each video with audio (fetch_state='done', transcribe_state!='done', at least --min-dur seconds):
  1. extract 16 kHz mono WAV to a temporary file (deleted afterwards)
  2. whisper-cli with VAD when the VAD model exists, language detected per file (--lang auto) or fixed,
     full JSON with token probabilities
  3. segments go to the catalogue's `segments` table (kind='speech') with confidence = mean token
     probability and flags: uncertain (confidence < 0.55), hallucination-pattern (subtitle credits,
     "thanks for watching" and the like), non-speech, repetition (a loop of 3+ identical lines is collapsed)
OUTDIR defaults to <project>/.film-editor/transcripts (private, never committed).
Cache: OUTDIR/<asset key>.json holds the raw whisper output and the managed file's hash; re-runs reuse it.
Model provenance: on every run (cached or not) the file name, size and SHA-256 of the model (and VAD model) go to the production's
<project>/.film-editor/model_provenance.json (model_provenance.py), with the source and licence the director
declared, else "user-supplied, unverified".
Uncertain text is stored as uncertain, never cleaned up into words nobody said. --prompt can carry
names and vocabulary to bias recognition; it is local only. See references/media-intelligence.md.
"""
import argparse, concurrent.futures as cf, json, os, re, shutil, sqlite3, subprocess, sys, tempfile, threading, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import whisper_local as W  # noqa: E402
import model_provenance as MP  # noqa: E402
from media_catalog import default_dir, private_out  # noqa: E402

HALLU = re.compile(r"(subt[ií]tulos|amara\.org|gracias por ver|thanks? for watching|suscr[ií]bete|subscribe|"
                   r"♪|\[m[uú]sica\]|\(m[uú]sica\)|\[music\]|\(music\)|www\.|transcribed by|copyright)", re.I)
UNCERTAIN_BELOW = 0.55


def need(tool, hint):
    if not (shutil.which(tool) or (os.sep in tool and os.path.isfile(tool))):
        sys.exit(f"missing dependency: {tool} not found on PATH. {hint}")


def key_of(aid):
    return re.sub(r"[^A-Za-z0-9_-]", "_", aid.split(":")[-1])


def run_one(path, a):
    with tempfile.TemporaryDirectory(prefix="fe-tr-") as tmp:
        wav = Path(tmp) / "a.wav"
        r = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", path, "-vn", "-ac", "1", "-ar", "16000",
                            "-c:a", "pcm_s16le", str(wav)], capture_output=True, text=True)
        if r.returncode or not wav.exists() or wav.stat().st_size < 32000:
            return None, "no usable audio"
        cmd = [a.whisper_cli, "-m", a.model, "-f", str(wav), "-l", a.lang, "-oj", "-ojf", "-of", str(Path(tmp) / "o"),
               "-t", str(a.threads), "-np", "-sns", "-mc", "0"]   # -mc 0: no context carry, fewer loops
        if a.vad_model and os.path.exists(a.vad_model):
            cmd += ["--vad", "-vm", a.vad_model, "-vt", "0.45", "-vspd", "200", "-vsd", "300", "-vp", "120"]
        if a.prompt: cmd += ["--prompt", a.prompt]
        t0 = time.time(); r = subprocess.run(cmd, capture_output=True, text=True); el = time.time() - t0
        j = Path(tmp) / "o.json"
        if r.returncode or not j.exists():
            return None, "whisper failed: " + r.stderr[-300:]
        # surrogateescape: whisper.cpp may split a UTF-8 character across tokens; the cache keeps those bytes
        raw = json.loads(j.read_bytes().decode("utf-8", "surrogateescape")); raw["_elapsed_s"] = round(el, 2)
        return raw, None


def segments_from(raw):
    """whisper.cpp full JSON (-oj -ojf) -> (language, [segment]) with confidence and flags."""
    lang = (raw.get("result") or {}).get("language")
    out = []
    for s in raw.get("transcription", []):
        text = (s.get("text") or "").encode("utf-8", "surrogateescape").decode("utf-8", "replace").strip()
        if not text: continue
        toks = [t for t in s.get("tokens", []) if not (t.get("text", "").startswith("[_") or t.get("text", "").startswith("<|"))]
        conf = round(sum(t.get("p", 0) for t in toks) / len(toks), 3) if toks else 0.0
        off = s.get("offsets", {}); t0 = off.get("from", 0) / 1000; t1 = off.get("to", 0) / 1000
        flags = []
        if conf < UNCERTAIN_BELOW: flags.append("uncertain")
        if HALLU.search(text): flags.append("hallucination-pattern")
        if re.fullmatch(r"[\W\s]*", text): flags.append("non-speech")
        out.append(dict(t0=t0, t1=t1, lang=lang, text=text, conf=conf, flags=flags))
    # collapse whisper repetition loops (same text 3+ times in a row)
    clean = []
    for s in out:
        if len(clean) >= 2 and clean[-1]["text"] == s["text"] == clean[-2]["text"]:
            if "repetition" not in clean[-1]["flags"]: clean[-1]["flags"].append("repetition")
            continue
        clean.append(s)
    return lang, clean


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("catalog"); ap.add_argument("outdir", nargs="?"); ap.add_argument("--ids-file"); ap.add_argument("--limit", type=int)
    ap.add_argument("--workers", type=int, default=2); ap.add_argument("--threads", type=int, default=6)
    ap.add_argument("--lang", default="auto"); ap.add_argument("--prompt")
    ap.add_argument("--model", help="ggml model (default: FILM_EDITOR_WHISPER_MODEL, else <data home>/models/...)")
    ap.add_argument("--vad-model", help="optional Silero VAD model (default: <data home>/models/ggml-silero-v5.1.2.bin)")
    ap.add_argument("--whisper-cli", help="whisper.cpp binary (default: FILM_EDITOR_WHISPER_CLI, else whisper-cli)")
    ap.add_argument("--force", action="store_true"); ap.add_argument("--min-dur", type=float, default=1.5)
    a = ap.parse_args()
    a.model, a.vad_model, a.whisper_cli = str(W.model_path(a.model)), str(W.vad_model_path(a.vad_model)), W.cli(a.whisper_cli)
    need(a.whisper_cli, "Optional local transcription: `brew install whisper-cpp` (MIT) after the director agrees; "
                        "see references/media-intelligence.md.")
    need("ffmpeg", "Install FFmpeg (macOS: brew install ffmpeg) and retry.")
    if not os.path.exists(a.model):
        sys.exit(f"missing dependency: model {a.model} not found. Ask the director before downloading a ggml model "
                 "(for example ggml-large-v3-turbo.bin from the whisper.cpp model repository) into "
                 f"{W.models_dir()}; see references/media-intelligence.md.")
    out = private_out(a.outdir or default_dir(a.catalog, "transcripts")); out.mkdir(mode=0o700, parents=True, exist_ok=True)
    base = default_dir(a.catalog, "x").parent                # <project>/.film-editor next to a project catalogue
    project = base.parent if base.name == ".film-editor" else base
    used = [MP.model_record(a.model, "transcription", project)]
    if a.vad_model and os.path.exists(a.vad_model):
        used.append(MP.model_record(a.vad_model, "vad", project))
    for rec in used:                         # recorded on every run, cached or not: the production's transcripts
        MP.note(project, rec, "transcribe")  # (new or cached) rest on this model
    con = sqlite3.connect(a.catalog, timeout=60, check_same_thread=False); lock = threading.Lock()
    have = {r[1] for r in con.execute("PRAGMA table_info(assets)")}
    if not have:
        sys.exit("no `assets` table: create the catalogue with media_catalog.py first")
    if "code" not in have:
        con.execute("ALTER TABLE assets ADD COLUMN code TEXT")
    q = ("SELECT id, local_path, local_sha, duration FROM assets WHERE kind='video' AND fetch_state='done' "
         "AND coalesce(audio,1)=1 AND coalesce(duration,99)>=?" + ("" if a.force else " AND transcribe_state!='done'") + " ORDER BY created")
    rows = con.execute(q, (a.min_dur,)).fetchall()
    if a.ids_file:
        want = set(Path(a.ids_file).read_text().split())
        codes = {r[0]: r[1] for r in con.execute("SELECT id, code FROM assets")}
        rows = [r for r in rows if r[0] in want or codes.get(r[0]) in want]
    if a.limit: rows = rows[: a.limit]
    total_audio = sum(r[3] or 0 for r in rows)
    print(json.dumps(dict(to_transcribe=len(rows), audio_min=round(total_audio / 60, 1))), flush=True)
    stats = dict(done=0, cached=0, failed=0, audio_s=0.0, compute_s=0.0)

    def job(r):
        aid, path, sha, dur = r; cache = out / (key_of(aid) + ".json")
        if not sha and path and os.path.exists(path):      # fs assets have no managed-copy hash: use size:mtime
            sha = f"{os.path.getsize(path)}:{int(os.path.getmtime(path))}"
        raw = None; cached = False
        if cache.exists() and not a.force:
            c = json.loads(cache.read_text())
            if c.get("_sha") == sha: raw = c; cached = True
        if raw is None:
            raw, err = run_one(path, a)
            if raw is None: return aid, None, err, False, dur
            raw["_sha"] = sha; raw["_model"] = os.path.basename(a.model); raw["_lang_arg"] = a.lang
            raw["_model_sha256"] = used[0]["sha256"]
            cache.write_text(json.dumps(raw))   # ASCII escapes: split-character bytes survive the round trip
        return aid, raw, None, cached, dur

    import resource_broker as RB   # whisper is heavy: reserve it host-wide; fewer workers when busy (logged)
    try:
        with RB.reservation("transcribe:%s" % Path(a.catalog).resolve(), "heavy", cores=0.5, mem_gb=0.5,
                            workers={"max": max(1, a.workers), "per_mem_gb": 2.0, "per_cores": a.threads},
                            command="transcribe.py %s" % a.catalog) as held:
            workers = held.workers or 1
            if workers < a.workers:
                print(json.dumps(dict(workers=workers, requested=a.workers, note="the host resource broker reduced "
                                      "the worker count; the transcripts are the same")), flush=True)
            _transcribe_all(rows, job, workers, con, lock, stats, a)
    except RB.BrokerError as e:
        sys.exit("transcribe: resource broker: %s" % e)


def _transcribe_all(rows, job, workers, con, lock, stats, a):
    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        for aid, raw, err, cached, dur in ex.map(job, rows):
            with lock:
                if raw is None:
                    stats["failed"] += 1
                    con.execute("UPDATE assets SET transcribe_state=? WHERE id=?", ("none" if err == "no usable audio" else "error", aid))
                else:
                    lang, segs = segments_from(raw)
                    con.execute("DELETE FROM segments WHERE asset_id=? AND kind='speech'", (aid,))
                    con.executemany("INSERT INTO segments(asset_id,t0,t1,kind,lang,text,conf,src) VALUES(?,?,?,?,?,?,?,?)",
                                    [(aid, s["t0"], s["t1"], "speech", s["lang"], s["text"], s["conf"],
                                      json.dumps(dict(model=raw.get("_model"), flags=s["flags"]))) for s in segs])
                    con.execute("UPDATE assets SET transcribe_state='done' WHERE id=?", (aid,))
                    stats["cached" if cached else "done"] += 1
                    if not cached: stats["audio_s"] += dur or 0; stats["compute_s"] += raw.get("_elapsed_s", 0)
                con.commit()
                n = stats["done"] + stats["cached"] + stats["failed"]
                if n % 10 == 0 or n == len(rows): print(json.dumps(stats), flush=True)
    if stats["compute_s"]: stats["realtime_factor"] = round(stats["audio_s"] / stats["compute_s"], 1)
    print(json.dumps(stats))


if __name__ == "__main__":
    main()
