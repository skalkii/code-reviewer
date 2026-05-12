# Architecture

Three diagrams, each answering a different "how does this work" question.

1. **Component view** — what lives where in the repo.
2. **Webhook sequence** — what happens between PR push and posted review.
3. **Agent loop** — the inner loop that drives tool use.

---

## 1. Component view

```mermaid
flowchart LR
    subgraph GH["GitHub"]
        PR[/"Pull Request"/]
        API[("GitHub REST API")]
    end

    subgraph Fly["Fly.io — code-reviewer service"]
        direction TB
        WH["app/main.py<br/>FastAPI /webhook"]
        SIG["HMAC-SHA256<br/>signature verify"]
        BG["BackgroundTasks<br/>(in-process)"]
        AGENT["app/agent.py<br/>review loop"]
        FILTER["app/diff_filter.py<br/>strip lockfiles + generated"]
        GHCLI["app/github.py<br/>REST client + App JWT"]
        TOOLS["tools/registry.py<br/>read_file · search_repo · list_directory"]
    end

    OR[("OpenRouter<br/>anthropic/claude-sonnet-4.5")]

    PR -->|webhook: pull_request| WH
    WH --> SIG --> BG --> AGENT
    AGENT --> FILTER
    AGENT --> GHCLI
    GHCLI --> API
    AGENT <-->|chat.completions + tools| OR
    AGENT --> TOOLS
    TOOLS --> GHCLI
    AGENT -->|post_review| GHCLI

    subgraph Local["Local / CI"]
        CLI["app/cli.py<br/>--pr <url>"]
        EVAL["evals/runner.py<br/>+ fake_github.py"]
    end
    CLI --> AGENT
    EVAL --> AGENT
```

Notes:

- Every GitHub call goes through `app/github.py`. No direct REST elsewhere.
- Every model call goes through `app/agent.py`. No direct OpenRouter elsewhere.
- The eval runner swaps in `evals/fake_github.py` for the GitHub client — the
  agent loop is unchanged, which is why offline eval is fast and free.

---

## 2. Webhook sequence

What happens between "developer pushes a commit" and "agent posts a review".

```mermaid
sequenceDiagram
    autonumber
    participant Dev as Developer
    participant GH as GitHub
    participant FA as FastAPI /webhook
    participant BG as BackgroundTasks
    participant AG as Agent loop
    participant OR as OpenRouter

    Dev->>GH: git push
    GH->>FA: POST /webhook (pull_request: opened/synchronize)
    FA->>FA: verify X-Hub-Signature-256 (HMAC-SHA256)
    alt invalid signature
        FA-->>GH: 401
    else valid
        FA->>BG: enqueue _run_review(payload)
        FA-->>GH: 200 {status: queued}
    end

    BG->>GH: POST /app/installations/{id}/access_tokens  (App JWT)
    GH-->>BG: installation token
    BG->>GH: GET /repos/{slug}/pulls/{n}                  (PR meta + head SHA)
    BG->>GH: GET /repos/{slug}/pulls/{n} (Accept: v3.diff)
    GH-->>BG: unified diff
    BG->>BG: filter_diff → drop lockfiles/generated/vendored

    loop until end_turn or max_iterations
        BG->>OR: chat.completions (messages + tools)
        OR-->>BG: assistant message + optional tool_calls
        opt tool_calls present
            BG->>GH: read_file / search_repo / list_directory
            GH-->>BG: file contents / search hits / dir entries
            BG->>OR: tool result messages
        end
    end

    BG->>BG: parse final JSON → ReviewComment[]
    alt comments non-empty
        BG->>GH: POST /repos/{slug}/pulls/{n}/reviews  (inline comments)
    else clean diff
        BG-->>BG: no-op
    end
```

The signature check uses `hmac.compare_digest` (constant-time). The installation
token expires in ~1 hour; we mint a fresh one per webhook rather than caching,
because the cost is one extra REST call and it sidesteps an entire class of
"stale token" bugs.

---

## 3. Agent loop

The inner loop in `app/agent.py::review_pr`. This is where the LLM differentiator
lives — the model decides when it has enough context, not us.

```mermaid
flowchart TD
    START([review_pr called]) --> META[fetch PR metadata + diff]
    META --> FILT[filter_diff]
    FILT --> EMPTY{filtered diff<br/>empty?}
    EMPTY -- yes --> RET0([return empty review])
    EMPTY -- no --> SEED[seed messages:<br/>system prompt + diff + skipped paths]
    SEED --> CALL[OpenRouter chat.completions<br/>model + tools]
    CALL --> RESP{assistant message<br/>has tool_calls?}
    RESP -- no --> PARSE[parse final message<br/>extract JSON]
    PARSE --> COMMENTS([ReviewResult comments])
    RESP -- yes --> DISP["dispatch each tool_call<br/>read_file · search_repo · list_directory"]
    DISP --> APPEND[append tool results<br/>to messages]
    APPEND --> CAP{iterations<br/>≥ max?}
    CAP -- no --> CALL
    CAP -- yes --> PARSE
```

Hard caps:

- `AGENT_MAX_ITERATIONS=12` — runaway protection. In practice, real PR reviews
  end at 3–5 turns.
- `AGENT_MAX_TOKENS=4096` per completion — bounds the per-call cost.
- `MAX_FILE_BYTES=200_000` in the tool dispatcher — files larger than this are
  truncated with a `truncated: true` marker so the model knows what it's missing.
- `MAX_LIST_ENTRIES=200` in `list_directory` — same idea for huge dirs.

JSON extraction in `_extract_json` tries three strategies in order: raw parse,
fenced code block (` ```json `), embedded `{...}` substring. Malformed comment
entries are dropped with a warning rather than failing the whole review — one
bad comment shouldn't bin nine good ones.

---

## Rendering offline

To export these diagrams to SVG/PNG for a portfolio, install
[`@mermaid-js/mermaid-cli`](https://github.com/mermaid-js/mermaid-cli) and run:

```bash
npx -y @mermaid-js/mermaid-cli -i docs/architecture.md -o assets/architecture.svg
```

Or use `scripts/render-diagrams.sh` (see repo root) which wraps the same command
and produces a single PNG per diagram in `assets/`.
