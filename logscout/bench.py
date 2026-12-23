"""Seeded-bug benchmark.

1. Scan the original repo -> baseline gaps.
2. Copy the repo and delete a random sample of log calls that currently *guard* a risk point
   (replaced by `pass`, so line numbers never shift).
3. Re-scan the copy. A seeded removal is "caught" if a NEW gap appears in that function.
   Precision = new gaps explained by the seeding / all new gaps.
Static-only: no LLM involved, so the benchmark is free and deterministic.
"""
from __future__ import annotations

import ast
import random
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from .callgraph import build_call_graph
from .coverage import analyze
from .logdetect import is_log_call
from .parser import ParsedFile, parse_repo

THRESHOLD = 0.7


@dataclass
class Seed:
    file: str          # repo-relative posix path
    function: str      # qualname
    line: int
    end_line: int


@dataclass
class BenchResult:
    seeded: int
    caught: int
    new_gaps: int
    explained_new_gaps: int
    baseline_gaps: int
    missed: list[Seed] = field(default_factory=list)

    @property
    def recall(self) -> float:
        return self.caught / self.seeded if self.seeded else 0.0

    @property
    def precision(self) -> float:
        return self.explained_new_gaps / self.new_gaps if self.new_gaps else 1.0


def _gap_keys(risks):
    return {(r.function, r.kind, r.detail) for r in risks if r.coverage < THRESHOLD}


def _candidates(files: list[ParsedFile], risks) -> list[Seed]:
    """Log statements inside functions that have at least one *covered* risk point."""
    guarded = {r.function for r in risks if r.coverage >= THRESHOLD}
    out = []
    for pf in files:
        for fn in pf.functions:
            if fn.qualname not in guarded:
                continue
            for node in ast.walk(fn.node):
                if isinstance(node, ast.Expr) and is_log_call(node.value):
                    out.append(Seed(fn.qualname.split("::")[0], fn.qualname,
                                    node.lineno, node.end_lineno or node.lineno))
    # drop log calls that live in nested functions (they'd be attributed to the wrong owner)
    return out


def _remove(path: Path, seeds: list[Seed]) -> None:
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    for s in seeds:
        first = lines[s.line - 1]
        indent = first[: len(first) - len(first.lstrip())]
        lines[s.line - 1] = f"{indent}pass  # logscout-seeded\n"
        for i in range(s.line, s.end_line):
            lines[i] = "\n"
    path.write_text("".join(lines), encoding="utf-8")


def run_benchmark(repo: Path, n: int = 30, seed: int = 0) -> BenchResult:
    repo = Path(repo)
    files = parse_repo(repo)
    graph = build_call_graph(files)
    risks = analyze(files, graph)
    baseline = _gap_keys(risks)

    cands = _candidates(files, risks)
    random.Random(seed).shuffle(cands)
    # one seed per function so we measure functions independently, and no overlapping lines
    chosen, seen = [], set()
    for c in cands:
        if c.function not in seen:
            chosen.append(c)
            seen.add(c.function)
        if len(chosen) >= n:
            break

    tmp = Path(tempfile.mkdtemp(prefix="logscout_bench_"))
    try:
        work = tmp / "repo"
        shutil.copytree(repo, work, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        by_file: dict[str, list[Seed]] = {}
        for s in chosen:
            by_file.setdefault(s.file, []).append(s)
        for rel, ss in by_file.items():
            _remove(work / rel, ss)

        files2 = parse_repo(work)
        graph2 = build_call_graph(files2)
        risks2 = analyze(files2, graph2)
        new = [r for r in risks2 if r.coverage < THRESHOLD
               and (r.function, r.kind, r.detail) not in baseline]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    seeded_funcs = {s.function for s in chosen}
    caught_funcs = {r.function for r in new} & seeded_funcs
    # a new gap is "explained" if it is in a seeded function, or within 2 caller-hops of one
    # (removing a caller's log legitimately uncovers its callees)
    def explained(fn: str) -> bool:
        if fn in seeded_funcs:
            return True
        if fn not in graph2:
            return False
        frontier, seen2 = {fn}, {fn}
        for _ in range(2):
            frontier = {p for f in frontier for p in graph2.predecessors(f)} - seen2
            seen2 |= frontier
            if frontier & seeded_funcs:
                return True
        return False

    return BenchResult(
        seeded=len(chosen),
        caught=len(caught_funcs),
        new_gaps=len(new),
        explained_new_gaps=sum(explained(r.function) for r in new),
        baseline_gaps=len(baseline),
        missed=[s for s in chosen if s.function not in caught_funcs],
    )
