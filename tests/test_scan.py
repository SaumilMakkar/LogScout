from pathlib import Path

from logscout.callgraph import build_call_graph
from logscout.coverage import analyze
from logscout.parser import parse_repo

SAMPLE = Path(__file__).parent / "sample"


def run():
    files = parse_repo(SAMPLE)
    return analyze(files, build_call_graph(files))


def by_fn(name):
    return [r for r in run() if r.function.endswith("::" + name)]


def test_call_graph():
    g = build_call_graph(parse_repo(SAMPLE))
    assert g.has_edge("app.py::caller", "app.py::fetch")


def test_swallowed_exception_flagged():
    assert "swallowed-exception" in {r.kind for r in by_fn("parse")}


def test_network_call_covered_by_caller():
    r = [x for x in by_fn("fetch") if x.kind == "network-call"][0]
    assert r.coverage == 0.4 and "caller" in r.covered_by


def test_logged_handler_is_fully_covered():
    risks = by_fn("good")
    assert risks and all(r.coverage == 1.0 for r in risks if r.kind == "network-call")
    assert not any(r.kind in {"raise-no-log", "except-no-log"} for r in risks)


def test_distant_log_gives_only_partial_coverage(tmp_path):
    (tmp_path / "m.py").write_text(
        "import logging, requests\nlogger = logging.getLogger(__name__)\n\n"
        "def f(u):\n    logger.info('start')\n" + "    x = 1\n" * 20 +
        "    return requests.get(u)\n", encoding="utf-8")
    files = parse_repo(tmp_path)
    r = [x for x in analyze(files, build_call_graph(files)) if x.kind == "network-call"][0]
    assert r.coverage == 0.5
