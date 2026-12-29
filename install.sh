#!/usr/bin/env bash
# XQC2Senior installer — installs the skill into ZCode, Claude Code, Codex,
# OpenCode, Gemini CLI and Cursor (user scope or project scope).
#
# Usage:
#   ./install.sh                         # user scope, all harnesses
#   ./install.sh --project [DIR]         # project scope (default: current dir)
#   ./install.sh --harness claude,codex  # only selected harnesses
#   ./install.sh --copy                  # copy files instead of symlinks
#   ./install.sh --with-snippet          # also add the rule to project AGENTS.md
#   ./install.sh --uninstall             # remove installed links/copies
#   ./install.sh --dry-run               # print what would happen
#
# Safe by default: never overwrites an unrelated existing installation
# without --force; never deletes anything that is not a XQC2Senior install.

set -euo pipefail

SKILL_NAME="xqc2senior"
SKILL_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"
MARK_START="<!-- xqc2senior:start -->"

SCOPE="user"
PROJECT_DIR="$PWD"
HARNESSES="all"
COPY=0
FORCE=0
DRY_RUN=0
WITH_SNIPPET=0
UNINSTALL=0

usage() {
  sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'
}

die() { echo "install.sh: $*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --user) SCOPE="user"; shift ;;
    --project)
      SCOPE="project"
      if [ $# -ge 2 ] && [ "${2#--}" = "$2" ]; then PROJECT_DIR="$2"; shift 2; else shift; fi
      ;;
    --project=*) SCOPE="project"; PROJECT_DIR="${1#*=}"; shift ;;
    --harness)
      [ $# -ge 2 ] || die "--harness needs a comma-separated list"
      HARNESSES="$2"; shift 2 ;;
    --harness=*) HARNESSES="${1#*=}"; shift ;;
    --copy) COPY=1; shift ;;
    --force) FORCE=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --with-snippet) WITH_SNIPPET=1; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown option: $1 (try --help)" ;;
  esac
done

[ -f "$SKILL_DIR/SKILL.md" ] || die "SKILL.md not found next to install.sh ($SKILL_DIR)"
PROJECT_DIR="$(CDPATH='' cd -- "$PROJECT_DIR" 2>/dev/null && pwd)" || die "project dir does not exist"

# Resolve the list of harnesses.
ALL_HARNESSES="zcode claude codex opencode gemini cursor"
case "$HARNESSES" in
  all) SELECTED="$ALL_HARNESSES" ;;
  *)
    SELECTED=""
    old_ifs=$IFS; IFS=','
    for h in $HARNESSES; do
      case " $ALL_HARNESSES " in
        *" $h "*) SELECTED="$SELECTED $h" ;;
        *) die "unknown harness: $h (available: $ALL_HARNESSES)" ;;
      esac
    done
    IFS=$old_ifs
    ;;
esac

# Map harness -> install target path.
target_for() {
  h="$1"
  if [ "$SCOPE" = "user" ]; then
    case "$h" in
      zcode)    printf '%s\n' "$HOME/.zcode/skills/$SKILL_NAME" ;;
      claude)   printf '%s\n' "$HOME/.claude/skills/$SKILL_NAME" ;;
      codex)    printf '%s\n' "$HOME/.agents/skills/$SKILL_NAME" ;;
      opencode) printf '%s\n' "$HOME/.config/opencode/skills/$SKILL_NAME" ;;
      gemini)   printf '%s\n' "$HOME/.gemini/skills/$SKILL_NAME" ;;
      cursor)   printf '%s\n' "$HOME/.cursor/skills/$SKILL_NAME" ;;
    esac
  else
    case "$h" in
      zcode)    printf '%s\n' "$PROJECT_DIR/.zcode/skills/$SKILL_NAME" ;;
      claude)   printf '%s\n' "$PROJECT_DIR/.claude/skills/$SKILL_NAME" ;;
      codex)    printf '%s\n' "$PROJECT_DIR/.agents/skills/$SKILL_NAME" ;;
      opencode) printf '%s\n' "$PROJECT_DIR/.opencode/skills/$SKILL_NAME" ;;
      gemini)   printf '%s\n' "$PROJECT_DIR/.gemini/skills/$SKILL_NAME" ;;
      cursor)   printf '%s\n' "$PROJECT_DIR/.cursor/skills/$SKILL_NAME" ;;
    esac
  fi
}

run() {
  if [ "$DRY_RUN" = 1 ]; then
    echo "  [dry-run] $*"
  else
    "$@"
  fi
}

