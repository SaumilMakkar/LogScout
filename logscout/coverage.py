"""Log-coverage checker: is each risk point backed by a log statement?

Coverage score:
  1.0  inside a try block whose handler logs
  0.7  a log call sits within NEAR_LINES lines of the risk (same function)
  0.5  the function logs, but only far from the risk (probably unrelated)
  0.4  a caller within `depth` hops logs
  0.0  uncovered
"""
from __future__ import annotations

import ast

import networkx as nx

from .logdetect import contains_log, is_log_call
from .parser import FunctionInfo, ParsedFile
from .risks import RiskPoint, detect_risks

NEAR_LINES = 8


def _log_lines(fn: FunctionInfo) -> list[int]:
    return [n.lineno for n in ast.walk(fn.node) if is_log_call(n)]


def _in_logging_try(fn: FunctionInfo, risk: RiskPoint) -> bool:
    if risk.node is None:
        return False
    for t in ast.walk(fn.node):
        if isinstance(t, ast.Try) and any(contains_log(h.body) for h in t.handlers):
            if any(n is risk.node for s in t.body for n in ast.walk(s)):
                return True
    return False


def _logging_caller(graph: nx.DiGraph, q: str, logs: dict[str, bool], depth: int) -> str | None:
    if q not in graph:
        return None
    seen, frontier = {q}, [q]
    for _ in range(depth):
        nxt = []
        for n in frontier:
            for c in graph.predecessors(n):
                if c in seen:
                    continue
                if logs.get(c):
                    return c
                seen.add(c)
                nxt.append(c)
        frontier = nxt
    return None


def analyze(files: list[ParsedFile], graph: nx.DiGraph, depth: int = 2) -> list[RiskPoint]:
    funcs = {fn.qualname: fn for pf in files for fn in pf.functions}
    logs = {q: contains_log(fn.node.body) for q, fn in funcs.items()}
    results: list[RiskPoint] = []
    for q, fn in funcs.items():
        for r in detect_risks(fn):
            if _in_logging_try(fn, r):
                r.coverage, r.covered_by = 1.0, "try/except that logs"
            elif any(abs(l - r.line) <= NEAR_LINES for l in _log_lines(fn)):
                r.coverage, r.covered_by = 0.7, "nearby log in same function"
            elif logs[q]:
                r.coverage, r.covered_by = 0.5, "function logs elsewhere only"
            else:
                caller = _logging_caller(graph, q, logs, depth)
                if caller:
                    r.coverage, r.covered_by = 0.4, f"caller {caller}"
            results.append(r)
    return results
