#!/bin/zsh
# Granola -> Notations sync wrapper (run hourly by launchd).
#   1. Pull ONLY new Granola notes (granola_pull.py skips anything already in the
#      manifest) via the REST API + keychain key. Fast; no LLM.
#   2. If nothing new, exit in seconds without invoking claude.
#   3. If there are new notes, run a headless claude agent to upload them to
#      Notations (dedup + create_post/add_iteration).
#
# Manual run:   ./run-sync.sh
# Backfill:     GRANOLA_WINDOW_DAYS=30 ./run-sync.sh
# Logs:         logs/

set -euo pipefail
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:$HOME/.local/bin:$PATH"

REPO="${0:A:h}"
LOG_DIR="$REPO/logs"; mkdir -p "$LOG_DIR"
TS="$(date +%Y-%m-%dT%H-%M-%S)"
LOG="$LOG_DIR/$TS.log"
cd "$REPO"

fail() { /usr/bin/osascript -e "display notification \"$1\" with title \"Granola→Notations sync FAILED\"" 2>/dev/null || true; date > "$REPO/SYNC_FAILED"; }

{
  echo "=== Granola->Notations sync $TS ==="

  # --- Phase 1: pull only new notes (deterministic, no LLM) ---
  if ! python3 "$REPO/granola_pull.py"; then
    echo "sync aborted — granola_pull failed"; fail "granola_pull failed — check logs"; exit 0
  fi

  READY_COUNT=$(find /tmp/granola-sync/ready -maxdepth 1 -name '*.json' 2>/dev/null | wc -l | tr -d ' ')
  if [ "$READY_COUNT" -eq 0 ]; then
    echo "synced 0 new — nothing to upload (skipped LLM)"; rm -f "$REPO/SYNC_FAILED"; exit 0
  fi

  # --- Phase 2: upload the new notes via the notations MCP (LLM agent) ---
  echo "uploading $READY_COUNT new note(s) via claude…"
  if claude -p "$(cat "$REPO/sync-prompt.md")" \
       --allowedTools "mcp__notations,Read,Write,Bash" --permission-mode acceptEdits; then
    if grep -qiE 'aborted|not authorized|not authenticated|not connected|blocked' "$LOG"; then fail "upload aborted — check logs"; else rm -f "$REPO/SYNC_FAILED"; fi
  else
    echo "claude upload errored"; fail "upload agent errored — will retry next run"
  fi
  echo "=== done $(date +%Y-%m-%dT%H-%M-%S) ==="
} >> "$LOG" 2>&1

ls -1t "$LOG_DIR"/*.log 2>/dev/null | tail -n +31 | xargs -I{} rm -f {} 2>/dev/null || true
