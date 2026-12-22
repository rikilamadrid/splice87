#!/bin/sh
# SPLICE87 installer (formerly film-editor): links this repository into agent skill folders. One copy, many agents.
#
#   ./install.sh [install|update|uninstall|status|migrate-home] [options]
#
#   install    link ~/.agents/skills/splice87 -> this repository (Codex and other Agent Skills clients)
#              and ~/.claude/skills/splice87 -> ~/.agents/skills/splice87 (Claude Code).
#              Existing legacy film-editor links owned by this checkout are kept and migrated to the stub.
#              New film-editor links are installed only with --legacy.
#              Commands: ~/.agents/skills/splice and ~/.claude/skills/splice -> compat/splice, a stub that runs
#              scripts/splice.py, so /splice <verb> (Claude Code) and $splice <verb> (Codex) work.
#              Voice Lab: ~/.agents/skills/voice-lab and ~/.claude/skills/voice-lab -> compat/voice-lab, a stub that
#              routes to references/voice-lab.md and scripts/voice_lab.py, so agents find narration voices by name.
#              Distribution Studio: ~/.agents/skills/distribution-studio and ~/.claude/skills/distribution-studio ->
#              compat/distribution-studio, a stub that routes to references/distribution-studio.md.
#   update     git pull --ff-only in this repository, then re-check the links
#   uninstall  remove only links that resolve to this repository or to its compat stub; nothing else is touched
#   status     show each target and what it points to
#   migrate-home  move the personal data folder ~/.film-editor to ~/.splice87 and leave ~/.film-editor as a link to
#              it, so every path recorded before stays valid. Refused while any process has a file open in it, while
#              a Premiere lease is held, or when both folders exist. FILM_EDITOR_HOME / SPLICE87_HOME still override.
#
# Links already pointing at this repository through another path (for example the old checkout location, now a
# link) are repaired to point at the canonical path.
#
# Options:
#   --claude-dir DIR     a Claude Code config folder to link into (repeatable; default ~/.claude).
#                        Use it for extra profiles, e.g. --claude-dir ~/.claude --claude-dir ~/.claude-personal
#   --no-claude          do not link into any Claude Code folder
#   --legacy             install the optional film-editor compatibility links
#   --no-legacy          skip film-editor links on install/update (uninstall still removes owned links)
#   --no-alias           do not create the splice, voice-lab and distribution-studio alias links
#   --agents-dir DIR     the shared Agent Skills folder (default ~/.agents/skills)
#   --replace-existing   if a target is a real folder or a link to somewhere else, move it aside to
#                        <data home>/backups/ (FILM_EDITOR_HOME, SPLICE87_HOME, ~/.splice87 or ~/.film-editor)
#   --dry-run            print what would happen
#
# Idempotent: running install twice changes nothing. It never deletes a real folder or file.
# Exit codes: 0 ok, 1 usage, 2 a target is in the way (nothing changed for that target).
set -eu

REPO=$(cd "$(dirname "$0")" && pwd -P)
NAME=splice87
LEGACY=film-editor
COMPAT="$REPO/compat/$LEGACY"
LEGACY_MODE=keep
ALIAS=splice
ALIAS_DIR="$REPO/compat/$ALIAS"
VOICE=voice-lab
VOICE_DIR="$REPO/compat/$VOICE"
DIST=distribution-studio
DIST_DIR="$REPO/compat/$DIST"
NO_ALIAS=0
ACTION=install
AGENTS_DIR="$HOME/.agents/skills"
CLAUDE_DIRS=""
NO_CLAUDE=0
REPLACE=0
DRY=0
NEW_HOME="$HOME/.splice87"
OLD_HOME="$HOME/.film-editor"
if [ -n "${FILM_EDITOR_HOME:-}" ]; then DATA_HOME=$FILM_EDITOR_HOME
elif [ -n "${SPLICE87_HOME:-}" ]; then DATA_HOME=$SPLICE87_HOME
elif [ -e "$NEW_HOME" ] || [ ! -e "$OLD_HOME" ]; then DATA_HOME=$NEW_HOME
else DATA_HOME=$OLD_HOME; fi
BACKUPS="$DATA_HOME/backups"

case "${1:-}" in install|update|uninstall|status|migrate-home) ACTION=$1; shift ;; esac
while [ $# -gt 0 ]; do
  case "$1" in
    --claude-dir) CLAUDE_DIRS="$CLAUDE_DIRS
