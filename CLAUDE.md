# Project: Code Reviewer — Autonomous PR Review Agent

## Overview
GitHub App that reviews PRs using Claude Sonnet 4.6 with tool use. Posts
inline comments on bugs, security, style, and test gaps. Differentiator:
agent fetches related files for context via tool use, not just diff-in-isolation.

## Layout
- /app    — FastAPI webhook server, GitHub API client, agent loop
- /tools  — Tool definitions exposed to the agent (read_file, search_repo, list_directory, run_tests)
- /evals  — Test repos with planted bugs, eval runner, RESULTS.md

## Stack
- Language: Python 3.11+ (FastAPI)
- GitHub: Probot-style webhook or PyGithub + webhook handler
- LLM: Claude Sonnet 4.6 (`claude-sonnet-4-6`) via Anthropic API with tool use
- Diff parser: `unidiff`
- Hosting: Fly.io (stays warm) or Railway
- Optional: Redis queue if reviews > 30s

## Commands
- Run dev:    `uvicorn app.main:app --reload --port 3000`
- Tunnel:     `ngrok http 3000`
- Test agent: `python -m app.cli --pr <github-pr-url>`
- Evals:      `pytest evals/ -v`
- Lint:       `ruff check .`

## Conventions
- All GitHub API calls go through `app/github.py`. No direct calls elsewhere.
- All Claude calls go through `app/agent.py`.
- Log every tool call with input/output. Required for debugging.
- No secrets in code. Use environment variables.
- Inline review comments only (GitHub review comments API). No general PR comments.

## GitHub App permissions
- PR: read + write
- Contents: read
- Checks: write
- Webhook events: `pull_request`

## Agent loop
- Model: claude-sonnet-4-6
- max_tokens: 4096
- Tools: read_file, search_repo, list_directory
- Stop on `end_turn`, otherwise execute tool calls and continue loop

## System prompt rules
Output: list of comments — file, line (new file), severity (blocker/major/minor/nit),
category (bug/security/performance/style/test/docs), 1–3 sentence comment.
- Quote exact code commented on
- Suggest concrete fix when possible
- Use `read_file` FIRST for non-trivial context
- Skip what linters already catch — focus on logic bugs, race conditions, edge cases, security
- Clean diff → return empty list. Never invent issues.

## Diff filtering
Skip lockfiles, generated code, vendored dirs before sending to agent.

## Eval set
- `/evals/test-repos/` — 3–5 small repos with 10–20 planted bugs each
- Each repo has `bugs.yaml`: file, line, category, description
- Categories: off-by-one, null deref, SQL injection, missing input validation,
  race condition, leaked secret, auth bypass
- Runner matches agent comments to known bugs (file + line ±2), reports
  precision/recall/F1 per category in evals/RESULTS.md

## Subagents
- `.claude/agents/security-reviewer.md` — OWASP-focused, model: opus, permissionMode: plan.
  Spawned by main agent when diff touches auth, payments, or user input.

## Hooks
- PreToolUse on Bash → block `git push` in dev to prevent accidental pushes to test repos

## Deployment
- Fly.io with secrets: GITHUB_WEBHOOK_SECRET, GITHUB_APP_PRIVATE_KEY, ANTHROPIC_API_KEY
- Install on ≥3 own public repos so live PRs accumulate as portfolio evidence

## Ship checklist
- [ ] GIF/screenshot of agent commenting on real PR in README
- [ ] Eval results table — precision/recall by bug category
- [ ] Architecture diagram (webhook → agent loop → tools → GitHub API)
- [ ] Link to real public PR agent reviewed
- [ ] DECISIONS.md: why Sonnet over Opus, why tool use over RAG, why inline vs general comments, why no fine-tuning
- [ ] `.claude/` committed
- [ ] No secrets in repo
