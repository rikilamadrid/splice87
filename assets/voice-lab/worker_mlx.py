#!/usr/bin/env python3
"""Voice Lab engine worker for MLX Audio (Apple Silicon). Runs INSIDE the Voice Lab engine environment, never in the
host Python: scripts/voice_lab.py starts it as a separate, niced process, one at a time, and the process exits when
the job is done so the model's memory is returned to the system.

It lives under assets/ (not scripts/) because it imports mlx and mlx_audio; scripts/ is standard library only.

  <engine python> worker_mlx.py JOB.json RESULT.json

JOB.json (written by voice_lab.py):
  {"family": "qwen3" | "chatterbox", "model": "<hf repo>", "revision": "<commit>",
   "items": [{"id": "S01.P1.c1.t1", "text": "...", "lang": "en" | "es", "ref_audio": "/abs/ref.wav",
              "ref_text": "exact transcript of ref_audio", "seed": 1234, "out": "/abs/out.wav",
              "params": {"temperature": 0.7, "exaggeration": 0.5, "cfg_weight": 0.5}}]}

RESULT.json: {"ok": bool, "load_s": float, "peak_memory_gb": float, "items": [{"id", "ok", "out", "sample_rate",
  "audio_s", "processing_s", "rtf", "error"}]}. Model files are read from the shared Hugging Face cache at the pinned
revision; the worker never uploads anything. HF_HUB_OFFLINE=1 is set by the host once the model is cached.

Continuity (qwen3 only; an item without "context" behaves exactly as before):
  "context": [{"item": "<id of an earlier item>"} | {"audio": "/abs/previous.wav"}, ... each with "text"] is speech that
  comes just before this item. The engine continues a recording, so the context is appended to the reference and the new
  words follow on from it. The voice identity is still taken from the genuine reference alone, so a chain cannot drift
  away from the person. An item whose context failed is not attempted.
Job options: "cache_limit_gb" caps memory MLX keeps for reuse (it never changes the audio); "probe": true loads only the
speech tokenizer and reports its real error; "embed": [{"id", "audio", "ref_audio"}] adds "similarity" results, the
cosine between a clip's voice embedding and the reference's. A measurement, not a judgement.
RESULT.json also has "footprint_gb": the process memory macOS charges for, after loading and at its peak.
"""
import contextlib
import ctypes
import io
import json
import os
import sys
import time
from pathlib import Path

QWEN_LANG = {"en": "english", "es": "spanish"}
QWEN_PARAMS = ("temperature", "top_k", "top_p", "repetition_penalty", "max_tokens", "speed")
QWEN_TOKENS_PER_S = 12.5          # Qwen3-TTS 12Hz codec frames per second of audio
CHATTERBOX_TOKENS_PER_S = 25.0    # Chatterbox speech tokens per second of audio
CHATTERBOX_PARAMS = ("exaggeration", "cfg_weight", "temperature", "repetition_penalty", "min_p", "top_p",
                     "max_new_tokens", "speed")


def hopeless(done, items):
    """Why the rest of the batch would fail too, or None: nothing has worked yet, and the engine either says that a part
    of the model is not loaded or has failed with the same words on two different texts and every reference it could be
    blamed on (two, or the only one in the batch). A runaway or silent take depends on its seed and never condemns the batch."""
    if not done or any(r["ok"] for r in done):
        return None
    last = done[-1]["error"]
    if "not loaded" in last:
        return last
    if "runaway generation" in last or "returned no audio" in last:
        return None
    same = [i for r, i in zip(done, items) if r["error"] == last]
    if len({i["text"] for i in same}) > 1 and \
            len({i["ref_audio"] for i in same}) >= min(2, len({i["ref_audio"] for i in items})):
        return last
    return None


CONTEXT_GAP_S = 0.30              # silence between the reference and the context, and between context clips


def footprint_gb():
    """(now, lifetime peak) of this process as macOS charges it (proc_pid_rusage), or (None, None). mx.get_peak_memory
    leaves out MLX's reuse cache and everything outside MLX, which is how a 17 GB start-up was declared as 9."""
    if sys.platform != "darwin":
        return None, None
    buf = (ctypes.c_uint64 * 64)()      # rusage_info_v4: a 16-byte uuid, then 64-bit counters
    try:
        if ctypes.CDLL("/usr/lib/libproc.dylib").proc_pid_rusage(os.getpid(), 4, ctypes.byref(buf)):
            return None, None
    except OSError:
        return None, None
    return round(buf[2 + 7] / 1e9, 2), round(buf[2 + 28] / 1e9, 2)