$2"; shift 2 ;;
    --no-claude) NO_CLAUDE=1; shift ;;
    --legacy) LEGACY_MODE=create; shift ;;
    --no-legacy) LEGACY_MODE=skip; shift ;;
    --no-alias) NO_ALIAS=1; shift ;;
    --agents-dir) AGENTS_DIR=$2; shift 2 ;;
    --replace-existing) REPLACE=1; shift ;;
    --dry-run) DRY=1; shift ;;
    -h|--help) sed -n '2,37p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 1 ;;
  esac
done
[ -n "$CLAUDE_DIRS" ] || CLAUDE_DIRS="$HOME/.claude"
[ "$NO_CLAUDE" = 1 ] && CLAUDE_DIRS=""

[ -f "$REPO/SKILL.md" ] || { echo "no SKILL.md next to install.sh" >&2; exit 1; }
[ "$LEGACY_MODE" = skip ] || [ -f "$COMPAT/SKILL.md" ] || { echo "no compat/$LEGACY/SKILL.md (use --no-legacy)" >&2; exit 1; }
[ "$NO_ALIAS" = 1 ] || [ -f "$ALIAS_DIR/SKILL.md" ] || { echo "no compat/$ALIAS/SKILL.md (use --no-alias)" >&2; exit 1; }
[ "$NO_ALIAS" = 1 ] || [ -f "$VOICE_DIR/SKILL.md" ] || { echo "no compat/$VOICE/SKILL.md (use --no-alias)" >&2; exit 1; }
[ "$NO_ALIAS" = 1 ] || [ -f "$DIST_DIR/SKILL.md" ] || { echo "no compat/$DIST/SKILL.md (use --no-alias)" >&2; exit 1; }

run() { if [ "$DRY" = 1 ]; then echo "would: $*"; else "$@"; fi; }
real() { (cd "$1" 2>/dev/null && pwd -P) || echo ""; }    # resolved folder, or empty

PRIMARY="$AGENTS_DIR/$NAME"
LEGACY_PRIMARY="$AGENTS_DIR/$LEGACY"
ALIAS_PRIMARY="$AGENTS_DIR/$ALIAS"
VOICE_PRIMARY="$AGENTS_DIR/$VOICE"
DIST_PRIMARY="$AGENTS_DIR/$DIST"
RC=0

# link TARGET SOURCE EXPECT [migrate]: make TARGET a symlink to SOURCE, unless it already resolves to EXPECT.
# With "migrate", a link that resolves to the repository root (an install from before the rename) is retargeted.
link() {
  target=$1; source=$2; expect=$3; migrate=${4:-}
  if [ -L "$target" ] || [ -e "$target" ]; then
    if [ "$(real "$target")" = "$expect" ]; then
      if [ -L "$target" ] && [ "$(readlink "$target")" != "$source" ]; then     # right place, old path: repair
        was=$(readlink "$target"); run rm "$target"; run ln -s "$source" "$target"
        echo "repaired  $target -> $source (was $was)"; return 0
      fi
      echo "ok        $target"; return 0
    fi
    if [ "$migrate" = migrate ] && [ -L "$target" ] && [ "$(real "$target")" = "$REPO" ]; then
      run rm "$target"; run ln -s "$source" "$target"
      echo "migrated  $target -> $source (was a link to this repository)"; return 0
    fi
    if [ "$REPLACE" != 1 ]; then
      what="a real folder"; [ -L "$target" ] && what="a link to $(readlink "$target")"
      echo "IN THE WAY $target is $what. Compare it with $expect, then rerun with --replace-existing to move it to $BACKUPS/" >&2
      RC=2; return 0
    fi
    stamp=$(date +%Y%m%d-%H%M%S)
    run mkdir -p "$BACKUPS"
    run mv "$target" "$BACKUPS/$(basename "$target")-skill-$stamp"
    echo "moved     $target -> $BACKUPS/$(basename "$target")-skill-$stamp"
  fi
  run mkdir -p "$(dirname "$target")"
  run ln -s "$source" "$target"
  echo "linked    $target -> $source"
}