# Is TARGET an installation of THIS skill (symlink to SKILL_DIR or copy with marker)?
is_our_install() {
  t="$1"
  if [ -L "$t" ]; then
    resolved="$(readlink -f "$t" 2>/dev/null || true)"
    [ "$resolved" = "$SKILL_DIR" ] && return 0
  fi
  if [ -f "$t/SKILL.md" ] && [ -f "$t/install.sh" ] && grep -q "name: $SKILL_NAME" "$t/SKILL.md" 2>/dev/null; then
    return 0
  fi
  return 1
}

copy_skill() {
  # Copy runtime files only — never copy .git, tests or caches into a harness's skills dir.
  dest="$1"
  mkdir -p "$dest"
  tar -C "$SKILL_DIR" \
    --exclude='./.git' --exclude='./.github' --exclude='./tests' --exclude='__pycache__' --exclude='*.pyc' \
    -cf - . | tar -C "$dest" -xf -
}

append_snippet() {
  [ -f "$SKILL_DIR/snippets/AGENTS.md" ] || die "snippets/AGENTS.md missing"
  agents_file="$PROJECT_DIR/AGENTS.md"
  if [ -f "$agents_file" ] && grep -qF "$MARK_START" "$agents_file" 2>/dev/null; then
    echo "snippet: already present in $agents_file"
    return 0
  fi
  if [ "$DRY_RUN" = 1 ]; then
    echo "  [dry-run] append XQC2Senior snippet to $agents_file"
    return 0
  fi
  [ -f "$agents_file" ] && printf '\n' >> "$agents_file"
  cat "$SKILL_DIR/snippets/AGENTS.md" >> "$agents_file"
  echo "snippet: added to $agents_file"
}

MODE="symlink"
if [ "$UNINSTALL" = 1 ]; then MODE="uninstall"; elif [ "$COPY" = 1 ]; then MODE="copy"; fi

echo "XQC2Senior source:  $SKILL_DIR"
echo "Scope:             $SCOPE"
[ "$SCOPE" = "project" ] && echo "Project:           $PROJECT_DIR"
echo "Harnesses:         $SELECTED"
echo "Mode:              $MODE"
echo

for h in $SELECTED; do
  target="$(target_for "$h")"

  if [ "$UNINSTALL" = 1 ]; then
    if [ ! -e "$target" ] && [ ! -L "$target" ]; then
      echo "  $h: $target (nothing to remove)"
    elif is_our_install "$target"; then
      run rm -rf "$target"
      echo "  $h: removed $target"
    else
      echo "  $h: skip $target (not a XQC2Senior install — left untouched)"
    fi
    continue
  fi

  # Installing into the source directory itself (project scope, codex path).
  if [ "${target%/}" = "${SKILL_DIR%/}" ]; then
    echo "  $h: $target (source itself, already in place)"
    continue
  fi

  if [ -e "$target" ] || [ -L "$target" ]; then
    if is_our_install "$target"; then
      if [ "$COPY" = 1 ] && [ ! -L "$target" ]; then
        run rm -rf "$target"
        if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] copy $SKILL_DIR -> $target (excluding .git)"; else copy_skill "$target"; fi
        echo "  $h: refreshed copy $target"
      elif [ "$COPY" = 1 ] && [ -L "$target" ]; then
        run rm -f "$target"
        if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] copy $SKILL_DIR -> $target (excluding .git)"; else copy_skill "$target"; fi
        echo "  $h: replaced symlink with copy $target"
      else
        if [ -L "$target" ]; then
          echo "  $h: $target (already linked)"
        else
          echo "  $h: $target (already installed as copy)"
        fi
      fi
      continue
    fi
    if [ "$FORCE" = 1 ]; then
      run rm -rf "$target"
    else
      echo "  $h: SKIP $target (exists and is not a XQC2Senior install; use --force to replace)"
      continue
    fi
  fi

  run mkdir -p "$(dirname -- "$target")"
  if [ "$COPY" = 1 ]; then
    if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] copy $SKILL_DIR -> $target (excluding .git)"; else copy_skill "$target"; fi
    echo "  $h: copied -> $target"
  else
    run ln -s "$SKILL_DIR" "$target"
    echo "  $h: linked -> $target"
  fi
done

if [ "$WITH_SNIPPET" = 1 ] && [ "$UNINSTALL" = 0 ]; then
  echo
  append_snippet
fi

echo
if [ "$UNINSTALL" = 1 ]; then
  echo "Done. Restart the harness or open a new chat if the skill is still listed."
else
  echo "Done. Restart the harness or open a new chat; the skill appears as 'xqc2senior'."
  [ "$WITH_SNIPPET" = 1 ] || echo "Tip: add --with-snippet (project scope) to enable auto-activation in AGENTS.md, or copy snippets/AGENTS.md by hand."
fi
