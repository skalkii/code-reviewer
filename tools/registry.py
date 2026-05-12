"""Agent tools: OpenAI function-call schemas + dispatcher.

Tools operate against a repo at a specific git ref (PR head SHA).
Every dispatch is logged via the `logger` argument for observability.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.github import GitHubClient

log = logging.getLogger("agent.tools")

MAX_FILE_BYTES = 200_000
MAX_LIST_ENTRIES = 200


TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": (
                "Read the full contents of a file in the PR's repository at the PR head commit. "
                "Use this to fetch surrounding context that does not appear in the diff: callers, "
                "callees, type definitions, related tests, config files."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Repository-relative path, e.g. 'src/auth/login.py'",
                    },
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_repo",
            "description": (
                "Search the repository for code matching a query. Returns matching file paths. "
                "Use to find callers of a changed function, similar patterns, or related files."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Code-search query (function name, symbol, string).",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_directory",
            "description": (
                "List entries in a repository directory at the PR head commit. "
                "Use to orient yourself in unfamiliar parts of the codebase."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Directory path, '' for repo root.",
                        "default": "",
                    },
                },
                "required": [],
            },
        },
    },
]


@dataclass
class ToolContext:
    gh: GitHubClient
    owner: str
    repo: str
    ref: str


def _read_file(ctx: ToolContext, args: dict[str, Any]) -> str:
    path = args["path"]
    try:
        content = ctx.gh.get_file(ctx.owner, ctx.repo, path, ctx.ref)
    except FileNotFoundError:
        return json.dumps({"error": "file not found", "path": path})
    except IsADirectoryError:
        return json.dumps({"error": "path is a directory", "path": path})
    if len(content) > MAX_FILE_BYTES:
        truncated = content[:MAX_FILE_BYTES]
        return json.dumps(
            {
                "path": path,
                "truncated": True,
                "shown_bytes": MAX_FILE_BYTES,
                "total_bytes": len(content),
                "content": truncated,
            }
        )
    return json.dumps({"path": path, "truncated": False, "content": content})


def _search_repo(ctx: ToolContext, args: dict[str, Any]) -> str:
    query = args["query"]
    try:
        hits = ctx.gh.search_code(ctx.owner, ctx.repo, query)
    except Exception as e:
        return json.dumps({"error": str(e), "query": query})
    return json.dumps({"query": query, "count": len(hits), "results": hits})


def _list_directory(ctx: ToolContext, args: dict[str, Any]) -> str:
    path = args.get("path", "") or ""
    try:
        entries = ctx.gh.list_directory(ctx.owner, ctx.repo, path, ctx.ref)
    except FileNotFoundError:
        return json.dumps({"error": "not found", "path": path})
    except NotADirectoryError:
        return json.dumps({"error": "not a directory", "path": path})
    return json.dumps({"path": path, "entries": entries[:MAX_LIST_ENTRIES]})


_DISPATCH: dict[str, Callable[[ToolContext, dict[str, Any]], str]] = {
    "read_file": _read_file,
    "search_repo": _search_repo,
    "list_directory": _list_directory,
}


def dispatch_tool(name: str, raw_args: str, ctx: ToolContext) -> str:
    """Execute a tool call. Always returns a JSON string for the model."""
    try:
        args = json.loads(raw_args) if raw_args else {}
    except json.JSONDecodeError as e:
        log.warning("tool=%s bad_json args=%r err=%s", name, raw_args, e)
        return json.dumps({"error": f"invalid JSON arguments: {e}"})

    fn = _DISPATCH.get(name)
    if not fn:
        log.warning("tool=%s unknown", name)
        return json.dumps({"error": f"unknown tool: {name}"})

    log.info("tool=%s args=%s", name, args)
    try:
        result = fn(ctx, args)
    except Exception as e:
        log.exception("tool=%s crashed", name)
        return json.dumps({"error": f"tool crashed: {e}"})
    log.info("tool=%s ok bytes=%d", name, len(result))
    return result