# unlink TARGET: remove TARGET only if it is a symlink that resolves to this repository or one of its compat stubs
unlink_ours() {
  target=$1; r=$(real "$target")
  if [ -L "$target" ] && { [ "$r" = "$REPO" ] || [ "$r" = "$COMPAT" ] || [ "$r" = "$ALIAS_DIR" ] || [ "$r" = "$VOICE_DIR" ] || [ "$r" = "$DIST_DIR" ]; }; then
    run rm "$target"; echo "removed   $target"
  elif [ -L "$target" ] || [ -e "$target" ]; then echo "left      $target (not a link to this repository)"
  else echo "absent    $target"; fi
}

status_of() {
  target=$1
  if [ -L "$target" ]; then
    r=$(real "$target"); mark="other"
    [ "$r" = "$REPO" ] && mark="ours"; [ "$r" = "$COMPAT" ] && mark="ours (legacy stub)"
    [ "$r" = "$ALIAS_DIR" ] && mark="ours (command alias)"
    [ "$r" = "$VOICE_DIR" ] && mark="ours (voice-lab skill)"
    [ "$r" = "$DIST_DIR" ] && mark="ours (distribution-studio skill)"
    echo "$mark      $target -> $(readlink "$target")${r:+ (resolves to $r)}"
  elif [ -e "$target" ]; then echo "real dir  $target (not managed by this installer)"
  else echo "absent    $target"; fi
}

for_claude() {    # for_claude FUNCTION SKILL-NAME: no pipe, link() must set RC in this shell
  fn=$1; skill=$2
  old_ifs=$IFS; IFS='
'
  for d in $CLAUDE_DIRS; do
    IFS=$old_ifs
    if [ -n "$d" ]; then "$fn" "$d/skills/$skill"; fi
  done
  IFS=$old_ifs
}

link_claude() { link "$1" "$PRIMARY" "$REPO"; }                           # Claude Code goes through the shared folder
owns_legacy() {
  [ -L "$1" ] || return 1
  case "$(real "$1")" in "$REPO"|"$COMPAT") return 0 ;; *) return 1 ;; esac
}
link_claude_legacy() {
  if [ "$LEGACY_MODE" = create ] || owns_legacy "$1"; then
    link "$1" "$LEGACY_SOURCE" "$COMPAT" migrate
  fi
}
link_claude_alias() { link "$1" "$ALIAS_PRIMARY" "$ALIAS_DIR"; }
link_claude_voice() { link "$1" "$VOICE_PRIMARY" "$VOICE_DIR"; }
link_claude_dist() { link "$1" "$DIST_PRIMARY" "$DIST_DIR"; }

