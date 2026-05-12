"""Strip lockfiles, generated, vendored paths before sending diff to the agent."""

from __future__ import annotations

import fnmatch
import re

from unidiff import PatchSet

SKIP_FILENAMES = {
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "npm-shrinkwrap.json",
    "Cargo.lock",
    "Pipfile.lock",
    "poetry.lock",
    "uv.lock",
    "Gemfile.lock",
    "composer.lock",
    "go.sum",
    "mix.lock",
}

SKIP_DIR_PREFIXES = (
    "node_modules/",
    "vendor/",
    "third_party/",
    "third-party/",
    "dist/",
    "build/",
    "out/",
    ".next/",
    ".nuxt/",
    ".svelte-kit/",
    "target/",
    "bin/",
    "obj/",
    "__pycache__/",
    ".venv/",
    "venv/",
    ".tox/",
    "site-packages/",
    "coverage/",
    "htmlcov/",
)

SKIP_GLOBS = (
    "*.min.js",
    "*.min.css",
    "*.bundle.js",
    "*.bundle.css",
    "*.map",
    "*.snap",
    "*.pb.go",
    "*_pb2.py",
    "*_pb2.pyi",
    "*_pb.dart",
    "*.pyc",
    "*.so",
    "*.dylib",
    "*.dll",
    "*.class",
    "*.jar",
    "*.png",
    "*.jpg",
    "*.jpeg",
    "*.gif",
    "*.webp",
    "*.ico",
    "*.svg",
    "*.pdf",
    "*.zip",
    "*.tar",
    "*.gz",
)

GENERATED_HEADER_RE = re.compile(
    r"@?generated|do not edit|automatically generated", re.IGNORECASE
)


def should_skip(path: str) -> bool:
    """True when this path is lockfile/generated/vendored and not worth reviewing."""
    if not path:
        return True
    name = path.rsplit("/", 1)[-1]
    if name in SKIP_FILENAMES:
        return True
    for prefix in SKIP_DIR_PREFIXES:
        if path.startswith(prefix) or f"/{prefix}" in f"/{path}":
            return True
    return any(fnmatch.fnmatch(name, pattern) for pattern in SKIP_GLOBS)


def looks_generated(content: str, head_lines: int = 5) -> bool:
    """Detect `@generated` / `DO NOT EDIT` markers in the first few lines."""
    head = "\n".join(content.splitlines()[:head_lines])
    return bool(GENERATED_HEADER_RE.search(head))


def filter_diff(diff_text: str) -> tuple[str, list[str]]:
    """Return (filtered_unified_diff, skipped_paths)."""
    patch = PatchSet(diff_text)
    kept: list[str] = []
    skipped: list[str] = []
    for pf in patch:
        path = pf.target_file
        if path.startswith("b/"):
            path = path[2:]
        elif path == "/dev/null":
            path = pf.source_file[2:] if pf.source_file.startswith("a/") else pf.source_file
        if should_skip(path):
            skipped.append(path)
            continue
        kept.append(str(pf))
    return "\n".join(kept), skipped


def changed_paths(diff_text: str) -> list[str]:
    """Paths in diff after filtering."""
    patch = PatchSet(diff_text)
    out: list[str] = []
    for pf in patch:
        path = pf.target_file
        if path.startswith("b/"):
            path = path[2:]
        if should_skip(path):
            continue
        out.append(path)
    return out
