"""Direct tests for app.main._run_review — the background-task entrypoint.

Covers the two GitHub auth paths (App installation token vs raw PAT) and the
post/skip branches when the agent returns findings vs an empty list.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

import app.main as main_mod
from app.agent import ReviewComment, ReviewResult
from app.escalation import EscalationDecision


class FakeGH:
    """Stand-in for GitHubClient. Tracks calls so the test can assert them."""

    def __init__(self, *, app_id=None, private_key=None, token=None):
        self._app_id = app_id
        self._private_key = private_key
        self._token = token
        self.installation_token_calls: list[int] = []
        self.with_token_calls: list[str] = []
        self.post_review_calls: list[dict[str, Any]] = []
        self.closed = False

    def installation_token(self, installation_id: int) -> str:
        self.installation_token_calls.append(installation_id)
        return "ghs_inst_xyz"

    def with_token(self, token: str):
        self.with_token_calls.append(token)
        inst = FakeGH(token=token)
        inst._parent = self  # for traceability
        return inst

    def post_review(self, pr, comments, body=""):
        self.post_review_calls.append({"pr": pr, "comments": comments, "body": body})
        return {"id": 1}

    def close(self):
        self.closed = True


@dataclass
class _Captured:
    gh_passed_to_agent: object
    pr_passed_to_agent: object
    result: ReviewResult
    decision: EscalationDecision


@pytest.fixture
def env(monkeypatch):
    captured: dict = {}

    def fake_review(gh, pr, **kw):
        captured["gh"] = gh
        captured["pr"] = pr
        return captured["result"], captured["decision"]

    monkeypatch.setattr(main_mod, "review_pr_with_escalation", fake_review)
    return captured


def _payload(
    *, with_installation: bool = True, action: str = "opened"
) -> dict[str, Any]:
    p: dict[str, Any] = {
        "action": action,
        "repository": {"owner": {"login": "acme"}, "name": "widget"},
        "pull_request": {
            "number": 7,
            "head": {"sha": "head1"},
            "base": {"sha": "base1"},
            "draft": False,
        },
    }
    if with_installation:
        p["installation"] = {"id": 99}
    return p


def test_run_review_uses_installation_token_when_app_creds_present(env, monkeypatch):
    base = FakeGH(app_id="123", private_key="-----BEGIN-----")
    monkeypatch.setattr(main_mod.GitHubClient, "from_env", classmethod(lambda cls: base))

    env["result"] = ReviewResult(comments=[], iterations=1, tool_calls=0, skipped_paths=[])
    env["decision"] = EscalationDecision(triggered=False, reasons=())

    main_mod._run_review(_payload())

    # Installation token was minted and a new client was built with it.
    assert base.installation_token_calls == [99]
    assert base.with_token_calls == ["ghs_inst_xyz"]
    # Both the base client and the installation-scoped client are closed.
    assert base.closed is True


def test_run_review_uses_pat_when_no_app_creds(env, monkeypatch):
    base = FakeGH()  # no app_id, no private_key
    monkeypatch.setattr(main_mod.GitHubClient, "from_env", classmethod(lambda cls: base))

    env["result"] = ReviewResult(comments=[], iterations=1, tool_calls=0, skipped_paths=[])
    env["decision"] = EscalationDecision(triggered=False, reasons=())

    main_mod._run_review(_payload())

    assert base.installation_token_calls == []
    assert base.with_token_calls == []
    assert base.closed is True


def test_run_review_posts_when_comments_present(env, monkeypatch):
    base = FakeGH(app_id="1", private_key="x")
    monkeypatch.setattr(main_mod.GitHubClient, "from_env", classmethod(lambda cls: base))

    env["result"] = ReviewResult(
        comments=[
            ReviewComment(
                path="x.py", line=1, severity="major", category="bug",
                quote="", body="oops",
            )
        ],
        iterations=2, tool_calls=1, skipped_paths=[],
    )
    env["decision"] = EscalationDecision(triggered=True, reasons=("sensitive path: auth/x",))

    main_mod._run_review(_payload())

    # post_review fires on whichever client the agent saw — base if no app
    # creds, installation-scoped otherwise. Either way, exactly one call.
    posted = base.post_review_calls or env["gh"].post_review_calls
    assert len(posted) == 1
    assert "Security pass ran on this diff." in posted[0]["body"]


def test_run_review_does_not_post_for_clean_diff(env, monkeypatch):
    base = FakeGH(app_id="1", private_key="x")
    monkeypatch.setattr(main_mod.GitHubClient, "from_env", classmethod(lambda cls: base))

    env["result"] = ReviewResult(comments=[], iterations=1, tool_calls=0, skipped_paths=[])
    env["decision"] = EscalationDecision(triggered=False, reasons=())

    main_mod._run_review(_payload())

    inst = env["gh"]
    assert base.post_review_calls == []
    assert inst.post_review_calls == []  # type: ignore[attr-defined]
