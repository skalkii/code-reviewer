# Architecture decisions

Short rationale for the non-obvious choices in this repo. Each entry is the
question a reviewer or future maintainer is most likely to ask first.

## Sonnet 4.6 as the default reviewer, not Opus

Opus is sharper on adversarial security review and tricky concurrency, but the
median PR is mostly straightforward logic with a few subtle traps. Sonnet 4.6
catches those traps at roughly 5× lower cost per call and ~2× lower latency on
the agent loop. For a bot that has to review every PR opened against a repo,
cost and latency dominate — a 20-second review that catches 80% of bugs is more
valuable than a 90-second review that catches 90%.

The model is configurable via `OPENROUTER_MODEL`. The `.claude/agents/security-reviewer.md`
subagent escalates to Opus for diffs touching auth, payments, deserialization, or
user input parsing — the categories where the cost difference is justified.

## Tool use, not RAG

Two real options for giving the reviewer extra context:

1. **RAG over the repo at PR time** — embed every file at PR head, retrieve
   top-K snippets for the diff.
2. **Tool use** — let the model call `read_file`, `search_repo`, `list_directory`
   on demand.

We picked tool use because:

- The model is much better than a similarity search at deciding *which* file it
  needs next. If the diff modifies `verify_signature`, the model knows to read
  the auth middleware that calls it; an embedding-based retriever often returns
  a different `verify_*` function in an unrelated module.
- Indexing cost is zero per PR. RAG needs an indexing pipeline, freshness logic,
  and a vector store. Tool use is just three REST endpoints behind a wrapper.
- Retrieval failures are observable. Every tool call is logged with input and
  output (`tools/registry.py`). A bad RAG hit silently corrupts the context
  window.

The trade-off is latency: tool use serializes multiple round trips. We cap at
`AGENT_MAX_ITERATIONS=12` and budget for it. In practice most reviews use 2–4
tool calls.

## Inline review comments, not a single PR summary

The GitHub PR review API has two surfaces:

- **PR comment** — one long markdown blob attached to the PR.
- **Review comments** — anchored to a file and a line number in the diff.

Inline comments are strictly better:

- They land where the developer is already looking. The fix is one keystroke
  away (`r` to reply, `Suggest change` to apply).
- Each finding is independently dismissible. A reviewer can resolve six valid
  findings and push back on one false positive without losing the others.
- Reviewers learn to trust the bot faster because the comment is right next to
  the line it describes — no scrolling to map back.

The cost is a stricter output contract: the model must emit a valid `(path, line)`
pair for every finding. We enforce that in `app/agent.py::_parse_comments`, drop
malformed entries with a warning, and never invent fallback positions.

## No fine-tuning

A fine-tuned model on a corpus of real review comments would, in theory, write
more idiomatic feedback. We chose not to for three reasons:

- **Data scarcity.** Public PR review corpora are noisy. The cleanest reviews
  are private to the companies that produce them.
- **Maintenance cost.** A fine-tuned model is pinned to a base. We lose Sonnet
  upgrades unless we redo the training run.
- **The base model is already strong enough.** The system prompt and tool use
  carry most of the weight. The eval baseline (see `evals/RESULTS.md`) is
  measured against the unmodified model — anything fine-tuning adds is gravy.

If a reviewer-style fine-tune becomes available from Anthropic, we'd swap it in
behind the same `OPENROUTER_MODEL` knob — no architecture change required.

## Webhook server stays warm

Fly.io with autoscaling, not Lambda. Cold-start latency on a cold container is
~3 seconds; the PR-review p50 budget is ~25 seconds end-to-end. A cold start
eats 12% of that. Keeping one warm instance costs roughly $3/month and is
strictly worth it for a portfolio project where the demo is "open a PR and see
a comment appear within a minute".

## Background tasks, not a queue (for now)

The webhook hands the review off to `BackgroundTasks` and returns 200 immediately.
For a portfolio install at < 10 PRs/day this is fine. The migration path to
Redis + RQ (or Cloud Tasks) is bounded: replace the `background.add_task(...)`
call with an enqueue. We have not paid that complexity tax yet because we have
not earned it.

## Filtering happens before the model sees the diff

Lockfiles, generated code, vendored directories, and binary blobs are stripped
in `app/diff_filter.py` before the diff hits the model. Two reasons:

- **Cost.** A 200KB `yarn.lock` diff burns ~50K tokens for zero useful review.
- **Signal.** The model fixates on the largest file in its context. A
  giant lockfile drowns out the 30-line auth change you actually want reviewed.

The filter is conservative — it errs on the side of skipping. If a project
deliberately commits something that looks generated, the filter is one
allowlist entry away from letting it through.

## Eval matching uses ±2 line tolerance

A real reviewer sometimes anchors a comment one or two lines above or below the
exact offending line — at the function header, or at the `if` that gates the
bug. Requiring an exact match would penalize the model for being human-shaped.
±2 is empirically the smallest window that doesn't penalize plausible anchoring.
We can tighten it (or weight by severity) once the eval set is bigger.
