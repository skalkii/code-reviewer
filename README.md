# code-reviewer

[![test](https://github.com/skalkii/code-reviewer/actions/workflows/test.yml/badge.svg)](https://github.com/skalkii/code-reviewer/actions/workflows/test.yml)
[![coverage](https://img.shields.io/badge/coverage-88%25-brightgreen.svg)](.)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](pyproject.toml)

Autonomous GitHub PR review agent. Runs Claude Sonnet 4.6 via OpenRouter with tool
use to fetch related files for context, then posts inline review comments on bugs,
security issues, missing tests, and edge cases.

## What makes it different
- **Tool-using agent, not RAG.** Calls `read_file`, `search_repo`, and
  `list_directory` to fetch the surrounding function, callers, and related
  tests before commenting. False-positive rate drops sharply.
- **Two-pass review for sensitive diffs.** When the diff touches auth, payments,
  deserialization, or any of ~30 known-dangerous patterns (`pickle.loads`,
  `shell=True`, `hashlib.md5`, hardcoded keys, etc.), a second pass runs with a
  stricter security persona and optionally a stronger model — controlled by
  `OPENROUTER_SECURITY_MODEL`. Findings are deduplicated before posting.

## Architecture

![component diagram](assets/architecture-components.png)

<details>
<summary>Source (mermaid)</summary>

```mermaid
flowchart LR
    PR[/"GitHub PR"/] -->|webhook| WH["FastAPI /webhook<br/>signature verify"]
    WH --> AG["Agent loop<br/>app/agent.py"]
    AG <-->|chat.completions + tools| OR[("OpenRouter<br/>Sonnet 4.6")]
    AG --> TOOLS["read_file · search_repo · list_directory"]
    TOOLS --> GH[("GitHub REST<br/>app/github.py")]
    AG --> GH
    AG -->|inline review comments| PR
```
</details>

Full component, webhook-sequence, and agent-loop diagrams in
[`docs/architecture.md`](docs/architecture.md). Architecture rationale (Sonnet vs
Opus, tool use vs RAG, etc.) in [`DECISIONS.md`](DECISIONS.md). Regenerate
diagrams from source with `./scripts/render-diagrams.sh`.

## Stack
- Python 3.11+, FastAPI webhook server
- OpenAI SDK pointed at `https://openrouter.ai/api/v1`
- Default model: `anthropic/claude-sonnet-4.5` (configurable via `OPENROUTER_MODEL`)
- `unidiff` for diff parsing
- `httpx` + `PyJWT` for GitHub REST + App auth

## Layout
```
app/      FastAPI webhook, agent loop, GitHub client, diff filter, CLI
tools/    Tool schemas + dispatcher (read_file, search_repo, list_directory)
evals/    Planted-bug test repos + precision/recall runner
```

## Quick start

```bash
make install                       # uv sync --extra dev
cp .env.example .env               # fill in OPENROUTER_API_KEY (+ GITHUB_TOKEN optional)

# Dry-run against any public PR — prints findings, posts nothing
make cli PR=https://github.com/owner/repo/pull/123

# Post review back to GitHub (needs GITHUB_TOKEN with PR write access)
make cli PR=https://github.com/owner/repo/pull/123 ARGS=--post

# Run the webhook server
make dev                           # uvicorn app.main:app --reload --port 3000
ngrok http 3000
```

See `make help` for every command.

## Webhook setup
1. Create a GitHub App with permissions: PR read+write, Contents read, Checks write.
2. Subscribe to `pull_request` events.
3. Point webhook URL at `https://<your-host>/webhook` with `GITHUB_WEBHOOK_SECRET`.
4. Install on the repos you want auto-reviewed.

## Configuration
See `.env.example`. Key knobs:
- `OPENROUTER_MODEL` — swap to `anthropic/claude-opus-4` for higher-stakes reviews.
- `AGENT_MAX_ITERATIONS` — hard cap on tool-use rounds (default 12).
- `AGENT_MAX_TOKENS` — per-completion cap (default 4096).

## Evals
`evals/test-repos/` holds small repos with deliberately planted bugs in `bugs.yaml`.
`pytest evals/` runs the agent against each and reports precision/recall per
category (off-by-one, null deref, SQLi, auth bypass, etc.) into `evals/RESULTS.md`.
