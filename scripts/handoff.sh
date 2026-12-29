#!/usr/bin/env bash
# handoff.sh — safely hand an XQC2Senior brief to a NEW session via the host's official CLI.
#
# Why a script instead of `claude --bg "<brief>"` directly in a prompt:
#   - inline "<brief>" inside double quotes lets bash expand `...` and $VAR from the brief;
#   - this script reads the brief from a FILE (or stdin), never expands it as shell code,
#     checks for secrets, runs lint_brief.py, prepends the standard executor header,
#     and passes the file contents as a single properly quoted argument to the CLI.
#
# Usage:
#   ./handoff.sh --harness claude [--name "Title"] [--cloud] [--dir /path] (--file brief.md | < brief.md)
#   ./handoff.sh --harness codex  [--name "Title"] [--cloud] [--detach] [--dir /path] (--file brief.md | < brief.md)
#   ./handoff.sh --harness none   [--file brief.md]        # only validate & save, do not spawn
#   ./handoff.sh ... --dry-run                            # show what would run, spawn nothing
#   ./handoff.sh ... --no-lint                            # skip brief linter
#
# Exit codes:
#   0 — session accepted / brief saved / dry-run completed; JSON status printed to stdout
#   1 — brief lint failed, bad arguments or CLI error
#   2 — secret detected in brief (nothing launched, temporary file removed)

set -euo pipefail

SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"
LINT_PY="$SCRIPT_DIR/lint_brief.py"

HARNESS="none"
NAME="xqc2senior-handoff"
FILE=""
WORKDIR=""
CLOUD=0
DETACH=0
DRY_RUN=0
DO_LINT=1

die() { echo "handoff.sh: $*" >&2; exit 1; }

usage() { sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
  case "$1" in
    --harness) [ $# -ge 2 ] || die "--harness requires a value"; HARNESS="$2"; shift 2 ;;
    --name|-n) [ $# -ge 2 ] || die "--name requires a value"; NAME="$2"; shift 2 ;;
    --file|-f) [ $# -ge 2 ] || die "--file requires a path"; FILE="$2"; shift 2 ;;
    --dir|-C) [ $# -ge 2 ] || die "--dir requires a path"; WORKDIR="$2"; shift 2 ;;
    --cloud) CLOUD=1; shift ;;
    --detach) DETACH=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --no-lint) DO_LINT=0; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown option: $1 (try --help)" ;;
  esac
done

case "$HARNESS" in
  claude|codex|none) ;;
  *) die "unknown --harness '$HARNESS' (allowed: claude, codex, none)" ;;
esac

# 1. Read raw input into a private temp file exactly once (no shell evaluation of its contents).
RAW_IN="$(mktemp "${TMPDIR:-/tmp}/xqc2senior-raw.XXXXXX")"
trap 'rm -f "$RAW_IN"' EXIT
if [ -n "$FILE" ]; then
  [ -r "$FILE" ] || die "cannot read --file $FILE"
  cat -- "$FILE" > "$RAW_IN"
else
  cat > "$RAW_IN"
fi
[ -s "$RAW_IN" ] || die "empty brief input"

# 2. Secret scan on raw input.
SECRET_RE='(gh[pousr]_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9_-]{20,}|sk-ant-[A-Za-z0-9_-]{15,}|AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)'
if grep -qE "$SECRET_RE" "$RAW_IN" 2>/dev/null; then
  echo '{"status":"error","code":"secret_detected","message":"Brief contains what looks like a secret; nothing launched."}' >&2
  exit 2
fi

# 3. Lint check.
if [ "$DO_LINT" = 1 ]; then
  if command -v python3 >/dev/null 2>&1 && [ -f "$LINT_PY" ]; then
    if ! python3 "$LINT_PY" "$RAW_IN" >&2; then
      exit 1
    fi
  else
    echo "handoff.sh: warning: python3 or lint_brief.py missing, skipping lint" >&2
  fi
fi

json_escape() {
  # Escape backslashes, double quotes and control chars into a one-line JSON string body.
  if command -v python3 >/dev/null 2>&1; then
    python3 -c 'import json,sys; print(json.dumps(sys.argv[1], ensure_ascii=False)[1:-1])' "$1"
  else
    printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g' | tr -d '\n\r'
  fi
}

