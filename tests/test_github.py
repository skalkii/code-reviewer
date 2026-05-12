import pytest

from app.github import parse_pr_url


def test_parse_pr_url_basic():
    pr = parse_pr_url("https://github.com/anthropics/claude-code/pull/1234")
    assert pr.owner == "anthropics"
    assert pr.repo == "claude-code"
    assert pr.number == 1234
    assert pr.slug == "anthropics/claude-code"


def test_parse_pr_url_trailing_slash_and_anchor():
    pr = parse_pr_url("https://github.com/foo/bar/pull/9/files#diff-abc")
    assert pr.owner == "foo"
    assert pr.repo == "bar"
    assert pr.number == 9


def test_parse_pr_url_http_scheme():
    pr = parse_pr_url("http://github.com/foo/bar/pull/1")
    assert pr.number == 1


def test_parse_pr_url_whitespace_tolerated():
    pr = parse_pr_url("  https://github.com/foo/bar/pull/2  ")
    assert pr.number == 2


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/foo/bar",
        "https://github.com/foo/bar/issues/3",
        "https://gitlab.com/foo/bar/pull/3",
        "not a url",
        "",
    ],
)
def test_parse_pr_url_rejects_bad(url: str):
    with pytest.raises(ValueError):
        parse_pr_url(url)
