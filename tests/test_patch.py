import ast

from logscout.callgraph import build_call_graph
from logscout.coverage import analyze
from logscout.parser import parse_repo
from logscout.patch import build_patches, valid_suggestion
from logscout.pipeline import collect_gaps

SRC = '''import json


def parse(s):
    try:
        return json.loads(s)
    except ValueError:
        pass


def check(x):
    if x < 0:
        raise ValueError("neg")
    return x
'''


def run(tmp_path, sugg=None):
    (tmp_path / "m.py").write_text(SRC, encoding="utf-8")
    gaps, files, g, base, _ = collect_gaps(tmp_path)
    funcs = {fn.qualname: fn for pf in files for fn in pf.functions}
    items = [(r, sugg if r.kind == "swallowed-exception" else None) for r in gaps]
    return build_patches(items, files, base), base


def test_patch_handler_raise_and_logger_header(tmp_path):
    res, _ = run(tmp_path)
    new = res.new_text["m.py"]
    ast.parse(new)
    assert "import logging" in new and "logger = logging.getLogger(__name__)" in new
    assert 'logger.exception("parse: caught ValueError")' in new
    assert 'logger.error("check: raising ValueError")' in new
    assert "pass" not in new
    assert any("parse-call" in m for m in res.manual)  # json.loads is not auto-patched


def test_patched_code_has_no_handler_gaps(tmp_path):
    res, base = run(tmp_path)
    (base / "m.py").write_text(res.new_text["m.py"], encoding="utf-8")
    files = parse_repo(base)
    left = [r for r in analyze(files, build_call_graph(files)) if r.coverage < 0.7]
    assert not [r for r in left if r.kind in {"swallowed-exception", "raise-no-log"}]


def test_llm_suggestion_validation():
    known = {"s", "e"}
    assert valid_suggestion('logger.exception("bad %s", s)', known, "logger")
    assert valid_suggestion('logger.exception("bad %s", secret_var)', known, "logger") is None
    assert valid_suggestion("x = 1", known, "logger") is None
    assert valid_suggestion("except X:\n    logger.error('a')", known, "logger") is None


def test_llm_suggestion_used_when_valid(tmp_path):
    res, _ = run(tmp_path, sugg='logger.exception("bad json: %s", s)')
    assert 'logger.exception("bad json: %s", s)' in res.new_text["m.py"]
