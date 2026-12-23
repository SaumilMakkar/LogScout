from logscout.github import build_review, diff_right_lines
from logscout.risks import RiskPoint

PATCH = "@@ -1,3 +1,4 @@\n a\n-b\n+b2\n+c\n d\n@@ -10,2 +11,2 @@\n x\n+y\n"


def test_diff_lines():
    assert diff_right_lines(PATCH) == {1, 2, 3, 4, 11, 12}
    assert diff_right_lines(None) == set()


def test_build_review_splits_inline_and_rest():
    a = RiskPoint("network-call", "f.py::f", "f.py", 3, "`requests.get(...)`", "high")
    b = RiskPoint("file-io", "f.py::g", "f.py", 99, "`open(...)`", "medium")
    rv = build_review([a, b], {"f.py": diff_right_lines(PATCH)})
    assert [c["line"] for c in rv["comments"]] == [3]
    assert "f.py:99" in rv["body"] and rv["event"] == "COMMENT"


def test_drop_existing_comments():
    from logscout.github import drop_existing
    p = {"comments": [{"path": "a.py", "line": 3}, {"path": "a.py", "line": 9}]}
    assert drop_existing(p, {("a.py", 3)})["comments"] == [{"path": "a.py", "line": 9}]
