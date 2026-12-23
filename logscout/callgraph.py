"""Build a call graph (networkx) from parsed files. Name-based resolution."""
from __future__ import annotations

from collections import defaultdict

import networkx as nx

from .parser import ParsedFile


def build_call_graph(files: list[ParsedFile]) -> nx.DiGraph:
    g = nx.DiGraph()
    by_name: dict[str, list[str]] = defaultdict(list)
    for pf in files:
        for fn in pf.functions:
            g.add_node(fn.qualname, file=str(fn.file), line=fn.lineno, name=fn.name)
            by_name[fn.name].append(fn.qualname)
    for pf in files:
        for fn in pf.functions:
            for callee in fn.calls:
                for target in by_name.get(callee, ()):
                    if target != fn.qualname:
                        g.add_edge(fn.qualname, target)
    return g
