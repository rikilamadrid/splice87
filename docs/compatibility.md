# Compatibility

Statuses: **Tested** (exercised on real systems), **Supported by design** (meets the specification; not exercised), **Experimental**, **Unsupported**, **Planned**. Passing the Agent Skills specification is not the same as an integration test, and this page keeps the two apart.

## Agents

| Agent | Status | Evidence |
|---|---|---|
| Claude Code (macOS) | **Tested** | Global discovery from an unrelated folder, `/splice87` invocation (and the legacy `/film-editor`), automatic activation for editing requests and none for unrelated ones, on-demand reference loading, script paths resolved through the install links |
| Codex | **Tested on the independent route** | A fresh interactive workspace discovered the skill and completed planning, MLT rendering, measured mastering and export QA. [Interactive acceptance](https://github.com/rikilamadrid/splice87/issues/79#issuecomment-7465877512) |
| Other Agent Skills clients | **Supported by design** | `skills-ref validate` passes in CI; Premiere work needs MCP support and a way to deny tools |

## Operating systems

| OS | Skill and Python scripts | Swift scripts | Premiere editing |
|---|---|---|---|
| macOS 26 (Apple silicon) | **Tested** | **Tested** | **Tested** |
| Linux | **Tested** in CI (Ubuntu) | **Unsupported** | **Unsupported** (no Premiere) |
| Windows | **Untested** (`install.sh` needs a POSIX shell) | **Unsupported** | **Untested** (prmcp ships a Windows installer) |

## Applications and tools

| Component | Version tested | Status |
|---|---|---|
| Adobe Premiere Pro | 26.3.0 | **Tested** in a sandbox project and in production |
| FableCut | 1.23.1 | **Tested** for staged editing, reopening, proxies and supported one-way saved revision import |
| Kdenlive/MLT | MLT 7.43 | **Render-validated** through `melt`; Kdenlive GUI reopening remains unverified |
| prmcp (`premiere-connector`) | upstream commit `a20851b` | **Tested** |
| Python | 3.12 (CI), 3.14 (macOS) | **Tested**; 3.11+ required for `tomllib` |
| ffmpeg / ffprobe | 8.1 (macOS), 8.0 (Ubuntu CI) | **Tested** |
| Skills CLI (`npx skills`) | 1.9.1 | **Tested**: global install for Claude Code |
| llama.cpp `llama-server` + Qwen2.5-VL-7B GGUF | | **Tested** in production (optional); tests use a mock server |
| Apple Vision / SoundAnalysis detectors | macOS 26 | **Tested** in production (optional); type-checked in local tests, skipped on Linux CI |
| yt-dlp (optional) | 2026.08.19 | **Tested** on macOS: discovery and acquisition; CI uses a fake executable |
| YouTube Data API v3 (optional) | v3 | **Tested against a mock server** only |
| Premiere remaster apply lists | | **Supported by design**: generated and checked offline; not yet applied live |
| osxphotos (optional, Apple Photos import) | 0.78.1 | **Tested with a mocked osxphotos**; the command sequence was used by hand in production |
| PhotoKit helper (`photos_kit.swift`: verify, catalogue discovery, fetch) | macOS 26, Swift 6 toolchain | **Tested with a fake helper**; compiled in tests and asked only for refusals, never run against a library in CI |
| whisper.cpp (`transcribe.py`, `song_manifest.py`) | | **Tested with a fake whisper-cli**; validated on real speech in one production |
| Apple Photos discovery by place/person beyond osxphotos metadata, per-cut retrieval | | **Planned**: in development |

## Connector techniques

Premiere techniques have their own status (demonstrated, verified, available but unverified) in [`references/capability-matrix.md`](../references/capability-matrix.md). The agent dry-runs or sandbox-tests anything unverified before relying on it.
