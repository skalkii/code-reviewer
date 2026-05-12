"""Offline GitHub stand-in for evals. Same surface as `app.github.GitHubClient`.

Reads files from a local `base/` directory and returns a cached diff. Lets
`app.agent.review_pr` run end-to-end without hitting the network.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class FakeGitHubClient:
    base_dir: Path  # repo file tree at PR head
    diff_text: str
    pr_meta: dict[str, Any]

    def close(self) -> None:
        pass

    def __enter__(self) -> FakeGitHubClient:
        return self

    def __exit__(self, *exc: object) -> None:
        pass

    def get_pr(self, pr) -> dict[str, Any]:
        pr.head_sha = self.pr_meta.get("head", {}).get("sha", "HEAD")
        pr.base_sha = self.pr_meta.get("base", {}).get("sha", "BASE")
        return self.pr_meta

    def get_pr_diff(self, pr) -> str:
        return self.diff_text

    def get_pr_files(self, pr) -> list[dict[str, Any]]:
        return []

    def get_file(self, owner: str, repo: str, path: str, ref: str) -> str:
        full = self.base_dir / path
        if not full.exists():
            raise FileNotFoundError(path)
        if full.is_dir():
            raise IsADirectoryError(path)
        return full.read_text(encoding="utf-8", errors="replace")

    def list_directory(
        self, owner: str, repo: str, path: str, ref: str
    ) -> list[dict[str, Any]]:
        full = self.base_dir / path if path else self.base_dir
        if not full.exists():
            raise FileNotFoundError(path)
        if not full.is_dir():
            raise NotADirectoryError(path)
        out: list[dict[str, Any]] = []
        for entry in sorted(full.iterdir()):
            rel = entry.relative_to(self.base_dir).as_posix()
            out.append(
                {
                    "path": rel,
                    "type": "dir" if entry.is_dir() else "file",
                    "size": entry.stat().st_size if entry.is_file() else 0,
                }
            )
        return out

    def search_code(self, owner: str, repo: str, query: str, per_page: int = 20):
        """Naive grep over base_dir. Not API-faithful, but good enough for evals."""
        results: list[dict[str, Any]] = []
        pattern = re.compile(re.escape(query), re.IGNORECASE)
        for root, _, files in os.walk(self.base_dir):
            for name in files:
                p = Path(root) / name
                try:
                    text = p.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                if pattern.search(text):
                    rel = p.relative_to(self.base_dir).as_posix()
                    results.append({"path": rel, "url": f"file://{rel}", "score": 1.0})
                    if len(results) >= per_page:
                        return results
        return results

    def post_review(self, *args, **kwargs):
        raise RuntimeError("FakeGitHubClient does not post reviews")
