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
"""
import json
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


def main(job_path, result_path):
    job = json.loads(Path(job_path).read_text())
    import mlx.core as mx                      # noqa: E402 - engine environment only
    import numpy as np
    from huggingface_hub import snapshot_download
    from mlx_audio.audio_io import write as audio_write
    from mlx_audio.tts.utils import load_model

    result = {"ok": True, "items": [], "family": job["family"], "model": job["model"], "revision": job["revision"]}
    t0 = time.time()
    path = snapshot_download(job["model"], revision=job["revision"])
    model = load_model(Path(path))
    result["load_s"] = round(time.time() - t0, 2)
    allowed = QWEN_PARAMS if job["family"] == "qwen3" else CHATTERBOX_PARAMS
    for item in job["items"]:
        rec = {"id": item["id"], "out": item["out"], "ok": False}
        try:
            mx.random.seed(int(item.get("seed", 0)))
            np.random.seed(int(item.get("seed", 0)) % (2 ** 32))
            params = {k: v for k, v in (item.get("params") or {}).items() if k in allowed}
            kw = dict(text=item["text"], ref_audio=item["ref_audio"], verbose=False, **params)
            cap_s = float(item.get("max_audio_s") or 120)   # runaway guard: the host sizes it from the text
            if job["family"] == "qwen3":
                kw.update(ref_text=item["ref_text"], lang_code=QWEN_LANG.get(item["lang"], item["lang"]),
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
            took = time.time() - t1
            rec.update(ok=True, sample_rate=sr, audio_s=round(len(audio) / sr, 3), processing_s=round(took, 2),
                       rtf=round(took / max(len(audio) / sr, 1e-6), 3))
        except Exception as e:                  # noqa: BLE001 - one failed take must not lose the others
            rec["error"] = f"{type(e).__name__}: {e}"[:500]
            result["ok"] = False
        result["items"].append(rec)
        mx.clear_cache()
        Path(result_path).write_text(json.dumps(result, indent=1))
        if stop := hopeless(result["items"], job["items"]):
            result["stopped"] = stop
            result["items"] += [{"id": i["id"], "out": i["out"], "ok": False, "error": f"not attempted: {stop}"}
                                for i in job["items"][len(result["items"]):]]
            break
    result["peak_memory_gb"] = round(mx.get_peak_memory() / 1e9, 2)
    result["total_s"] = round(time.time() - t0, 2)
    Path(result_path).write_text(json.dumps(result, indent=1))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))
