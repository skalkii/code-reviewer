"""GitHub REST API wrapper. All GitHub calls go through this module."""

from __future__ import annotations

import base64
import os
import re
import time
from dataclasses import dataclass
from typing import Any

import httpx
import jwt

GITHUB_API = "https://api.github.com"
PR_URL_RE = re.compile(
    r"^https?://github\.com/(?P<owner>[^/]+)/(?P<repo>[^/]+)/pull/(?P<number>\d+)"
)


@dataclass
class PRRef:
    owner: str
    repo: str
    number: int
    head_sha: str | None = None
    base_sha: str | None = None

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.repo}"


def parse_pr_url(url: str) -> PRRef:
    m = PR_URL_RE.match(url.strip())
    if not m:
        raise ValueError(f"not a GitHub PR URL: {url}")
    return PRRef(
        owner=m["owner"],
        repo=m["repo"],
        number=int(m["number"]),
    )


def _app_jwt(app_id: str, private_key: str) -> str:
    now = int(time.time())
    payload = {"iat": now - 60, "exp": now + 9 * 60, "iss": app_id}
    return jwt.encode(payload, private_key, algorithm="RS256")


class GitHubClient:
    """Thin GitHub REST client. Auth via PAT (CLI) or App installation token (webhook).

    For App auth: pass `app_id` and `private_key`; call `as_installation(id)` to get
    a per-install client with an installation token.
    """

    def __init__(
        self,
        token: str | None = None,
        app_id: str | None = None,
        private_key: str | None = None,
        timeout: float = 30.0,
    ):
        self._token = token
        self._app_id = app_id
        self._private_key = private_key
        self._client = httpx.Client(
            base_url=GITHUB_API,
            timeout=timeout,
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "code-reviewer/0.1",
            },
        )

    @classmethod
    def from_env(cls) -> GitHubClient:
        token = os.environ.get("GITHUB_TOKEN")
        app_id = os.environ.get("GITHUB_APP_ID")
        key_path = os.environ.get("GITHUB_APP_PRIVATE_KEY_PATH")
        private_key = None
        if key_path and os.path.exists(key_path):
            with open(key_path) as f:
                private_key = f.read()
        return cls(token=token, app_id=app_id, private_key=private_key)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> GitHubClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _auth_headers(self, accept: str | None = None) -> dict[str, str]:
        headers: dict[str, str] = {}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        elif self._app_id and self._private_key:
            headers["Authorization"] = f"Bearer {_app_jwt(self._app_id, self._private_key)}"
        if accept:
            headers["Accept"] = accept
        return headers

    def installation_token(self, installation_id: int) -> str:
        """Exchange the App JWT for an installation token (webhook path)."""
        if not (self._app_id and self._private_key):
            raise RuntimeError("App credentials missing — cannot mint installation token")
        resp = self._client.post(
            f"/app/installations/{installation_id}/access_tokens",
            headers=self._auth_headers(),
        )
        resp.raise_for_status()
        return resp.json()["token"]

    def with_token(self, token: str) -> GitHubClient:
        return GitHubClient(token=token)

    # ----- PR fetches -----

    def get_pr(self, pr: PRRef) -> dict[str, Any]:
        resp = self._client.get(
            f"/repos/{pr.slug}/pulls/{pr.number}",
            headers=self._auth_headers(),
        )
        resp.raise_for_status()
        data = resp.json()
        pr.head_sha = data["head"]["sha"]
        pr.base_sha = data["base"]["sha"]
        return data

    def get_pr_diff(self, pr: PRRef) -> str:
        resp = self._client.get(
            f"/repos/{pr.slug}/pulls/{pr.number}",
            headers=self._auth_headers(accept="application/vnd.github.v3.diff"),
        )
        resp.raise_for_status()
        return resp.text

    def get_pr_files(self, pr: PRRef) -> list[dict[str, Any]]:
        files: list[dict[str, Any]] = []
        page = 1
        while True:
            resp = self._client.get(
                f"/repos/{pr.slug}/pulls/{pr.number}/files",
                params={"per_page": 100, "page": page},
                headers=self._auth_headers(),
            )
            resp.raise_for_status()
            batch = resp.json()
            files.extend(batch)
            if len(batch) < 100:
                break
            page += 1
        return files

    # ----- Repo content -----

    def get_file(self, owner: str, repo: str, path: str, ref: str) -> str:
        resp = self._client.get(
            f"/repos/{owner}/{repo}/contents/{path}",
            params={"ref": ref},
            headers=self._auth_headers(),
        )
        if resp.status_code == 404:
            raise FileNotFoundError(f"{owner}/{repo}:{ref} → {path}")
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, list):
            raise IsADirectoryError(f"{path} is a directory")
        if data.get("encoding") != "base64":
            raise ValueError(f"unexpected encoding: {data.get('encoding')}")
        return base64.b64decode(data["content"]).decode("utf-8", errors="replace")

    def list_directory(
        self, owner: str, repo: str, path: str, ref: str
    ) -> list[dict[str, Any]]:
        resp = self._client.get(
            f"/repos/{owner}/{repo}/contents/{path or ''}",
            params={"ref": ref},
            headers=self._auth_headers(),
        )
        if resp.status_code == 404:
            raise FileNotFoundError(f"{owner}/{repo}:{ref} → {path}")
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, list):
            raise NotADirectoryError(f"{path} is a file")
        return [
            {"path": item["path"], "type": item["type"], "size": item.get("size", 0)}
            for item in data
        ]

    def search_code(
        self, owner: str, repo: str, query: str, per_page: int = 20
    ) -> list[dict[str, Any]]:
        q = f"{query} repo:{owner}/{repo}"
        resp = self._client.get(
            "/search/code",
            params={"q": q, "per_page": per_page},
            headers=self._auth_headers(),
        )
        resp.raise_for_status()
        items = resp.json().get("items", [])
        return [
            {"path": it["path"], "url": it["html_url"], "score": it.get("score")}
            for it in items
        ]

    # ----- Review posting -----

    def post_review(
        self,
        pr: PRRef,
        comments: list[dict[str, Any]],
        body: str = "",
        event: str = "COMMENT",
    ) -> dict[str, Any]:
        """Create a PR review with inline comments.

        Each comment: {"path": str, "line": int, "body": str, "side": "RIGHT"}.
        """
        if pr.head_sha is None:
            self.get_pr(pr)
        payload = {
            "commit_id": pr.head_sha,
            "body": body,
            "event": event,
            "comments": comments,
        }
        resp = self._client.post(
            f"/repos/{pr.slug}/pulls/{pr.number}/reviews",
            json=payload,
            headers=self._auth_headers(),
        )
        resp.raise_for_status()
        return resp.json()
