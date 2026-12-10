# Performance quality gate

- Gate: casting / chemistry / acting / lip-sync / director
- Production, scene and revision
- Candidate(s) under review, with exact file or reference SHA-256
- Reviewer, date, playback device and size
- Evidence seen and heard (listening, picture, frames, cues, proxy table)
- Review board players verified (HTTP 206 range response and full decode): yes / no / not applicable

| Question | Observation | Evidence (time, file, measurement) | Decision |
| --- | --- | --- | --- |
| Gate question (see `references/creative-quality-gates.md`) | | | pass / revise / not assessed |
| What works and must be kept | | | |
| What fails, in one sentence | | | |
| Proxy flags considered (never a pass by themselves) | | | |

- Decision: pass / revise / defer, by whom
- Single next change and who reviews it
- Approval recorded where it applies (`scripts/voice_identity.py approve` for casting)

Metrics can block a candidate; only a human decision after seeing and hearing the exact candidate passes it.