def trim_tail(x, sr, keep_s=0.12):
    """The clip up to its last audible moment (45 dB under its loud parts), plus a short tail."""
    import numpy as np
    h = max(1, sr // 100)
    n = len(x) // h
    if n < 5:
        return x
    e = 20 * np.log10(np.sqrt((x[:n * h].reshape(n, h) ** 2).mean(1)) + 1e-9)
    on = np.flatnonzero(e > np.percentile(e, 95) - 45)
    return x[:min(len(x), int((on[-1] + 1) * h + keep_s * sr))] if len(on) else x


def prompt_with_context(ref, context, sr):
    """Reference samples, then each previous clip after a short silence: the recording the engine continues."""
    import numpy as np
    gap = np.zeros(int(CONTEXT_GAP_S * sr), dtype=np.float32)
    parts = [trim_tail(ref, sr)]
    for c in context:
        parts += [gap, trim_tail(c, sr)]
    return np.concatenate(parts + [gap])


def quiet_load(fn, *args):
    """Call a loader and keep what it prints: mlx-audio reports a broken speech tokenizer only as a printed warning."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        value = fn(*args)
    warnings = [x.strip() for x in out.getvalue().splitlines() if x.strip().startswith("Warning:")]
    return value, "; ".join(warnings)


def warm(path, only=None):
    """Read the model's files once, in order, before the GPU needs them; (seconds, GB, the open files). Hold the open files
    until the model is loaded: a closed file can lose its place in memory while the system's file table is full. One
    sequential read is far quicker on a spinning disk than reads on demand."""
    t, size, held = time.time(), 0, []
    root = Path(path) / only if only else Path(path)
    for f in sorted(p for p in root.rglob("*") if p.is_file() and not p.name.startswith("._")):
        held.append(open(f, "rb", buffering=0))  # noqa: SIM115 - closed by the caller once the model is loaded
        while b := held[-1].read(8 << 20):
            size += len(b)
    return round(time.time() - t, 2), round(size / 1e9, 2), held


@contextlib.contextmanager
def eager_weights(mx):
    """Every weight file is fully read (by the CPU) when it is opened. MLX otherwise reads it inside the GPU work that first
    uses it, and a slow drive turns that wait into a Metal GPU timeout."""
    lazy = mx.load

    def load(*a, **k):
        weights = lazy(*a, **k)
        mx.eval(weights[0] if isinstance(weights, tuple) else weights)
        return weights
    mx.load = load
    try:
        yield
    finally:
        mx.load = lazy


def probe(job, path):
    """Load only the speech tokenizer (0.7 GB), through the same code path as a full load."""
    from mlx_audio.tts.models.qwen3_tts.qwen3_tts import Model

    class Holder:
        speech_tokenizer = None

        def load_speech_tokenizer(self, t):
            self.speech_tokenizer = t

        def load_generate_config(self, _):
            pass
    holder, why = quiet_load(Model.post_load_hook, Holder(), Path(path))
    if holder.speech_tokenizer is None:
        return why or "speech_tokenizer/ is missing from the model folder"
    if not holder.speech_tokenizer.has_encoder:
        return "the speech tokenizer has no encoder: a voice cannot be cloned with this copy"
    return why if "tokenizer" in why.lower() else None


def main(job_path, result_path):
    job = json.loads(Path(job_path).read_text())
    begun = time.time()
    import mlx.core as mx                      # noqa: E402 - engine environment only
    import numpy as np
    from huggingface_hub import snapshot_download
    from mlx_audio.audio_io import write as audio_write
    from mlx_audio.tts.utils import load_model
    from mlx_audio.utils import load_audio
    if job["family"] == "qwen3":
        from transformers import AutoTokenizer  # noqa: F401 - opens thousands of files: before the model, not halfway

    if job.get("cache_limit_gb") is not None:
        mx.set_cache_limit(int(float(job["cache_limit_gb"]) * 1e9))
    result = {"ok": True, "items": [], "family": job["family"], "model": job["model"], "revision": job["revision"],
              "import_s": round(time.time() - begun, 2)}     # thousands of small files: minutes from a cold USB drive
    t0 = time.time()
    path = snapshot_download(job["model"], revision=job["revision"])
    result["warm_s"], result["model_gb"], held = warm(path, "speech_tokenizer" if job.get("probe") else None)
    if job.get("probe"):
        with eager_weights(mx):
            problem = probe(job, path)
        now_gb, peak_gb = footprint_gb()
        result.update(ok=not problem, problem=problem, load_s=round(time.time() - t0, 2),
                      footprint_gb={"peak": peak_gb, "after_load": now_gb})
        Path(result_path).write_text(json.dumps(result, indent=1))
        return 0 if result["ok"] else 1
    with eager_weights(mx):
        model, load_warning = quiet_load(load_model, Path(path))
    for f in held:
        f.close()
    result["load_s"] = round(time.time() - t0, 2)
    loaded_gb, load_peak_gb = footprint_gb()
    result["footprint_gb"] = {"after_load": loaded_gb, "load_peak": load_peak_gb}
    if job["family"] == "qwen3" and getattr(model, "speech_tokenizer", None) is None:
        stop = f"speech tokenizer not loaded: {load_warning or 'no reason given by the engine'}"
        result.update(ok=False, stopped=stop, items=[
            {"id": i["id"], "out": i["out"], "ok": False, "error": f"not attempted: {stop}"} for i in job["items"]])
        Path(result_path).write_text(json.dumps(result, indent=1))
        return 1
    made = {}                                   # id -> samples of this job's finished items, for later context
    wanted = {c["item"] for i in job["items"] for c in i.get("context") or [] if c.get("item")}
    allowed = QWEN_PARAMS if job["family"] == "qwen3" else CHATTERBOX_PARAMS
    for item in job["items"]:
        rec = {"id": item["id"], "out": item["out"], "ok": False}
        try:
            mx.random.seed(int(item.get("seed", 0)))
            np.random.seed(int(item.get("seed", 0)) % (2 ** 32))
            params = {k: v for k, v in (item.get("params") or {}).items() if k in allowed}
            kw = dict(text=item["text"], ref_audio=item["ref_audio"], verbose=False, **params)
            cap_s = float(item.get("max_audio_s") or 120)   # runaway guard: the host sizes it from the text
            if item.get("context"):
                if job["family"] != "qwen3":
                    raise RuntimeError("context needs an engine that continues a recording (qwen3)")
                lost = [c["item"] for c in item["context"] if c.get("item") and c["item"] not in made]
                if lost:
                    raise RuntimeError(f"its context {lost[0]} has no audio, so it was not attempted")
                rate = model.sample_rate
                ref = load_audio(item["ref_audio"], sample_rate=rate)
                clips = [made[c["item"]] if c.get("item") else
                         np.asarray(load_audio(c["audio"], sample_rate=rate), dtype=np.float32) for c in item["context"]]
                kw["ref_audio"] = mx.array(prompt_with_context(np.asarray(ref, dtype=np.float32), clips, rate))
                voice = model.extract_speaker_embedding(ref)        # the person, never the generated context
                model.extract_speaker_embedding = lambda _audio, *_a, **_k: voice
            if job["family"] == "qwen3":
                kw.update(ref_text=" ".join([item["ref_text"], *(c["text"] for c in item.get("context") or [])]),
                          lang_code=QWEN_LANG.get(item["lang"], item["lang"]),
                          split_pattern="⁣")           # one segment per call: the host chunks the text
                kw.setdefault("max_tokens", int(cap_s * QWEN_TOKENS_PER_S) + 16)
            else:
                kw.update(lang_code=item["lang"])
                kw.setdefault("max_new_tokens", int(cap_s * CHATTERBOX_TOKENS_PER_S) + 16)
            t1 = time.time()
            chunks, sr = [], None
            for seg in model.generate(**kw):
                chunks.append(np.asarray(seg.audio, dtype=np.float32).reshape(-1))
                sr = seg.sample_rate
                if sum(len(c) for c in chunks) / sr > cap_s:
                    raise RuntimeError(f"runaway generation: more than {cap_s:g} s of audio for this text; "
                                       "take discarded")
            if not chunks:
                raise RuntimeError("engine returned no audio")
            audio = np.concatenate(chunks)
            Path(item["out"]).parent.mkdir(parents=True, exist_ok=True)
            audio_write(item["out"], audio, sr)
            if item["id"] in wanted:
                made[item["id"]] = audio
            took = time.time() - t1
            rec.update(ok=True, sample_rate=sr, audio_s=round(len(audio) / sr, 3), processing_s=round(took, 2),
                       rtf=round(took / max(len(audio) / sr, 1e-6), 3))
        except Exception as e:                  # noqa: BLE001 - one failed take must not lose the others
            rec["error"] = f"{type(e).__name__}: {e}"[:500]
            result["ok"] = False
        finally:
            if item.get("context"):
                vars(model).pop("extract_speaker_embedding", None)
                getattr(model, "_icl_cache", {}).clear()            # every context is a new prompt: never reused
        rec["footprint_gb"] = footprint_gb()[0]
        result["items"].append(rec)
        mx.clear_cache()
        Path(result_path).write_text(json.dumps(result, indent=1))
        if stop := hopeless(result["items"], job["items"]):
            result["stopped"] = stop
            result["items"] += [{"id": i["id"], "out": i["out"], "ok": False, "error": f"not attempted: {stop}"}
                                for i in job["items"][len(result["items"]):]]
            break
    if job.get("embed") and not result.get("stopped"):
        refs = {}

        def voice_of(f):
            v = np.asarray(model.extract_speaker_embedding(load_audio(f, sample_rate=model.sample_rate)).astype(mx.float32))
            v = v.reshape(-1)
            return v / (np.linalg.norm(v) + 1e-9)
        result["similarity"] = []
        for e in job["embed"]:
            try:
                ref = refs.setdefault(e["ref_audio"], None)
                if ref is None:
                    ref = refs[e["ref_audio"]] = voice_of(e["ref_audio"])
                result["similarity"].append({"id": e["id"], "cosine": round(float(voice_of(e["audio"]) @ ref), 4)})
            except Exception as err:            # noqa: BLE001 - a measurement must not lose the audio already made
                result["similarity"].append({"id": e["id"], "error": f"{type(err).__name__}: {err}"[:300]})
    result["footprint_gb"]["peak"] = footprint_gb()[1]
    result["peak_memory_gb"] = round(mx.get_peak_memory() / 1e9, 2)
    result["total_s"] = round(time.time() - t0, 2)
    Path(result_path).write_text(json.dumps(result, indent=1))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))
