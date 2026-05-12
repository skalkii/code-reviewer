"""Direct tests for app.escalation._run_security_pass — the inner loop that
mirrors review_pr but with the security system prompt. Mocking matches the
agent-loop test pattern.
"""

from __future__ import annotations

import json
from collections import deque
from types import SimpleNamespace

import pytest

import app.agent as agent_mod
import app.escalation as esc
from app.github import PRRef


def _msg(content="", tool_calls=None):
    return SimpleNamespace(content=content, tool_calls=tool_calls)


def _resp(content="", tool_calls=None):
    return SimpleNamespace(choices=[SimpleNamespace(message=_msg(content, tool_calls))])


class ScriptedClient:
    def __init__(self, responses):
        self._q = deque(responses)
        self.calls: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.calls.append(kw)
        return self._q.popleft()


class StubGH:
    def __init__(self, files=None):
        self.files = files or {}

    def get_pr(self, pr):
        pr.head_sha = "HEAD"
        pr.base_sha = "BASE"
        return {"title": "x", "body": "", "user": {"login": "u"}}

    def get_file(self, owner, repo, path, ref):
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path]

    def list_directory(self, *a, **k):
        return []

    def search_code(self, *a, **k):
        return []


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test")


def test_security_pass_uses_security_system_prompt(monkeypatch):
    """The security pass must send SECURITY_SYSTEM_PROMPT as the first message."""
    client = ScriptedClient([_resp(content=json.dumps({"comments": []}))])
    monkeypatch.setattr(agent_mod, "_openai_client", lambda: client)

    gh = StubGH()
    pr = PRRef(owner="o", repo="r", number=1, head_sha="HEAD")
    out = esc._run_security_pass(
        gh, pr, filtered_diff="diff --git a/x.py b/x.py\n",
        model="my/security-model", max_iterations=2,
    )

    assert out.iterations == 1
    assert out.comments == []
    sent = client.calls[0]
    assert sent["model"] == "my/security-model"
    system_msg = sent["messages"][0]
    assert system_msg["role"] == "system"
    assert system_msg["content"] == esc.SECURITY_SYSTEM_PROMPT
    # System prompt should look like the security persona, not the base prompt.
    assert "security reviewer" in esc.SECURITY_SYSTEM_PROMPT.lower()


def test_security_pass_dispatches_tools_and_parses_final(monkeypatch):
    """End-to-end: tool call → tool result → final JSON parsed."""
    tool_call = SimpleNamespace(
        id="t1",
        type="function",
        function=SimpleNamespace(name="read_file", arguments=json.dumps({"path": "x.py"})),
    )
    final = _resp(content=json.dumps({
        "comments": [
            {
                "path": "x.py", "line": 1, "severity": "blocker",
                "category": "security", "quote": "", "body": "boom",
            }
        ]
    }))
    client = ScriptedClient([
        _resp(tool_calls=[tool_call]),
        final,
    ])
    monkeypatch.setattr(agent_mod, "_openai_client", lambda: client)

    gh = StubGH(files={"x.py": "secret"})
    pr = PRRef(owner="o", repo="r", number=1, head_sha="HEAD")
    out = esc._run_security_pass(
        gh, pr, filtered_diff="diff --git a/x.py b/x.py\n",
        model=None, max_iterations=5,
    )
    assert out.iterations == 2
    assert out.tool_calls == 1
    assert len(out.comments) == 1
    assert out.comments[0].body == "boom"


def test_security_pass_honors_iteration_cap(monkeypatch):
    loop_call = SimpleNamespace(
        id="loop", type="function",
        function=SimpleNamespace(name="list_directory", arguments="{}"),
    )
    client = ScriptedClient([_resp(tool_calls=[loop_call]) for _ in range(5)])
    monkeypatch.setattr(agent_mod, "_openai_client", lambda: client)

    gh = StubGH()
    pr = PRRef(owner="o", repo="r", number=1, head_sha="HEAD")
    out = esc._run_security_pass(
        gh, pr, filtered_diff="diff --git a/x.py b/x.py\n",
        model=None, max_iterations=2,
    )
    assert out.iterations == 2
    assert out.tool_calls == 2
    assert out.comments == []
