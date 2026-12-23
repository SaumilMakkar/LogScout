"""Shared scan pipeline used by every CLI command."""
from __future__ import annotations

from pathlib import Path

from .callgraph import build_call_graph
from .config import Config, apply_filters, load_config
from .coverage import analyze
from .gitdiff import changed_python_files
from .parser import parse_repo

SEV_ORDER = {"high": 0, "medium": 1, "low": 2}


def collect_gaps(path: Path, threshold: float | None = None, changed: str | None = None):
    """Returns (gaps, files, graph, base, cfg).

    The call graph always covers the whole repo (callers matter for coverage); `changed`
    (a git ref) only restricts which files' gaps are reported.
    """
    path = Path(path)
    base = path if path.is_dir() else path.parent
    cfg: Config = load_config(base)
    if threshold is not None:
        cfg.threshold = threshold
    files = parse_repo(path)
    graph = build_call_graph(files)
    risks = [r for r in analyze(files, graph) if r.coverage < cfg.threshold]
    if changed:
        keep = changed_python_files(base, changed)
        base_abs = base.resolve()
        risks = [r for r in risks if (base_abs / r.file).resolve() in keep]
    gaps = apply_filters(risks, cfg, base)
    gaps.sort(key=lambda r: (SEV_ORDER[r.severity], r.coverage, r.file, r.line))
    return gaps, files, graph, base, cfg
