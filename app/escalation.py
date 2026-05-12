"""Detect sensitive diffs and run a second, security-focused review pass.

The base agent (`review_pr`) is fast and broad. When the diff touches auth,
payments, deserialization, or user-input boundaries we run an extra pass with
a stricter system prompt and an optional model override (e.g. Opus). The two
result sets are deduplicated by (path, line, category) before being returned
to the caller.

This file is the runtime equivalent of `.claude/agents/security-reviewer.md` —
that subagent file is for Claude Code; this is what fires inside the deployed
service.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path

from app.agent import ReviewComment, ReviewResult, review_pr
from app.diff_filter import changed_paths
from app.github import PRRef

log = logging.getLogger("agent.escalation")

# Paths that almost always warrant a security pass.
SENSITIVE_PATH_RE = re.compile(
    r"(?ix)"
    r"(?:^|/)("
    r"auth|authn|authz|login|signin|signup|register|session|jwt|oauth|saml|sso|"
    r"password|passwd|token|secret|crypto|cipher|"
    r"payment|payments|billing|stripe|checkout|charge|refund|"
    r"webhook|webhooks|"
    r"upload|uploads|download|"
    r"middleware|"
    r"deserial|pickle|yaml_load|"
    r"admin|permission|permissions|role|roles|rbac|acl"
    r")(?:/|\.|_|$)"
)

# Imports / API calls that strongly suggest a security-sensitive surface.
SENSITIVE_CONTENT_PATTERNS = [
    re.compile(r"\b(?:eval|exec)\s*\("),
    re.compile(r"\bpickle\.loads?\b"),
    re.compile(r"\byaml\.load\s*\("),  # unsafe yaml
    re.compile(r"\bsubprocess\.[a-z_]+\([^)]*shell\s*=\s*True"),
    re.compile(r"\brequests\.(get|post|put|delete|patch)\s*\([^)]*verify\s*=\s*False"),
    re.compile(r"\bos\.system\s*\("),
    re.compile(r"\bhashlib\.(md5|sha1)\b"),
    re.compile(r"\b(?:DROP|TRUNCATE)\s+TABLE\b", re.IGNORECASE),
    re.compile(r"sk_live_[A-Za-z0-9_]{8,}"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
]


@dataclass(frozen=True)
class EscalationDecision:
    triggered: bool
    reasons: tuple[str, ...]


def decide_escalation(diff_text: str) -> EscalationDecision:
    """Inspect a filtered diff. Return why (or why not) to escalate."""
    reasons: list[str] = []

    paths = changed_paths(diff_text)
    for p in paths:
        if SENSITIVE_PATH_RE.search(p):
            reasons.append(f"sensitive path: {p}")

    # Only scan added lines (those starting with `+` but not `+++`).
    added = "\n".join(
        line[1:]
        for line in diff_text.splitlines()
        if line.startswith("+") and not line.startswith("+++")
    )
    for pat in SENSITIVE_CONTENT_PATTERNS:
        m = pat.search(added)
        if m:
            reasons.append(f"sensitive pattern: {pat.pattern}")

    # De-dup reasons (preserve order).
    seen: set[str] = set()
    deduped: list[str] = []
    for r in reasons:
        if r not in seen:
            seen.add(r)
            deduped.append(r)

    return EscalationDecision(triggered=bool(deduped), reasons=tuple(deduped))


def _load_security_prompt() -> str:
    """Load the subagent persona from .claude/agents/security-reviewer.md.

    Falls back to an embedded prompt if the file is missing (e.g. inside a
    container where .claude/ wasn't copied).
    """
    candidate = Path(__file__).resolve().parent.parent / ".claude/agents/security-reviewer.md"
    if candidate.exists():
        text = candidate.read_text()
        # Strip the YAML front-matter — keep the body as the system prompt.
        if text.startswith("---"):
            parts = text.split("---", 2)
            if len(parts) >= 3:
                return parts[2].strip()
        return text.strip()
    return (
        "You are a security reviewer auditing a slice of code for vulnerabilities. "
        "Focus on injection, auth bypass, broken access control, cryptographic "
        "failures, insecure deserialization, SSRF, path traversal, hardcoded "
        "secrets, and unsafe defaults. Return an empty list when the diff is "
        "clean — do not invent issues."
    )


SECURITY_SYSTEM_PROMPT = _load_security_prompt()


def _dedupe(
    primary: list[ReviewComment], secondary: list[ReviewComment]
) -> list[ReviewComment]:
    """Merge two comment lists, keeping every primary, adding only non-duplicate
    secondary entries. A secondary is a duplicate if a primary already covers the
    same (path, line ±2, category).
    """
    out = list(primary)
    for s in secondary:
        is_dup = any(
            s.path == p.path
            and abs(s.line - p.line) <= 2
            and s.category == p.category
            for p in primary
        )
        if not is_dup:
            out.append(s)
    return out


def review_pr_with_escalation(
    gh,
    pr: PRRef,
    *,
    base_model: str | None = None,
    security_model: str | None = None,
    max_iterations: int | None = None,
) -> tuple[ReviewResult, EscalationDecision]:
    """Run the base review, then optionally a security pass, then merge.

    Returns the (possibly merged) `ReviewResult` plus the decision telemetry
    so callers can log *why* the second pass fired.
    """
    base = review_pr(gh, pr, model=base_model, max_iterations=max_iterations)

    # Re-fetch + re-filter to inspect for escalation. One extra GitHub call,
    # which is cheap relative to a second LLM round.
    from app.diff_filter import filter_diff

    raw = gh.get_pr_diff(pr)
    filtered, _ = filter_diff(raw)
    decision = decide_escalation(filtered)

    if not decision.triggered or not filtered.strip():
        reason = "no triggers" if not decision.triggered else "empty diff"
        log.info("escalation skipped: %s", reason)
        return base, decision

    security_model = security_model or os.environ.get("OPENROUTER_SECURITY_MODEL")
    log.info(
        "escalation triggered (%d reason(s)) — running security pass with model=%s",
        len(decision.reasons), security_model or "(default)",
    )

    sec = _run_security_pass(
        gh, pr, filtered_diff=filtered,
        model=security_model, max_iterations=max_iterations,
    )

    merged = _dedupe(base.comments, sec.comments)
    return (
        ReviewResult(
            comments=merged,
            iterations=base.iterations + sec.iterations,
            tool_calls=base.tool_calls + sec.tool_calls,
            skipped_paths=base.skipped_paths,
            raw_final_message=base.raw_final_message,
        ),
        decision,
    )


def _run_security_pass(
    gh,
    pr: PRRef,
    *,
    filtered_diff: str,
    model: str | None,
    max_iterations: int | None,
) -> ReviewResult:
    """Mirror of `review_pr` but with the security system prompt + pre-filtered diff."""
    import app.agent as agent_mod
    from app.prompts import user_prompt
    from tools.registry import TOOL_SCHEMAS, ToolContext, dispatch_tool

    client = agent_mod._openai_client()
    pr_meta = gh.get_pr(pr)
    assert pr.head_sha is not None
    ctx = ToolContext(gh=gh, owner=pr.owner, repo=pr.repo, ref=pr.head_sha)

    model = model or os.environ.get("OPENROUTER_MODEL", agent_mod.DEFAULT_MODEL)
    max_iterations = max_iterations or int(os.environ.get("AGENT_MAX_ITERATIONS", "12"))
    max_tokens = int(os.environ.get("AGENT_MAX_TOKENS", "4096"))

    messages = [
        {"role": "system", "content": SECURITY_SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt(filtered_diff, [], pr_meta)},
    ]
    tool_calls_total = 0
    final_text = ""
    iteration = 0

    for iteration in range(1, max_iterations + 1):  # noqa: B007 — value used after loop
        resp = client.chat.completions.create(
            model=model,
            messages=messages,
            tools=TOOL_SCHEMAS,
            max_tokens=max_tokens,
        )
        msg = resp.choices[0].message
        assistant_msg = {"role": "assistant", "content": msg.content or ""}
        if msg.tool_calls:
            assistant_msg["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                }
                for tc in msg.tool_calls
            ]
        messages.append(assistant_msg)

        if not msg.tool_calls:
            final_text = msg.content or ""
            break

        for tc in msg.tool_calls:
            tool_calls_total += 1
            result = dispatch_tool(tc.function.name, tc.function.arguments, ctx)
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": result})

    return ReviewResult(
        comments=agent_mod._parse_comments(final_text),
        iterations=iteration,
        tool_calls=tool_calls_total,
        skipped_paths=[],
        raw_final_message=final_text,
    )
