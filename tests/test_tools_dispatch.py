"""Direct tests for tools/registry.py: error paths and truncation."""

from __future__ import annotations

import json
from dataclasses import dataclass

from tools.registry import (
    MAX_FILE_BYTES,
    MAX_LIST_ENTRIES,
    ToolContext,
    dispatch_tool,
)


@dataclass
class _FakeGH:
    files: dict[str, str] | None = None
    raise_on_search: bool = False
    raise_on_read: type[Exception] | None = None
    raise_on_list: type[Exception] | None = None
    dir_entries: list[dict] | None = None

    def get_file(self, owner, repo, path, ref):
        if self.raise_on_read:
            raise self.raise_on_read(path)
        return (self.files or {})[path]

    def list_directory(self, owner, repo, path, ref):
        if self.raise_on_list:
            raise self.raise_on_list(path)
        return self.dir_entries or []

    def search_code(self, owner, repo, query, per_page=20):
        if self.raise_on_search:
            raise RuntimeError("upstream 502")
        return [{"path": "x.py", "url": "", "score": 1.0}]


def _ctx(gh):
    return ToolContext(gh=gh, owner="o", repo="r", ref="HEAD")


def test_read_file_returns_content():
    gh = _FakeGH(files={"a.py": "hello"})
    out = json.loads(dispatch_tool("read_file", json.dumps({"path": "a.py"}), _ctx(gh)))
    assert out["content"] == "hello"
    assert out["truncated"] is False


def test_read_file_truncates_huge_content():
    big = "x" * (MAX_FILE_BYTES + 1000)
    gh = _FakeGH(files={"big.py": big})
    out = json.loads(dispatch_tool("read_file", json.dumps({"path": "big.py"}), _ctx(gh)))
    assert out["truncated"] is True
    assert out["shown_bytes"] == MAX_FILE_BYTES
    assert out["total_bytes"] == len(big)
    assert len(out["content"]) == MAX_FILE_BYTES


def test_read_file_reports_not_found():
    gh = _FakeGH(raise_on_read=FileNotFoundError)
    out = json.loads(dispatch_tool("read_file", json.dumps({"path": "nope"}), _ctx(gh)))
    assert out["error"] == "file not found"
    assert out["path"] == "nope"


def test_read_file_reports_directory():
    gh = _FakeGH(raise_on_read=IsADirectoryError)
    out = json.loads(dispatch_tool("read_file", json.dumps({"path": "src"}), _ctx(gh)))
    assert out["error"] == "path is a directory"


def test_list_directory_caps_entries():
    big_listing = [{"path": f"f{i}", "type": "file", "size": 1} for i in range(500)]
    gh = _FakeGH(dir_entries=big_listing)
    out = json.loads(dispatch_tool("list_directory", json.dumps({"path": ""}), _ctx(gh)))
    assert len(out["entries"]) == MAX_LIST_ENTRIES


def test_list_directory_reports_not_found():
    gh = _FakeGH(raise_on_list=FileNotFoundError)
    out = json.loads(dispatch_tool("list_directory", json.dumps({"path": "x"}), _ctx(gh)))
    assert out["error"] == "not found"


def test_list_directory_reports_not_a_directory():
    gh = _FakeGH(raise_on_list=NotADirectoryError)
    out = json.loads(dispatch_tool("list_directory", json.dumps({"path": "x.py"}), _ctx(gh)))
    assert out["error"] == "not a directory"


def test_search_repo_recovers_from_upstream_error():
    gh = _FakeGH(raise_on_search=True)
    out = json.loads(dispatch_tool("search_repo", json.dumps({"query": "x"}), _ctx(gh)))
    assert "upstream 502" in out["error"]


def test_dispatch_unknown_tool_name():
    out = json.loads(dispatch_tool("nope_not_a_tool", "{}", _ctx(_FakeGH())))
    assert out["error"].startswith("unknown tool")


def test_dispatch_bad_json_arguments():
    out = json.loads(dispatch_tool("read_file", "{not json", _ctx(_FakeGH())))
    assert "invalid JSON arguments" in out["error"]


def test_dispatch_empty_arguments_defaults_to_empty_dict():
    """list_directory tolerates no args (defaults path to '')."""
    gh = _FakeGH(dir_entries=[{"path": "a", "type": "file", "size": 0}])
    out = json.loads(dispatch_tool("list_directory", "", _ctx(gh)))
    assert out["path"] == ""
    assert len(out["entries"]) == 1


def test_dispatch_crash_inside_tool_is_caught(monkeypatch):
    """An exception inside the impl is reported as 'tool crashed:' to the model."""
    class BoomGH(_FakeGH):
        def get_file(self, *a, **k):
            raise RuntimeError("kaboom")

    out = json.loads(dispatch_tool("read_file", json.dumps({"path": "x"}), _ctx(BoomGH())))
    assert "tool crashed" in out["error"]
    assert "kaboom" in out["error"]
