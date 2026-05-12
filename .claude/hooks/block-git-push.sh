#!/usr/bin/env bash
# PreToolUse hook for Bash. Block `git push` in dev to prevent accidental pushes
# to eval test-repos or unrelated remotes during agent runs.
#
# Wired via .claude/settings.json under hooks.PreToolUse.
# Override with: CODE_REVIEWER_ALLOW_PUSH=1
set -euo pipefail

if [[ "${CODE_REVIEWER_ALLOW_PUSH:-0}" == "1" ]]; then
  exit 0
fi

# Claude Code passes the tool input on stdin as JSON. Pull out the command.
INPUT="$(cat || true)"

# Extract the `command` field. `jq` is the clean path; fall back to grep
# so the hook still works on machines without jq installed.
if command -v jq >/dev/null 2>&1; then
  CMD="$(printf '%s' "$INPUT" | jq -r '.tool_input.command // .command // empty' 2>/dev/null || true)"
else
  CMD="$(printf '%s' "$INPUT" | grep -oE '"command"[[:space:]]*:[[:space:]]*"[^"]*"' | head -1 | sed -E 's/.*"command"[[:space:]]*:[[:space:]]*"([^"]*)"/\1/' || true)"
fi

if [[ -z "$CMD" ]]; then
  exit 0
fi

# Match `git push`, `git  push`, ` && git push`, etc. Block all of them.
if printf '%s' "$CMD" | grep -qE '(^|[[:space:];|&])git[[:space:]]+push([[:space:]]|$)'; then
  cat >&2 <<'EOF'
BLOCKED: `git push` is disabled in this repo by the code-reviewer dev hook.
To override for one command, run with `CODE_REVIEWER_ALLOW_PUSH=1`.
EOF
  exit 2
fi

exit 0