emit_json() {
  # emit_json STATUS SESSION_ID DETAIL
  local st="$1" sid="$2" detail="$3"
  local st_e sid_e det_e bp_e
  st_e="$(json_escape "$st")"
  sid_e="$(json_escape "$sid")"
  det_e="$(json_escape "$detail")"
  bp_e="$(json_escape "$BRIEF_PATH")"
  if [ -n "$sid" ]; then
    printf '{"status":"%s","harness":"%s","session_id":"%s","brief_file":"%s","detail":"%s"}\n' \
      "$st_e" "$HARNESS" "$sid_e" "$bp_e" "$det_e"
  else
    printf '{"status":"%s","harness":"%s","session_id":null,"brief_file":"%s","detail":"%s"}\n' \
      "$st_e" "$HARNESS" "$bp_e" "$det_e"
  fi
}

# 4. Assemble the final brief on disk (unless dry-run).
if [ "$DRY_RUN" = 1 ]; then
  OUT_DIR="${TMPDIR:-/tmp}/xqc2senior-dry-run"
else
  BASE_TMP="${XQC2SENIOR_TMPDIR:-${TMPDIR:-/tmp}/xqc2senior}"
  OUT_DIR="$BASE_TMP"
  mkdir -p "$OUT_DIR" 2>/dev/null || OUT_DIR="$HOME/.cache/xqc2senior"
  mkdir -p "$OUT_DIR"
fi

SLUG="$(printf '%s' "$NAME" | tr '[:upper:]' '[:lower:]' | tr -cs 'a-z0-9' '-' | sed 's/^-*//; s/-*$//' | cut -c1-40)"
[ -n "$SLUG" ] || SLUG="handoff"
STAMP="$(date +%Y%m%d-%H%M%S)"
BRIEF_PATH="$OUT_DIR/$STAMP-$$-$SLUG.md"
[ "$DRY_RUN" = 1 ] && BRIEF_PATH="$OUT_DIR/brief.md"

HEADER="Это готовое ТЗ от XQC2Senior. Выполни его в заданных границах напрямую, не перезапуская XQC2Senior и не перенаправляя это задание. Соблюдай инструкции проекта и разрешения клиента. Верни результат и сведения о проверках; если упёрся в ограничение, назови его."
NOTE="$(date '+%Y-%m-%d %H:%M %Z')"

if [ "$DRY_RUN" = 0 ]; then
  {
    printf '%s\n\n' "$HEADER"
    cat "$RAW_IN"
    printf '\n\n---\n_Записано: %s. Утверждения в брифе были верны на момент записи: перед правками проверь текущий git status / ветку / файлы._\n' "$NOTE"
  } > "$BRIEF_PATH"
fi

if [ "$HARNESS" = "none" ]; then
  emit_json "saved" "" "Session not started (--harness none). Brief file: $BRIEF_PATH"
  exit 0
fi

if [ "$DRY_RUN" = 1 ]; then
  if [ "$HARNESS" = "claude" ]; then
    if [ "$CLOUD" = 1 ]; then
      echo "DRY-RUN: (cd WORKDIR && claude --cloud --name \"$NAME\" -- \"\$(cat $BRIEF_PATH)\")"
    else
      echo "DRY-RUN: (cd WORKDIR && claude --bg --name \"$NAME\" -- \"\$(cat $BRIEF_PATH)\")"
    fi
  else
    echo "DRY-RUN: codex exec --json $([ "$CLOUD" = 1 ] && printf -- '--cloud ')${WORKDIR:+-C $WORKDIR }-  < \"$BRIEF_PATH\""
  fi
  emit_json "dry_run" "" "Dry run — nothing started."
  exit 0
fi

