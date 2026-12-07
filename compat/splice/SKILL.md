---
name: splice
description: "SPLICE 87 commands: /splice start|resume|status|doctor|help|... — hands over to the splice87 skill. Use when the user types /splice or $splice with a verb, or asks to start a new film or where a production stands."
license: MIT
compatibility: Command alias. Needs the SPLICE 87 repository root (two folders up from this file) and the same environment as SPLICE 87.
metadata:
  version: "1.17.0"
  author: "Lamadrid Labs"
  repository: "https://github.com/rikilamadrid/splice87"
---

# splice (SPLICE 87 commands)

This file is only a pointer; the instructions live once, in the repository root.

1. Resolve this folder's link first, then take its grandparent: that is the SPLICE 87 repository root (the folder holding the root `SKILL.md`). Never resolve paths against this `compat/splice/` folder.
2. Run `python3 <repository root>/scripts/splice.py <verb> [arguments] --project <production folder>` with the verb and words the user gave after `/splice` or `$splice` (no verb: `help`). The production folder is the director's working folder (the project root of SKILL.md's session start), never the repository: splice.py refuses the skill checkout. Verbs: start, resume, recover, status, import, inspire, edit, review, export, archive, doctor, update, help.
3. Read `../../SKILL.md` and follow it completely, as if invoked as `/splice87`: its session start, safety rules and gates apply to every verb. Interview the director in plain language, one question at a time, and record answers with `splice.py answer KEY VALUE` (or `skip KEY`).
4. A verb that `splice.py` does not automate prints the plain-language request and the existing scripts to use; do it through SKILL.md, never pretend it ran.
