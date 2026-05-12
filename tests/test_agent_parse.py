from app.agent import _extract_json, _parse_comments


def test_extract_json_raw_object():
    assert _extract_json('{"comments": []}') == {"comments": []}


def test_extract_json_fenced():
    text = "Here is the output:\n```json\n{\"comments\": [{\"path\":\"a.py\",\"line\":1}]}\n```\n"
    obj = _extract_json(text)
    assert obj == {"comments": [{"path": "a.py", "line": 1}]}


def test_extract_json_embedded_braces():
    text = "Preamble. {\"comments\":[]}. Trailing."
    obj = _extract_json(text)
    assert obj == {"comments": []}


def test_extract_json_garbage_returns_none():
    assert _extract_json("no json here") is None
    assert _extract_json("") is None


def test_parse_comments_happy():
    text = """{
      "comments": [
        {"path":"app/x.py","line":10,"severity":"major","category":"bug",
         "quote":"return x","body":"Returns before flush; data lost."}
      ]
    }"""
    out = _parse_comments(text)
    assert len(out) == 1
    c = out[0]
    assert c.path == "app/x.py"
    assert c.line == 10
    assert c.severity == "major"
    assert c.category == "bug"


def test_parse_comments_drops_malformed_entries():
    text = """{
      "comments": [
        {"path":"a.py","line":"not-an-int"},
        {"path":"b.py","line":3,"body":"ok"}
      ]
    }"""
    out = _parse_comments(text)
    assert len(out) == 1
    assert out[0].path == "b.py"


def test_parse_comments_empty_on_garbage():
    assert _parse_comments("just prose, no json") == []
    assert _parse_comments("") == []


def test_review_comment_to_github_shape():
    from app.agent import ReviewComment
    c = ReviewComment(
        path="app/x.py", line=12, severity="blocker",
        category="security", quote="eval(req.body)", body="Arbitrary code exec.",
    )
    gh = c.to_github_comment()
    assert gh["path"] == "app/x.py"
    assert gh["line"] == 12
    assert gh["side"] == "RIGHT"
    assert "[blocker/security]" in gh["body"]
    assert "Arbitrary code exec" in gh["body"]
