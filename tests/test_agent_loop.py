"""Agent loop tests with the OpenAI client mocked.

We stub `app.agent._openai_client` to return a `ScriptedClient` whose
`chat.completions.create` pops scripted responses off a queue. This lets us
prove the loop dispatches tools, threads tool results back, terminates on
end_turn, and parses the final JSON without ever touching the network.
"""

from __future__ import annotations

import json
from collections import deque
from types import SimpleNamespace

import pytest

import app.agent as agent_mod
from app.agent import review_pr
from app.github import PRRef

# ----- Scripted OpenAI -------------------------------------------------------


def _msg(content: str = "", tool_calls: list[dict] | None = None) -> SimpleNamespace:
    """Build an OpenAI-shaped assistant message: msg.content, msg.tool_calls."""
    tcs = None
    if tool_calls:
        tcs = [
            SimpleNamespace(
                id=tc["id"],
                type="function",
                function=SimpleNamespace(name=tc["name"], arguments=tc["arguments"]),
            )
            for tc in tool_calls
        ]
    return SimpleNamespace(content=content, tool_calls=tcs)


def _response(content: str = "", tool_calls: list[dict] | None = None) -> SimpleNamespace:
    """Build an OpenAI-shaped completion response: resp.choices[0].message."""
    return SimpleNamespace(choices=[SimpleNamespace(message=_msg(content, tool_calls))])


class ScriptedClient:
    """Quacks like openai.OpenAI for the agent loop."""

    def __init__(self, responses: list[SimpleNamespace]):
        self._queue: deque = deque(responses)
        self.calls: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        if not self._queue:
            raise AssertionError("ScriptedClient ran out of canned responses")
        return self._queue.popleft()


# ----- Minimal fake GitHub ---------------------------------------------------


class StubGitHub:
    """The slice of GitHubClient that review_pr + tool dispatch touch."""

    def __init__(self, *, diff: str, files: dict[str, str] | None = None):
        self.diff = diff
        self.files = files or {}
        self.tool_invocations: list[str] = []

    def get_pr(self, pr):
        pr.head_sha = "HEAD"
        pr.base_sha = "BASE"
        return {"title": "stub", "body": "", "user": {"login": "tester"}}

    def get_pr_diff(self, pr):
        return self.diff

    def get_file(self, owner, repo, path, ref):
        self.tool_invocations.append(f"read:{path}")
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path]

    def list_directory(self, owner, repo, path, ref):
        self.tool_invocations.append(f"ls:{path}")
        prefix = (path + "/") if path else ""
        names = sorted({
            p[len(prefix):].split("/", 1)[0]
            for p in self.files
            if p.startswith(prefix) and p != prefix
        })
        return [{"path": prefix + n, "type": "file", "size": 1} for n in names]

    def search_code(self, owner, repo, query, per_page=20):
        self.tool_invocations.append(f"search:{query}")
        return [
            {"path": p, "url": f"file://{p}", "score": 1.0}
            for p in self.files
            if query.lower() in self.files[p].lower()
        ]


# ----- Diff fixture ----------------------------------------------------------

DIFF = """\
diff --git a/app/login.py b/app/login.py
new file mode 100644
index 0000000..1111111
--- /dev/null
+++ b/app/login.py
@@ -0,0 +1,3 @@
+def login(u, p):
+    return u == 'admin'
+
"""