case "$ACTION" in
  install|update)
    [ "$ACTION" = update ] && run git -C "$REPO" pull --ff-only
    link "$PRIMARY" "$REPO" "$REPO"
    for_claude link_claude "$NAME"
    if [ "$LEGACY_MODE" != skip ]; then
      LEGACY_SOURCE="$COMPAT"
      if [ "$LEGACY_MODE" = create ] || owns_legacy "$LEGACY_PRIMARY"; then
        link "$LEGACY_PRIMARY" "$COMPAT" "$COMPAT" migrate
        if [ "$(real "$LEGACY_PRIMARY")" = "$COMPAT" ] || {
          [ "$DRY" = 1 ] && { owns_legacy "$LEGACY_PRIMARY" || [ "$REPLACE" = 1 ] ||
            { [ ! -e "$LEGACY_PRIMARY" ] && [ ! -L "$LEGACY_PRIMARY" ]; }; }
        }; then LEGACY_SOURCE="$LEGACY_PRIMARY"; fi
      fi
      for_claude link_claude_legacy "$LEGACY"
    fi
    if [ "$NO_ALIAS" != 1 ]; then
      link "$ALIAS_PRIMARY" "$ALIAS_DIR" "$ALIAS_DIR"
      # Claude Code links go through the shared folder: only when it really holds our alias (never a foreign splice)
      if [ "$(real "$ALIAS_PRIMARY")" = "$ALIAS_DIR" ] || { [ "$DRY" = 1 ] && [ ! -e "$ALIAS_PRIMARY" ] && [ ! -L "$ALIAS_PRIMARY" ]; }; then
        for_claude link_claude_alias "$ALIAS"
      else
        echo "skipped   Claude Code splice links: $ALIAS_PRIMARY is not this repository's alias" >&2
      fi
      link "$VOICE_PRIMARY" "$VOICE_DIR" "$VOICE_DIR"
      if [ "$(real "$VOICE_PRIMARY")" = "$VOICE_DIR" ] || { [ "$DRY" = 1 ] && [ ! -e "$VOICE_PRIMARY" ] && [ ! -L "$VOICE_PRIMARY" ]; }; then
        for_claude link_claude_voice "$VOICE"
      else
        echo "skipped   Claude Code voice-lab links: $VOICE_PRIMARY is not this repository's voice-lab" >&2
      fi
      link "$DIST_PRIMARY" "$DIST_DIR" "$DIST_DIR"
      if [ "$(real "$DIST_PRIMARY")" = "$DIST_DIR" ] || { [ "$DRY" = 1 ] && [ ! -e "$DIST_PRIMARY" ] && [ ! -L "$DIST_PRIMARY" ]; }; then
        for_claude link_claude_dist "$DIST"
      else
        echo "skipped   Claude Code distribution-studio links: $DIST_PRIMARY is not this repository's distribution-studio" >&2
      fi
    fi
    ;;
  uninstall)
    for_claude unlink_ours "$DIST"
    unlink_ours "$DIST_PRIMARY"
    for_claude unlink_ours "$VOICE"
    unlink_ours "$VOICE_PRIMARY"
    for_claude unlink_ours "$ALIAS"
    unlink_ours "$ALIAS_PRIMARY"
    for_claude unlink_ours "$LEGACY"
    for_claude unlink_ours "$NAME"
    unlink_ours "$LEGACY_PRIMARY"
    unlink_ours "$PRIMARY"
    ;;
  migrate-home)
    if [ -L "$OLD_HOME" ] && [ "$(real "$OLD_HOME")" = "$(real "$NEW_HOME")" ] && [ -n "$(real "$NEW_HOME")" ]; then
      echo "ok        $OLD_HOME -> $(readlink "$OLD_HOME") (already migrated)"
    elif [ ! -e "$OLD_HOME" ] && [ ! -L "$OLD_HOME" ]; then
      echo "nothing to migrate: no $OLD_HOME (new data goes to $NEW_HOME)"
    elif [ -L "$OLD_HOME" ] || [ ! -d "$OLD_HOME" ]; then
      echo "REFUSED   $OLD_HOME is not a real folder; nothing changed" >&2; RC=2
    elif [ -e "$NEW_HOME" ] || [ -L "$NEW_HOME" ]; then
      echo "REFUSED   both $OLD_HOME and $NEW_HOME exist; compare and merge them by hand; nothing changed" >&2; RC=2
    else
      busy=""
      if ! command -v lsof >/dev/null 2>&1; then
        echo "REFUSED   lsof is not available, so open files cannot be checked; nothing changed" >&2; RC=2; exit $RC
      fi
      if true; then busy=$(lsof +D "$OLD_HOME" 2>/dev/null | awk 'NR>1{print $1" (pid "$2")"}' | sort -u | tr '\n' ' '); fi
      if [ -n "$busy" ]; then
        echo "REFUSED   files in $OLD_HOME are open by: $busy- run again when they finish; nothing changed" >&2; RC=2
      elif [ -f "$OLD_HOME/premiere-lease.json" ]; then
        echo "REFUSED   a Premiere lease is recorded in $OLD_HOME; release it first; nothing changed" >&2; RC=2
      else
        run mv "$OLD_HOME" "$NEW_HOME"
        run ln -s .splice87 "$OLD_HOME"
        [ "$DRY" = 1 ] && { echo "dry run: nothing changed"; exit $RC; }
        echo "migrated  $OLD_HOME -> $NEW_HOME ($OLD_HOME is now a link to it; recorded paths stay valid)"
      fi
    fi
    ;;
  status)
    echo "repository $REPO"
    status_of "$PRIMARY"
    for_claude status_of "$NAME"
    status_of "$LEGACY_PRIMARY"
    for_claude status_of "$LEGACY"
    status_of "$ALIAS_PRIMARY"
    for_claude status_of "$ALIAS"
    status_of "$VOICE_PRIMARY"
    for_claude status_of "$VOICE"
    status_of "$DIST_PRIMARY"
    for_claude status_of "$DIST"
    if [ "$DATA_HOME" = "$NEW_HOME" ] && [ -L "$OLD_HOME" ] && [ "$(real "$OLD_HOME")" = "$(real "$NEW_HOME")" ]; then
      echo "data home $NEW_HOME ($OLD_HOME links to it)"
    else echo "data home $DATA_HOME"; fi
    ;;
esac
exit $RC
