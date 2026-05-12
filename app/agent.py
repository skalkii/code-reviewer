"""Agent loop. All Claude/OpenRouter calls go through this module."""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any

from openai import OpenAI

from app.diff_filter import filter_diff
from app.github import GitHubClient, PRRef
from app.prompts import SYSTEM_PROMPT, user_prompt
from tools.registry import TOOL_SCHEMAS, ToolContext, dispatch_tool

log = logging.getLogger("agent")

DEFAULT_MODEL = "anthropic/claude-sonnet-4.5"
DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"


@dataclass
class ReviewComment:
    path: str
    line: int
    severity: str
    category: str
    quote: str
    body: str

    def to_github_comment(self) -> dict[str, Any]:
        body_md = f"**[{self.severity}/{self.category}]** {self.body}"
        return {"path": self.path, "line": self.line, "side": "RIGHT", "body": body_md}


@dataclass
class ReviewResult:
    comments: list[ReviewComment]
    iterations: int
    tool_calls: int
    skipped_paths: list[str] = field(default_factory=list)
    raw_final_message: str = ""


def _openai_client() -> OpenAI:
    api_key = os.environ.get("OPENROUTER_API_KEY")
    if not api_key:
        raise RuntimeError("OPENROUTER_API_KEY not set")
    base_url = os.environ.get("OPENROUTER_BASE_URL", DEFAULT_BASE_URL)
    default_headers: dict[str, str] = {}
    if site := os.environ.get("OPENROUTER_SITE_URL"):
        default_headers["HTTP-Referer"] = site
    if app := os.environ.get("OPENROUTER_APP_NAME"):
        default_headers["X-Title"] = app
    return OpenAI(api_key=api_key, base_url=base_url, default_headers=default_headers)


_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*\})\s*```", re.DOTALL)


def _extract_json(text: str) -> dict[str, Any] | None:
    text = text.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    m = _JSON_FENCE_RE.search(text)
    if m:
        try:
            return json.loads(m.group(1))
        except json.JSONDecodeError:
            pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            return None
    return None


def _parse_comments(text: str) -> list[ReviewComment]:
    obj = _extract_json(text)
    if not obj or not isinstance(obj, dict):
        log.warning("could not parse final message as JSON: %r", text[:200])
        return []
    raw = obj.get("comments", [])
    if not isinstance(raw, list):
        return []
    out: list[ReviewComment] = []
    for c in raw:
        if not isinstance(c, dict):
            continue
        try:
            out.append(
                ReviewComment(
                    path=str(c["path"]),
                    line=int(c["line"]),
                    severity=str(c.get("severity", "minor")),
                    category=str(c.get("category", "bug")),
                    quote=str(c.get("quote", "")),
                    body=str(c.get("body", "")),
                )
            )
        except (KeyError, ValueError, TypeError) as e:
            log.warning("dropping malformed comment %r: %s", c, e)
    return out


def review_pr(
    gh: GitHubClient,
    pr: PRRef,
    *,
    model: str | None = None,
    max_iterations: int | None = None,
    max_tokens: int | None = None,
) -> ReviewResult:
    """Run the full review pipeline for one PR: fetch diff, agent loop, parse."""
    model = model or os.environ.get("OPENROUTER_MODEL", DEFAULT_MODEL)
    max_iterations = max_iterations or int(os.environ.get("AGENT_MAX_ITERATIONS", "12"))
    max_tokens = max_tokens or int(os.environ.get("AGENT_MAX_TOKENS", "4096"))

    pr_meta = gh.get_pr(pr)
    assert pr.head_sha is not None
    raw_diff = gh.get_pr_diff(pr)
    filtered_diff, skipped = filter_diff(raw_diff)

    if not filtered_diff.strip():
        log.info("nothing to review after filtering — %d skipped", len(skipped))
        return ReviewResult(comments=[], iterations=0, tool_calls=0, skipped_paths=skipped)

    client = _openai_client()
    ctx = ToolContext(gh=gh, owner=pr.owner, repo=pr.repo, ref=pr.head_sha)

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt(filtered_diff, skipped, pr_meta)},
    ]

    tool_calls_total = 0
    final_text = ""

    for iteration in range(1, max_iterations + 1):
        log.info("iter=%d sending request model=%s", iteration, model)
        resp = client.chat.completions.create(
            model=model,
            messages=messages,
            tools=TOOL_SCHEMAS,
            max_tokens=max_tokens,
        )
        choice = resp.choices[0]
        msg = choice.message

        assistant_msg: dict[str, Any] = {"role": "assistant", "content": msg.content or ""}
        if msg.tool_calls:
            assistant_msg["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {
                        "name": tc.function.name,
                        "arguments": tc.function.arguments,
                    },
                }
                for tc in msg.tool_calls
            ]
        messages.append(assistant_msg)

        if not msg.tool_calls:
            final_text = msg.content or ""
            log.info("iter=%d end_turn", iteration)
            break

        for tc in msg.tool_calls:
            tool_calls_total += 1
            result = dispatch_tool(tc.function.name, tc.function.arguments, ctx)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": result,
                }
            )
    else:
        log.warning("hit max_iterations=%d without end_turn", max_iterations)

    comments = _parse_comments(final_text)
    return ReviewResult(
        comments=comments,
        iterations=iteration,
        tool_calls=tool_calls_total,
        skipped_paths=skipped,
        raw_final_message=final_text,
    )
