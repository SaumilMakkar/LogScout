import json
from pathlib import Path
from types import SimpleNamespace

from logscout.callgraph import build_call_graph
from logscout.coverage import analyze
from logscout.llm import build_prompt, review_risks
from logscout.parser import parse_repo

SAMPLE = Path(__file__).parent / "sample"


class FakeClient:
    def __init__(self):
        self.calls = 0
        self.messages = self

    def create(self, **kw):
        self.calls += 1
        data = {"needs_logging": True, "severity": "high", "why_it_can_fail": "timeout",
                "suggested_log_line": 'logger.exception("fetch failed: %s", url)',
                "insert_after_line": 9}
        block = SimpleNamespace(type="text", text=json.dumps(data))
        return SimpleNamespace(stop_reason="end_turn", content=[block])


def setup():
    files = parse_repo(SAMPLE)
    g = build_call_graph(files)
    gaps = [r for r in analyze(files, g) if r.coverage < 0.7]
    funcs = {fn.qualname: fn for pf in files for fn in pf.functions}
    return gaps, funcs, g


def test_prompt_contains_function_and_callers():
    gaps, funcs, g = setup()
    r = next(x for x in gaps if x.function.endswith("::fetch"))
    p = build_prompt(r, funcs, g)
    assert "requests.get" in p and "Caller: app.py::caller" in p


def test_review_and_cache(tmp_path):
    gaps, funcs, g = setup()
    c = FakeClient()
    cache = tmp_path / "cache.json"
    out = review_risks(gaps, funcs, g, client=c, cache_path=cache)
    assert len(out) == len(gaps) and out[0].needs_logging
    first = c.calls
    review_risks(gaps, funcs, g, client=c, cache_path=cache)
    assert c.calls == first  # second run fully served from cache
