"""Webhook signature verification + event-dispatch tests."""

from __future__ import annotations

import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient

import app.main as main_mod


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "shhh")
    # Capture background dispatches so we can assert behavior without running them.
    calls: list[dict] = []

    def fake_run_review(payload: dict) -> None:
        calls.append(payload)

    monkeypatch.setattr(main_mod, "_run_review", fake_run_review)
    tc = TestClient(main_mod.app)
    tc.background_calls = calls  # type: ignore[attr-defined]
    return tc


def _sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _pr_payload(action: str = "opened", *, draft: bool = False) -> dict:
    return {
        "action": action,
        "repository": {"owner": {"login": "acme"}, "name": "widget"},
        "pull_request": {
            "number": 7,
            "head": {"sha": "head1"},
            "base": {"sha": "base1"},
            "draft": draft,
        },
        "installation": {"id": 99},
    }


def test_health(client: TestClient):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_webhook_valid_signature_queues_review(client: TestClient):
    body = json.dumps(_pr_payload("opened")).encode()
    r = client.post(
        "/webhook",
        content=body,
        headers={
            "X-GitHub-Event": "pull_request",
            "X-Hub-Signature-256": _sign("shhh", body),
            "Content-Type": "application/json",
        },
    )
    assert r.status_code == 200
    assert r.json() == {"status": "queued"}
    # FastAPI runs background tasks after the response in the TestClient.
    assert len(client.background_calls) == 1
    assert client.background_calls[0]["action"] == "opened"


def test_webhook_bad_signature_rejected(client: TestClient):
    body = json.dumps(_pr_payload("opened")).encode()
    r = client.post(
        "/webhook",
        content=body,
        headers={
            "X-GitHub-Event": "pull_request",
            "X-Hub-Signature-256": "sha256=" + "0" * 64,
            "Content-Type": "application/json",
        },
    )
    assert r.status_code == 401
    assert client.background_calls == []


def test_webhook_missing_signature_rejected_when_secret_set(client: TestClient):
    body = json.dumps(_pr_payload("opened")).encode()
    r = client.post(
        "/webhook",
        content=body,
        headers={"X-GitHub-Event": "pull_request", "Content-Type": "application/json"},
    )
    assert r.status_code == 401


def test_webhook_unknown_event_is_ignored_not_rejected(client: TestClient):
    body = json.dumps({"zen": "ping"}).encode()
    r = client.post(
        "/webhook",
        content=body,
        headers={
            "X-GitHub-Event": "ping",
            "X-Hub-Signature-256": _sign("shhh", body),
            "Content-Type": "application/json",
        },
    )
    assert r.status_code == 200
    assert r.json()["status"] == "ignored"
    assert "event=ping" in r.json()["reason"]
    assert client.background_calls == []


def test_webhook_draft_pr_is_skipped(client: TestClient):
    body = json.dumps(_pr_payload("opened", draft=True)).encode()
    r = client.post(
        "/webhook",
        content=body,
        headers={
            "X-GitHub-Event": "pull_request",
            "X-Hub-Signature-256": _sign("shhh", body),
            "Content-Type": "application/json",
        },
    )
    assert r.status_code == 200
    assert r.json()["reason"] == "draft"
    assert client.background_calls == []


@pytest.mark.parametrize("action", ["closed", "labeled", "edited", "review_requested"])
def test_webhook_uninteresting_actions_skipped(client: TestClient, action: str):
    body = json.dumps(_pr_payload(action)).encode()
    r = client.post(
        "/webhook",
        content=body,
        headers={
            "X-GitHub-Event": "pull_request",
            "X-Hub-Signature-256": _sign("shhh", body),
            "Content-Type": "application/json",
        },
    )
    assert r.status_code == 200
    assert r.json()["status"] == "ignored"
    assert f"action={action}" in r.json()["reason"]
    assert client.background_calls == []


@pytest.mark.parametrize("action", ["opened", "reopened", "synchronize", "ready_for_review"])
def test_webhook_interesting_actions_dispatch(client: TestClient, action: str):
    body = json.dumps(_pr_payload(action)).encode()
    r = client.post(
        "/webhook",
        content=body,
        headers={
            "X-GitHub-Event": "pull_request",
            "X-Hub-Signature-256": _sign("shhh", body),
            "Content-Type": "application/json",
        },
    )
    assert r.status_code == 200
    assert r.json()["status"] == "queued"
    assert client.background_calls[-1]["action"] == action
