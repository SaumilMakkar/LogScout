"""Parse Python files with `ast` and extract functions."""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path

SKIP_DIRS = {".git", ".venv", "venv", "env", "node_modules", "__pycache__",
             "build", "dist", ".tox", ".mypy_cache", ".pytest_cache", "site-packages"}


@dataclass
class FunctionInfo:
    qualname: str          # e.g. "pkg/mod.py::Class.method"
    name: str
    file: Path
    lineno: int
    end_lineno: int
    node: ast.AST = field(repr=False)
    calls: set[str] = field(default_factory=set)  # bare callee names


@dataclass
class ParsedFile:
    path: Path
    tree: ast.Module
    functions: list[FunctionInfo]


def iter_python_files(root: Path, ignore: set[str] | None = None):
    root = Path(root)
    if root.is_file():
        yield root
        return
    skip = SKIP_DIRS | (ignore or set())
    for p in sorted(root.rglob("*.py")):
        if any(part in skip for part in p.relative_to(root).parts[:-1]):
            continue
        yield p


def call_name(node: ast.Call) -> str | None:
    """Bare name of the callee: `a.b.c()` -> 'c', `f()` -> 'f'."""
    f = node.func
    if isinstance(f, ast.Name):
        return f.id
    if isinstance(f, ast.Attribute):
        return f.attr
    return None


def _walk_own(node: ast.AST):
    """Walk a function body without descending into nested function/class defs."""
    stack = list(ast.iter_child_nodes(node))
    while stack:
        n = stack.pop()
        yield n
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        stack.extend(ast.iter_child_nodes(n))


def _collect(body, prefix: str, path: Path, out: list[FunctionInfo], rel: str):
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            qn = f"{prefix}{node.name}"
            fi = FunctionInfo(f"{rel}::{qn}", node.name, path, node.lineno,
                              node.end_lineno or node.lineno, node)
            for n in _walk_own(node):
                if isinstance(n, ast.Call) and (nm := call_name(n)):
                    fi.calls.add(nm)
            out.append(fi)
            _collect(node.body, qn + ".", path, out, rel)
        elif isinstance(node, ast.ClassDef):
            _collect(node.body, f"{prefix}{node.name}.", path, out, rel)


def parse_file(path: Path, root: Path | None = None) -> ParsedFile | None:
    try:
        src = Path(path).read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(src, filename=str(path))
    except (SyntaxError, ValueError, OSError):
        return None
    rel = (Path(path).relative_to(root) if root else Path(path)).as_posix()
    funcs: list[FunctionInfo] = []
    _collect(tree.body, "", Path(path), funcs, rel)
    return ParsedFile(Path(path), tree, funcs)


def parse_repo(root: Path, ignore: set[str] | None = None) -> list[ParsedFile]:
    root = Path(root)
    base = root if root.is_dir() else root.parent
    out = []
    for p in iter_python_files(root, ignore):
        pf = parse_file(p, base)
        if pf:
            out.append(pf)
    return out