if [ "$HARNESS" = "claude" ]; then
  CLAUDE_BIN="${XQC2SENIOR_CLAUDE_BIN:-claude}"
  command -v "$CLAUDE_BIN" >/dev/null 2>&1 || die "claude CLI not found in PATH"
  RUN_DIR="${WORKDIR:-$PWD}"
  OUT_LOG="$(mktemp "${TMPDIR:-/tmp}/xqc2senior-claude-out.XXXXXX")"
  set +e
  if [ "$CLOUD" = 1 ]; then
    ( cd "$RUN_DIR" && "$CLAUDE_BIN" --cloud --name "$NAME" -- "$(cat "$BRIEF_PATH")" ) >"$OUT_LOG" 2>&1
  else
    ( cd "$RUN_DIR" && "$CLAUDE_BIN" --bg --name "$NAME" -- "$(cat "$BRIEF_PATH")" ) >"$OUT_LOG" 2>&1
  fi
  rc=$?
  set -e
  OUT_TEXT="$(head -c 2000 "$OUT_LOG" 2>/dev/null | tr '\n' ' ' || true)"
  rm -f "$OUT_LOG"
  if [ "$rc" -ne 0 ]; then
    emit_json "error" "" "claude exited with $rc: $OUT_TEXT"
    exit 1
  fi
  SID="$(printf '%s' "$OUT_TEXT" | grep -oE '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}' | head -n1 || true)"
  if [ -z "$SID" ]; then
    SID="$(printf '%s' "$OUT_TEXT" | grep -oiE '(session id|background id|id)[^a-z0-9]+[a-z0-9_-]{4,}' | head -n1 | grep -oE '[a-z0-9_-]{4,}$' || true)"
  fi
  emit_json "accepted" "$SID" "Started. Track with: claude agents / claude logs <id> / claude attach <id>. CLI said: $OUT_TEXT"
  exit 0
fi

if [ "$HARNESS" = "codex" ]; then
  CODEX_BIN="${XQC2SENIOR_CODEX_BIN:-codex}"
  command -v "$CODEX_BIN" >/dev/null 2>&1 || die "codex CLI not found in PATH"
  RUN_DIR="${WORKDIR:-$PWD}"
  CODEX_ARGS=(exec --json)
  [ "$CLOUD" = 1 ] && CODEX_ARGS+=(--cloud)
  [ -n "$WORKDIR" ] && CODEX_ARGS+=(-C "$WORKDIR")

  # Non-git directories make `codex exec` fail its safety check unless explicitly allowed.
  if ! git -C "$RUN_DIR" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    CODEX_ARGS+=(--skip-git-repo-check)
  fi

  if [ "$DETACH" = 1 ]; then
    RUN_LOG="$OUT_DIR/$STAMP-$$-$SLUG.exec.jsonl"
    ( cd "$RUN_DIR" && nohup "$CODEX_BIN" "${CODEX_ARGS[@]}" - <"$BRIEF_PATH" >"$RUN_LOG" 2>&1 & echo $! >"$RUN_LOG.pid" )
    PID="$(cat "$RUN_LOG.pid" 2>/dev/null || true)"
    emit_json "accepted" "" "Detached codex exec started (pid=${PID:-unknown}); follow log: $RUN_LOG. Status is 'accepted', NOT 'completed'."
    exit 0
  fi

  OUT_LOG="$(mktemp "${TMPDIR:-/tmp}/xqc2senior-codex-out.XXXXXX")"
  set +e
  ( cd "$RUN_DIR" && "$CODEX_BIN" "${CODEX_ARGS[@]}" - <"$BRIEF_PATH" ) >"$OUT_LOG" 2>&1
  rc=$?
  set -e
  SID="$(grep -m1 -oE '"thread_id"[[:space:]]*:[[:space:]]*"[0-9a-f-]+"' "$OUT_LOG" 2>/dev/null | grep -oE '[0-9a-f-]{8,}' | head -n1 || true)"
  LOG_COPIED="$OUT_DIR/$STAMP-$$-$SLUG.exec.jsonl"
  cp "$OUT_LOG" "$LOG_COPIED" 2>/dev/null || LOG_COPIED=""
  rm -f "$OUT_LOG"
  if [ "$rc" -ne 0 ]; then
    emit_json "error" "$SID" "codex exec exited with $rc (log: $LOG_COPIED)"
    exit 1
  fi
  emit_json "completed_turn" "$SID" "Non-interactive codex exec finished one turn (exit 0); inspect its work/log: $LOG_COPIED"
  exit 0
fi
