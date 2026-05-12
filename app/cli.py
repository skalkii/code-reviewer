"""CLI: run the review agent against any PR URL without webhook plumbing."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Sequence

from dotenv import load_dotenv

from app.agent import review_pr
from app.github import GitHubClient, parse_pr_url

SEVERITY_ORDER = {"blocker": 0, "major": 1, "minor": 2, "nit": 3}


def _setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s — %(message)s",
        datefmt="%H:%M:%S",
    )


def _print_findings(result) -> None:
    sorted_comments = sorted(
        result.comments, key=lambda c: (SEVERITY_ORDER.get(c.severity, 9), c.path, c.line)
    )
    print(f"\n=== Review: {len(sorted_comments)} comment(s) ===")
    print(f"iterations={result.iterations} tool_calls={result.tool_calls} "
          f"skipped_paths={len(result.skipped_paths)}\n")
    if not sorted_comments:
        print("(no issues found)")
        return
    for c in sorted_comments:
        print(f"[{c.severity}/{c.category}] {c.path}:{c.line}")
        if c.quote:
            print(f"    > {c.quote}")
        for line in c.body.splitlines():
            print(f"    {line}")
        print()


def main(argv: Sequence[str] | None = None) -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(prog="code-reviewer")
    parser.add_argument("--pr", required=True, help="GitHub PR URL")
    parser.add_argument(
        "--post",
        action="store_true",
        help="Post review back to GitHub (requires GITHUB_TOKEN with write access).",
    )
    parser.add_argument("--model", help="Override OPENROUTER_MODEL")
    parser.add_argument("--max-iterations", type=int, default=None)
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args(argv)

    _setup_logging(args.verbose)

    try:
        pr = parse_pr_url(args.pr)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    if not os.environ.get("OPENROUTER_API_KEY"):
        print("error: OPENROUTER_API_KEY not set (copy .env.example → .env)", file=sys.stderr)
        return 2

    with GitHubClient.from_env() as gh:
        result = review_pr(gh, pr, model=args.model, max_iterations=args.max_iterations)
        _print_findings(result)

        if args.post:
            if not result.comments:
                print("Nothing to post.")
                return 0
            gh_comments = [c.to_github_comment() for c in result.comments]
            review = gh.post_review(
                pr,
                gh_comments,
                body=f"Automated review — {len(gh_comments)} comment(s).",
            )
            print(f"\nPosted review: {review.get('html_url', review.get('id'))}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
