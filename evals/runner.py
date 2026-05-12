"""Eval runner: feed each test-repo to the agent, score precision/recall vs bugs.yaml."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path

import yaml
from dotenv import load_dotenv

from app.agent import ReviewResult, review_pr
from app.github import PRRef
from evals.fake_github import FakeGitHubClient

log = logging.getLogger("evals")

LINE_TOLERANCE = 2


@dataclass
class Bug:
    file: str
    line: int
    category: str
    description: str


@dataclass
class EvalScore:
    name: str
    bugs_total: int
    bugs_found: int
    comments_total: int
    true_positives: int
    false_positives: int
    iterations: int
    tool_calls: int
    per_category: dict[str, dict[str, int]]
    found_descriptions: list[str]
    missed_descriptions: list[str]

    @property
    def precision(self) -> float:
        denom = self.true_positives + self.false_positives
        return self.true_positives / denom if denom else 0.0

    @property
    def recall(self) -> float:
        return self.bugs_found / self.bugs_total if self.bugs_total else 0.0

    @property
    def f1(self) -> float:
        p, r = self.precision, self.recall
        return 2 * p * r / (p + r) if (p + r) else 0.0


def _load_bugs(repo_dir: Path) -> list[Bug]:
    raw = yaml.safe_load((repo_dir / "bugs.yaml").read_text())
    return [Bug(**b) for b in raw]


def _build_fake_client(repo_dir: Path) -> FakeGitHubClient:
    diff_text = (repo_dir / "diff.patch").read_text()
    pr_meta = {
        "title": f"eval: {repo_dir.name}",
        "body": "synthetic PR for evaluation",
        "user": {"login": "eval-bot"},
        "head": {"sha": "HEAD"},
        "base": {"sha": "BASE"},
    }
    return FakeGitHubClient(base_dir=repo_dir / "base", diff_text=diff_text, pr_meta=pr_meta)


def _score(repo_dir: Path, bugs: list[Bug], result: ReviewResult) -> EvalScore:
    found: set[int] = set()
    tps: list[int] = []
    fps: list[int] = []

    for ci, comment in enumerate(result.comments):
        matched = False
        for bi, bug in enumerate(bugs):
            if bi in found:
                continue
            if comment.path == bug.file and abs(comment.line - bug.line) <= LINE_TOLERANCE:
                found.add(bi)
                tps.append(ci)
                matched = True
                break
        if not matched:
            fps.append(ci)

    per_cat: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "found": 0})
    for bi, bug in enumerate(bugs):
        per_cat[bug.category]["total"] += 1
        if bi in found:
            per_cat[bug.category]["found"] += 1

    return EvalScore(
        name=repo_dir.name,
        bugs_total=len(bugs),
        bugs_found=len(found),
        comments_total=len(result.comments),
        true_positives=len(tps),
        false_positives=len(fps),
        iterations=result.iterations,
        tool_calls=result.tool_calls,
        per_category=dict(per_cat),
        found_descriptions=[bugs[bi].description for bi in sorted(found)],
        missed_descriptions=[
            bugs[bi].description for bi in range(len(bugs)) if bi not in found
        ],
    )


def run_repo(repo_dir: Path, *, model: str | None = None) -> EvalScore:
    bugs = _load_bugs(repo_dir)
    gh = _build_fake_client(repo_dir)
    pr = PRRef(owner="eval", repo=repo_dir.name, number=1)
    log.info("evaluating %s (%d planted bugs)", repo_dir.name, len(bugs))
    result = review_pr(gh, pr, model=model)  # type: ignore[arg-type]
    score = _score(repo_dir, bugs, result)
    log.info(
        "%s recall=%.2f precision=%.2f f1=%.2f comments=%d",
        score.name, score.recall, score.precision, score.f1, score.comments_total,
    )
    return score


def aggregate_categories(scores: list[EvalScore]) -> dict[str, dict[str, int]]:
    agg: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "found": 0})
    for s in scores:
        for cat, counts in s.per_category.items():
            agg[cat]["total"] += counts["total"]
            agg[cat]["found"] += counts["found"]
    return dict(agg)


def render_results_md(scores: list[EvalScore]) -> str:
    lines: list[str] = []
    lines.append("# Eval results\n")
    lines.append("Matching policy: file + new-line (±2 line tolerance).\n")
    lines.append("## Per-repo\n")
    lines.append(
        "| Repo | Bugs | Found | Comments | TP | FP | "
        "Precision | Recall | F1 | Iters | Tools |"
    )
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for s in scores:
        lines.append(
            f"| {s.name} | {s.bugs_total} | {s.bugs_found} | {s.comments_total} | "
            f"{s.true_positives} | {s.false_positives} | "
            f"{s.precision:.2f} | {s.recall:.2f} | {s.f1:.2f} | "
            f"{s.iterations} | {s.tool_calls} |"
        )
    agg = aggregate_categories(scores)
    if agg:
        lines.append("\n## By category\n")
        lines.append("| Category | Total bugs | Found | Recall |")
        lines.append("|---|---:|---:|---:|")
        for cat, c in sorted(agg.items()):
            r = c["found"] / c["total"] if c["total"] else 0
            lines.append(f"| {cat} | {c['total']} | {c['found']} | {r:.2f} |")
    for s in scores:
        if s.missed_descriptions:
            lines.append(f"\n### Missed in `{s.name}`\n")
            for m in s.missed_descriptions:
                lines.append(f"- {m}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(prog="evals.runner")
    parser.add_argument(
        "--repos-dir",
        default=str(Path(__file__).parent / "test-repos"),
        help="Directory containing eval test repos",
    )
    parser.add_argument("--repo", help="Run only this repo (folder name)")
    parser.add_argument("--model", help="Override OPENROUTER_MODEL")
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of markdown table")
    parser.add_argument("--write-results", action="store_true",
                        help="Also write evals/RESULTS.md")
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s — %(message)s",
        datefmt="%H:%M:%S",
    )

    if not os.environ.get("OPENROUTER_API_KEY"):
        print("OPENROUTER_API_KEY not set; cannot run live evals", file=sys.stderr)
        return 2

    repos_root = Path(args.repos_dir)
    if not repos_root.exists():
        print(f"no eval repos at {repos_root}", file=sys.stderr)
        return 2

    repos = sorted(p for p in repos_root.iterdir() if p.is_dir() and (p / "bugs.yaml").exists())
    if args.repo:
        repos = [p for p in repos if p.name == args.repo]
    if not repos:
        print("no eval repos to run", file=sys.stderr)
        return 2

    scores = [run_repo(p, model=args.model) for p in repos]

    if args.json:
        print(json.dumps([asdict(s) for s in scores], indent=2))
    else:
        print(render_results_md(scores))

    if args.write_results:
        out = Path(__file__).parent / "RESULTS.md"
        out.write_text(render_results_md(scores))
        print(f"wrote {out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
