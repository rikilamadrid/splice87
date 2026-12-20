---
name: voice-lab
description: "SPLICE87 Voice Lab: local, consent-first voice cloning and narration. Register an authorised voice, ingest and clean its recordings, build performance profiles (Qwen3-TTS / Chatterbox via MLX, offline), audition engines blind, narrate an approved script by scene and paragraph, regenerate single paragraphs, export 48 kHz PCM WAV, subtitles and transcripts for Premiere. Use when the user or another SPLICE87 agent wants narration or voice-over in a consenting person's own voice, a voice recording kit, voice auditions, or /voice-lab."
license: MIT
compatibility: Part of SPLICE87 (repository root two folders up from this file). macOS on Apple Silicon for generation (MLX); Python 3.11+, ffmpeg/ffprobe; whisper.cpp for transcription; uv to create the engine environment.
metadata:
  version: "1.36.0"
  author: "Lamadrid Labs"
  repository: "https://github.com/rikilamadrid/splice87"
---

# voice-lab (SPLICE87 Voice Lab)

The instructions live once, in the repository root. This file routes to them.

1. Resolve this folder's link first, then take its grandparent: that is the SPLICE87 repository root. Run every
   command as `python3 <repository root>/scripts/voice_lab.py <verb>`; never resolve paths against `compat/voice-lab/`.
2. Read `<repository root>/references/voice-lab.md` and follow it completely: consent first, private data only in the
   configured library and session folders, one engine at a time, a human approves a voice after listening.
3. Verbs: `doctor`, `init`, `setup`, `register`, `ingest`, `clone`, `train` (refused unless the engine can fine-tune on
   this host), `list`, `audition`, `narrate`, `regenerate`, `export`, `approve`, `archive`, `lexicon`. Start with
   `doctor`; with no configuration, ask the owner where the library, engine home and archive go.
4. Recording sessions use `<repository root>/references/voice-lab-recording-kit.md` (quick test first).
5. Inside a film production, also follow the root `SKILL.md` session start; narration lands in the production's own
   folder and is exported for the edit with `export`.
