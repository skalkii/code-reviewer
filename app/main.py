"""FastAPI webhook server. Receives GitHub `pull_request` events, runs the agent."""

from __future__ import annotations

import hashlib
import hmac
import logging
import os

from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request

from app.escalation import review_pr_with_escalation
from app.github import GitHubClient, PRRef

load_dotenv()
logging.basicConfig(level=logging.INFO)
log = logging.getLogger("webhook")

app = FastAPI(title="code-reviewer")

ACTIONS_TO_REVIEW = {"opened", "reopened", "synchronize", "ready_for_review"}


def _verify_signature(body: bytes, header: str | None) -> None:
    secret = os.environ.get("GITHUB_WEBHOOK_SECRET")
    if not secret:
        return
    if not header or not header.startswith("sha256="):
        raise HTTPException(status_code=401, detail="missing signature")
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(f"sha256={expected}", header):
        raise HTTPException(status_code=401, detail="bad signature")


def _run_review(payload: dict) -> None:
    pr_data = payload["pull_request"]
    installation_id = payload.get("installation", {}).get("id")

    base = GitHubClient.from_env()
    if installation_id and base._app_id and base._private_key:
        token = base.installation_token(installation_id)
        gh = base.with_token(token)
    else:
        gh = base

    pr = PRRef(
        owner=payload["repository"]["owner"]["login"],
        repo=payload["repository"]["name"],
        number=pr_data["number"],
        head_sha=pr_data["head"]["sha"],
        base_sha=pr_data["base"]["sha"],
    )
    try:
        result, decision = review_pr_with_escalation(gh, pr)
        log.info(
            "review done pr=%s/%s#%d comments=%d iters=%d security_pass=%s",
            pr.owner, pr.repo, pr.number,
            len(result.comments), result.iterations,
            "yes" if decision.triggered else "no",
        )
        if result.comments:
            gh_comments = [c.to_github_comment() for c in result.comments]
            body = f"Automated review — {len(gh_comments)} comment(s)."
            if decision.triggered:
                body += " Security pass ran on this diff."
            gh.post_review(pr, gh_comments, body=body)
    finally:
        gh.close()
        if gh is not base:
            base.close()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/webhook")
async def webhook(
    request: Request,
    background: BackgroundTasks,
    x_github_event: str | None = Header(default=None),
    x_hub_signature_256: str | None = Header(default=None),
) -> dict[str, str]:
    body = await request.body()
    _verify_signature(body, x_hub_signature_256)
    payload = await request.json()

    if x_github_event != "pull_request":
        return {"status": "ignored", "reason": f"event={x_github_event}"}
    if payload.get("action") not in ACTIONS_TO_REVIEW:
        return {"status": "ignored", "reason": f"action={payload.get('action')}"}
    if payload["pull_request"].get("draft"):
        return {"status": "ignored", "reason": "draft"}

    background.add_task(_run_review, payload)
    return {"status": "queued"}
