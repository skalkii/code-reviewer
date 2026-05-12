"""Tests for app/escalation.py: detection + dedupe + integrated flow."""

from __future__ import annotations

import json
from collections import deque
from types import SimpleNamespace

import pytest

import app.agent as agent_mod
import app.escalation as esc
from app.agent import ReviewComment, ReviewResult
from app.escalation import (
    _dedupe,
    decide_escalation,
    review_pr_with_escalation,
)
from app.github import PRRef

# ----- Detection -------------------------------------------------------------


def _diff_for(path: str, body: str) -> str:
    lines = body.splitlines()
    n = max(len(lines), 1)
    head = (
        f"diff --git a/{path} b/{path}\n"
        "new file mode 100644\n"
        "index 0000000..1234567\n"
        "--- /dev/null\n"
        f"+++ b/{path}\n"
        f"@@ -0,0 +1,{n} @@\n"
    )
    return head + "".join("+" + ln + "\n" for ln in lines)


def test_decide_triggers_on_auth_path():
    diff = _diff_for("app/auth/login.py", "def login():\n    pass\n")
    d = decide_escalation(diff)
    assert d.triggered
    assert any("sensitive path" in r for r in d.reasons)


def test_decide_triggers_on_payment_path():
    d = decide_escalation(_diff_for("billing/stripe_webhook.py", "x = 1\n"))
    assert d.triggered


def test_decide_triggers_on_unsafe_pattern_even_in_neutral_path():
    diff = _diff_for("util/parse.py", "data = pickle.loads(blob)\n")
    d = decide_escalation(diff)
    assert d.triggered
    assert any("sensitive pattern" in r for r in d.reasons)


def test_decide_triggers_on_md5():
    diff = _diff_for("hashing.py", "import hashlib\nhashlib.md5(x).hexdigest()\n")
    d = decide_escalation(diff)
    assert d.triggered


def test_decide_triggers_on_shell_true():
    diff = _diff_for("ops/runner.py", "subprocess.check_output(cmd, shell=True)\n")
    d = decide_escalation(diff)
    assert d.triggered


def test_decide_skips_benign_diff():
    diff = _diff_for("app/format.py", "def fmt(x):\n    return f'{x:>4}'\n")
    d = decide_escalation(diff)
    assert not d.triggered
    assert d.reasons == ()


def test_decide_does_not_trigger_on_removed_lines_only():
    # An MD5 call being REMOVED should not escalate — only added lines count.
    diff = (
        "diff --git a/x.py b/x.py\n"
        "index 1..2 100644\n"
        "--- a/x.py\n"
        "+++ b/x.py\n"
        "@@ -1,2 +1 @@\n"
        " keep\n"
        "-hashlib.md5(x)\n"
    )
    d = decide_escalation(diff)
    assert not d.triggered


# ----- Dedupe ----------------------------------------------------------------


def _rc(path: str, line: int, category: str = "security") -> ReviewComment:
    return ReviewComment(
        path=path, line=line, severity="major", category=category,
        quote="", body="",
    )


def test_dedupe_drops_secondary_within_tolerance():
    primary = [_rc("a.py", 10)]
    secondary = [_rc("a.py", 11)]
    out = _dedupe(primary, secondary)
    assert len(out) == 1
    assert out[0] is primary[0]


def test_dedupe_keeps_secondary_when_far_apart():
    primary = [_rc("a.py", 10)]
    secondary = [_rc("a.py", 50)]
    out = _dedupe(primary, secondary)
    assert len(out) == 2


def test_dedupe_keeps_secondary_with_different_category():
    primary = [_rc("a.py", 10, category="security")]
    secondary = [_rc("a.py", 10, category="bug")]
    out = _dedupe(primary, secondary)
    assert len(out) == 2


def test_dedupe_preserves_primary_order_and_appends_extras():
    primary = [_rc("a.py", 10), _rc("a.py", 20)]
    secondary = [_rc("a.py", 11), _rc("c.py", 1)]
    out = _dedupe(primary, secondary)
    assert [c.line for c in out[:2]] == [10, 20]
    assert out[2].path == "c.py"


# ----- Integrated flow (scripted OpenAI) -------------------------------------


def _msg(content="", tool_calls=None):
    return SimpleNamespace(content=content, tool_calls=tool_calls)


def _response(content=""):
    return SimpleNamespace(choices=[SimpleNamespace(message=_msg(content))])


