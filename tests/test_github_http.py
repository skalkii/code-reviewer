"""HTTP-mocked tests for app/github.py — no real network."""

from __future__ import annotations

import base64
import json

import httpx
import pytest
import respx

from app.github import GITHUB_API, GitHubClient, PRRef


@pytest.fixture
def gh():
    client = GitHubClient(token="test-token")
    yield client
    client.close()


@pytest.fixture
def pr():
    return PRRef(owner="acme", repo="widget", number=42)


@respx.mock
def test_get_pr_sets_head_and_base_sha(gh: GitHubClient, pr: PRRef):
    respx.get(f"{GITHUB_API}/repos/acme/widget/pulls/42").mock(
        return_value=httpx.Response(
            200,
            json={
                "title": "feat: add auth",
                "head": {"sha": "abc123"},
                "base": {"sha": "def456"},
                "user": {"login": "alice"},
                "body": "details",
            },
        )
    )
    data = gh.get_pr(pr)
    assert data["title"] == "feat: add auth"
    assert pr.head_sha == "abc123"
    assert pr.base_sha == "def456"


@respx.mock
def test_get_pr_diff_uses_diff_accept(gh: GitHubClient, pr: PRRef):
    route = respx.get(f"{GITHUB_API}/repos/acme/widget/pulls/42").mock(
        return_value=httpx.Response(200, text="diff --git a/x.py b/x.py\n")
    )
    diff = gh.get_pr_diff(pr)
    assert diff.startswith("diff --git")
    sent_accept = route.calls.last.request.headers["Accept"]
    assert sent_accept == "application/vnd.github.v3.diff"


@respx.mock
def test_get_file_decodes_base64(gh: GitHubClient):
    payload = "print('hello')\n"
    respx.get(f"{GITHUB_API}/repos/acme/widget/contents/x.py").mock(
        return_value=httpx.Response(
            200,
            json={
                "encoding": "base64",
                "content": base64.b64encode(payload.encode()).decode(),
                "path": "x.py",
            },
        )
    )
    out = gh.get_file("acme", "widget", "x.py", ref="abc123")
    assert out == payload


@respx.mock
def test_get_file_404_raises_filenotfound(gh: GitHubClient):
    respx.get(f"{GITHUB_API}/repos/acme/widget/contents/missing.py").mock(
        return_value=httpx.Response(404, json={"message": "Not Found"})
    )
    with pytest.raises(FileNotFoundError):
        gh.get_file("acme", "widget", "missing.py", ref="abc123")


@respx.mock
def test_get_file_directory_response_raises_isadirectory(gh: GitHubClient):
    respx.get(f"{GITHUB_API}/repos/acme/widget/contents/srcdir").mock(
        return_value=httpx.Response(200, json=[{"path": "srcdir/a", "type": "file"}])
    )
    with pytest.raises(IsADirectoryError):
        gh.get_file("acme", "widget", "srcdir", ref="abc123")


@respx.mock
def test_list_directory_returns_entries(gh: GitHubClient):
    respx.get(f"{GITHUB_API}/repos/acme/widget/contents/src").mock(
        return_value=httpx.Response(
            200,
            json=[
                {"path": "src/a.py", "type": "file", "size": 12},
                {"path": "src/b", "type": "dir"},
            ],
        )
    )
    entries = gh.list_directory("acme", "widget", "src", ref="abc123")
    assert entries == [
        {"path": "src/a.py", "type": "file", "size": 12},
        {"path": "src/b", "type": "dir", "size": 0},
    ]


@respx.mock
def test_list_directory_on_file_raises_notadirectory(gh: GitHubClient):
    respx.get(f"{GITHUB_API}/repos/acme/widget/contents/x.py").mock(
        return_value=httpx.Response(200, json={"path": "x.py", "type": "file"})
    )
    with pytest.raises(NotADirectoryError):
        gh.list_directory("acme", "widget", "x.py", ref="abc123")


@respx.mock
def test_search_code_returns_hits(gh: GitHubClient):
    respx.get(f"{GITHUB_API}/search/code").mock(
        return_value=httpx.Response(
            200,
            json={
                "items": [
                    {"path": "auth/login.py", "html_url": "http://x/a", "score": 9.1},
                    {"path": "auth/util.py", "html_url": "http://x/b", "score": 7.0},
                ]
            },
        )
    )
    out = gh.search_code("acme", "widget", "verify_signature")
    assert {h["path"] for h in out} == {"auth/login.py", "auth/util.py"}


@respx.mock
def test_post_review_uses_head_sha(gh: GitHubClient, pr: PRRef):
    pr.head_sha = "abc123"
    route = respx.post(f"{GITHUB_API}/repos/acme/widget/pulls/42/reviews").mock(
        return_value=httpx.Response(201, json={"id": 1, "html_url": "http://x/r"})
    )
    out = gh.post_review(
        pr,
        comments=[{"path": "x.py", "line": 1, "side": "RIGHT", "body": "hi"}],
        body="auto review",
    )
    assert out["id"] == 1
    payload = json.loads(route.calls.last.request.content)
    assert payload["commit_id"] == "abc123"
    assert payload["event"] == "COMMENT"
    assert payload["comments"][0]["path"] == "x.py"


@respx.mock
def test_post_review_lazy_fetches_pr_if_head_unknown(gh: GitHubClient, pr: PRRef):
    assert pr.head_sha is None
    respx.get(f"{GITHUB_API}/repos/acme/widget/pulls/42").mock(
        return_value=httpx.Response(
            200,
            json={
                "title": "x",
                "head": {"sha": "lazy-sha"},
                "base": {"sha": "base-sha"},
                "user": {"login": "u"},
            },
        )
    )
    route = respx.post(f"{GITHUB_API}/repos/acme/widget/pulls/42/reviews").mock(
        return_value=httpx.Response(201, json={"id": 5})
    )
    gh.post_review(pr, comments=[])
    payload = json.loads(route.calls.last.request.content)
    assert payload["commit_id"] == "lazy-sha"


@respx.mock
def test_installation_token_uses_app_jwt():
    pem = _generate_test_rsa_pem()
    client = GitHubClient(app_id="12345", private_key=pem)
    try:
        respx.post(f"{GITHUB_API}/app/installations/99/access_tokens").mock(
            return_value=httpx.Response(201, json={"token": "ghs_inst_token"})
        )
        tok = client.installation_token(99)
        assert tok == "ghs_inst_token"
    finally:
        client.close()


def test_installation_token_without_app_creds_raises():
    c = GitHubClient(token="just-a-pat")
    try:
        with pytest.raises(RuntimeError, match="App credentials missing"):
            c.installation_token(1)
    finally:
        c.close()


def _generate_test_rsa_pem() -> str:
    """Generate a throwaway RSA private key for JWT signing tests."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
