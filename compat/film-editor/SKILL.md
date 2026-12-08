---
name: film-editor
description: Former name of SPLICE87 (splice87). Kept so the /film-editor command and older prompts, projects and notes that say film-editor or Film Editor keep working; it hands over to SPLICE87. Use only when the user names film-editor or Film Editor.
license: MIT
compatibility: Compatibility alias. Needs the SPLICE87 repository root (two folders up from this file) and the same environment as SPLICE87.
metadata:
  version: "1.14.0"
  author: "Lamadrid Labs"
  repository: "https://github.com/rikilamadrid/splice87"
---

# film-editor (now SPLICE87)

`film-editor` is the former name of SPLICE87. This file is only a pointer; the instructions are maintained once, in the repository root.

1. Read `../../SKILL.md` (this folder's grandparent, the repository root's `SKILL.md`; resolve the link first, so the path is the real repository root) and follow it completely, as if it had been invoked as `/splice87`.
2. Resolve every relative path from that file (`references/`, `scripts/`, `assets/`) against the repository root, not against this `compat/film-editor/` folder.
3. Personal data lives in `~/.splice87/` (after `install.sh migrate-home`, the old `~/.film-editor/` is a link to it; before that the old folder is used as is). `$FILM_EDITOR_HOME` and each project's `.film-editor/` folder are unchanged.