class ScriptedClient:
    def __init__(self, responses):
        self._queue = deque(responses)
        self.calls: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        if not self._queue:
            raise AssertionError("ScriptedClient drained")
        return self._queue.popleft()


class StubGitHub:
    def __init__(self, diff: str):
        self.diff = diff

    def get_pr(self, pr):
        pr.head_sha = "HEAD"
        pr.base_sha = "BASE"
        return {"title": "x", "body": "", "user": {"login": "u"}}

    def get_pr_diff(self, pr):
        return self.diff

    def get_file(self, *a, **k):
        raise FileNotFoundError()

    def list_directory(self, *a, **k):
        return []

    def search_code(self, *a, **k):
        return []


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test")


def test_escalation_skipped_for_benign_diff(monkeypatch):
    benign = _diff_for("app/format.py", "def fmt(x):\n    return x\n")
    base_resp = _response(json.dumps({"comments": []}))
    client = ScriptedClient([base_resp])
    monkeypatch.setattr(agent_mod, "_openai_client", lambda: client)
    monkeypatch.setattr(esc, "_run_security_pass",
                        lambda *a, **k: pytest.fail("security pass should not run"))

    gh = StubGitHub(benign)
    pr = PRRef(owner="x", repo="y", number=1)
    result, decision = review_pr_with_escalation(gh, pr, max_iterations=2)

    assert decision.triggered is False
    assert result.comments == []
    assert len(client.calls) == 1


def test_escalation_runs_when_diff_touches_auth(monkeypatch):
    sensitive = _diff_for("app/auth/login.py", "def login(u, p):\n    return u == 'admin'\n")
    # Base pass: no findings; security pass: one finding.
    base_call = _response(json.dumps({"comments": []}))
    monkeypatch.setattr(agent_mod, "_openai_client", lambda: ScriptedClient([base_call]))

    sec_finding = ReviewComment(
        path="app/auth/login.py", line=2, severity="blocker",
        category="security", quote="", body="hardcoded admin",
    )
    sec_calls: list[dict] = []

    def fake_sec_pass(gh, pr, *, filtered_diff, model, max_iterations):
        sec_calls.append({"model": model, "diff_len": len(filtered_diff)})
        return ReviewResult(
            comments=[sec_finding], iterations=1, tool_calls=0,
            skipped_paths=[], raw_final_message="",
        )

    monkeypatch.setattr(esc, "_run_security_pass", fake_sec_pass)

    gh = StubGitHub(sensitive)
    pr = PRRef(owner="x", repo="y", number=1)
    result, decision = review_pr_with_escalation(
        gh, pr, security_model="anthropic/claude-opus-4", max_iterations=2,
    )

    assert decision.triggered
    assert any("auth" in r for r in decision.reasons)
    assert len(sec_calls) == 1
    assert sec_calls[0]["model"] == "anthropic/claude-opus-4"
    assert len(result.comments) == 1
    assert result.comments[0].body == "hardcoded admin"


def test_escalation_dedupes_overlapping_findings(monkeypatch):
    sensitive = _diff_for("payments/charge.py", "import pickle\npickle.loads(req.body)\n")
    primary_finding = ReviewComment(
        path="payments/charge.py", line=2, severity="blocker",
        category="security", quote="", body="from base",
    )
    base_response = _response(json.dumps({
        "comments": [{
            "path": primary_finding.path, "line": primary_finding.line,
            "severity": "blocker", "category": "security",
            "quote": "", "body": "from base",
        }]
    }))
    monkeypatch.setattr(agent_mod, "_openai_client", lambda: ScriptedClient([base_response]))

    sec_finding = ReviewComment(
        path="payments/charge.py", line=3, severity="blocker",
        category="security", quote="", body="from sec — same bug",
    )

    def fake_sec_pass(*a, **k):
        return ReviewResult(
            comments=[sec_finding], iterations=1, tool_calls=0,
            skipped_paths=[], raw_final_message="",
        )

    monkeypatch.setattr(esc, "_run_security_pass", fake_sec_pass)

    gh = StubGitHub(sensitive)
    pr = PRRef(owner="x", repo="y", number=1)
    result, decision = review_pr_with_escalation(gh, pr, max_iterations=2)

    assert decision.triggered
    assert len(result.comments) == 1  # dedup kept primary
    assert result.comments[0].body == "from base"