# ----- Tests -----------------------------------------------------------------


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    """review_pr reads OPENROUTER_API_KEY before deciding to build a client; we
    bypass that path by stubbing _openai_client outright. The env var is set
    only so existing assertions (if any) don't trip on missing config."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "test")


def test_loop_terminates_when_no_tool_calls(monkeypatch):
    client = ScriptedClient([
        _response(content=json.dumps({"comments": []})),
    ])
    monkeypatch.setattr(agent_mod, "_openai_client", lambda: client)

    gh = StubGitHub(diff=DIFF)
    pr = PRRef(owner="x", repo="y", number=1)
    result = review_pr(gh, pr, model="fake/model", max_iterations=3)

    assert result.iterations == 1
    assert result.tool_calls == 0
    assert result.comments == []
    assert len(client.calls) == 1
    assert gh.tool_invocations == []


def test_loop_dispatches_tool_then_finalizes(monkeypatch):
    client = ScriptedClient([
        _response(tool_calls=[
            {"id": "t1", "name": "read_file", "arguments": json.dumps({"path": "app/login.py"})},
        ]),
        _response(content=json.dumps({
            "comments": [
                {
                    "path": "app/login.py", "line": 2, "severity": "blocker",
                    "category": "security", "quote": "return u == 'admin'",
                    "body": "Hardcoded admin bypass.",
                }
            ]
        })),
    ])
    monkeypatch.setattr(agent_mod, "_openai_client", lambda: client)

    login_src = "def login(u, p):\n    return u == 'admin'\n"
    gh = StubGitHub(diff=DIFF, files={"app/login.py": login_src})
    pr = PRRef(owner="x", repo="y", number=1)
    result = review_pr(gh, pr, max_iterations=5)

    assert result.iterations == 2
    assert result.tool_calls == 1
    assert gh.tool_invocations == ["read:app/login.py"]
    assert len(result.comments) == 1
    c = result.comments[0]
    assert c.path == "app/login.py"
    assert c.severity == "blocker"


def test_loop_dispatches_multiple_tools_in_one_turn(monkeypatch):
    client = ScriptedClient([
        _response(tool_calls=[
            {"id": "a", "name": "list_directory", "arguments": json.dumps({"path": ""})},
            {"id": "b", "name": "search_repo", "arguments": json.dumps({"query": "admin"})},
        ]),
        _response(content=json.dumps({"comments": []})),
    ])
    monkeypatch.setattr(agent_mod, "_openai_client", lambda: client)

    gh = StubGitHub(diff=DIFF, files={"app/login.py": "admin secret"})
    pr = PRRef(owner="x", repo="y", number=1)
    result = review_pr(gh, pr, max_iterations=3)

    assert result.tool_calls == 2
    assert "ls:" in gh.tool_invocations[0]
    assert "search:admin" in gh.tool_invocations


def test_loop_honors_iteration_cap(monkeypatch):
    # Always reply with another tool call — should bail at max_iterations.
    looping_call = {"id": "loop", "name": "list_directory", "arguments": "{}"}
    client = ScriptedClient([
        _response(tool_calls=[looping_call]) for _ in range(10)
    ])
    monkeypatch.setattr(agent_mod, "_openai_client", lambda: client)

    gh = StubGitHub(diff=DIFF, files={"a.py": "x"})
    pr = PRRef(owner="x", repo="y", number=1)
    result = review_pr(gh, pr, max_iterations=3)

    assert result.iterations == 3
    assert result.tool_calls == 3
    assert result.comments == []  # no final JSON ever emitted
    assert len(client.calls) == 3


def test_loop_short_circuits_on_empty_filtered_diff(monkeypatch):
    """When every changed file is a lockfile, we should never hit the LLM."""
    diff_all_lockfile = """\
diff --git a/yarn.lock b/yarn.lock
index 1..2 100644
--- a/yarn.lock
+++ b/yarn.lock
@@ -1 +1 @@
-old
+new
"""
    sentinel = ScriptedClient([])  # if called, would assert empty queue

    def boom():
        raise AssertionError("openai client built despite empty diff")

    monkeypatch.setattr(agent_mod, "_openai_client", boom)

    gh = StubGitHub(diff=diff_all_lockfile)
    pr = PRRef(owner="x", repo="y", number=1)
    result = review_pr(gh, pr)

    assert result.iterations == 0
    assert result.tool_calls == 0
    assert result.comments == []
    assert "yarn.lock" in result.skipped_paths
    assert sentinel.calls == []  # not used; just here so var isn't dead


def test_loop_recovers_when_tool_args_are_bad_json(monkeypatch):
    """A bad-JSON tool call should be reported back to the model, not crash the loop."""
    client = ScriptedClient([
        _response(tool_calls=[
            {"id": "bad", "name": "read_file", "arguments": "{not valid json"},
        ]),
        _response(content=json.dumps({"comments": []})),
    ])
    monkeypatch.setattr(agent_mod, "_openai_client", lambda: client)

    gh = StubGitHub(diff=DIFF, files={})
    pr = PRRef(owner="x", repo="y", number=1)
    result = review_pr(gh, pr)
    assert result.iterations == 2
    assert result.tool_calls == 1
    assert result.comments == []
