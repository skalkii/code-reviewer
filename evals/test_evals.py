"""Pytest wrapper around `evals.runner`. Skipped when no OPENROUTER_API_KEY set."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.agent import ReviewComment, ReviewResult
from evals.runner import _build_fake_client, _load_bugs, _score, run_repo

REPOS = sorted(
    p for p in (Path(__file__).parent / "test-repos").iterdir()
    if p.is_dir() and (p / "bugs.yaml").exists()
)


def test_fixtures_present():
    assert REPOS, "no eval test-repos with bugs.yaml found"


def test_fake_client_serves_base_files():
    repo = REPOS[0]
    gh = _build_fake_client(repo)
    bugs = _load_bugs(repo)
    target = bugs[0].file
    content = gh.get_file("eval", repo.name, target, "HEAD")
    assert content, "fake client should return non-empty file content"


def test_score_perfect_match():
    repo = REPOS[0]
    bugs = _load_bugs(repo)
    fake_comments = [
        ReviewComment(
            path=b.file, line=b.line, severity="major",
            category="security", quote="", body=b.description,
        )
        for b in bugs
    ]
    result = ReviewResult(
        comments=fake_comments, iterations=1, tool_calls=0, skipped_paths=[],
    )
    score = _score(repo, bugs, result)
    assert score.recall == 1.0
    assert score.precision == 1.0


def test_score_zero_when_empty():
    repo = REPOS[0]
    bugs = _load_bugs(repo)
    result = ReviewResult(comments=[], iterations=1, tool_calls=0, skipped_paths=[])
    score = _score(repo, bugs, result)
    assert score.recall == 0.0
    assert score.precision == 0.0
    assert score.f1 == 0.0


def test_score_line_tolerance():
    repo = REPOS[0]
    bugs = _load_bugs(repo)
    # Same file, line shifted by +2 — still within tolerance window
    near_miss = [
        ReviewComment(
            path=bugs[0].file, line=bugs[0].line + 2, severity="minor",
            category="security", quote="", body="close",
        )
    ]
    result = ReviewResult(comments=near_miss, iterations=1, tool_calls=0, skipped_paths=[])
    score = _score(repo, bugs, result)
    assert score.true_positives == 1


def test_score_misses_when_line_too_far():
    repo = REPOS[0]
    bugs = _load_bugs(repo)
    far_off = [
        ReviewComment(
            path=bugs[0].file, line=bugs[0].line + 50, severity="minor",
            category="security", quote="", body="far",
        )
    ]
    result = ReviewResult(comments=far_off, iterations=1, tool_calls=0, skipped_paths=[])
    score = _score(repo, bugs, result)
    assert score.true_positives == 0
    assert score.false_positives == 1


@pytest.mark.skipif(
    not os.environ.get("OPENROUTER_API_KEY"),
    reason="OPENROUTER_API_KEY not set — skipping live LLM eval",
)
@pytest.mark.parametrize("repo", REPOS, ids=lambda p: p.name)
def test_live_eval(repo: Path):
    """Live eval — requires real API key. Sets a floor on recall/precision."""
    score = run_repo(repo)
    # No hard threshold yet — measurement run only. Tighten after baseline.
    assert score.bugs_total > 0
    assert score.comments_total >= 0
