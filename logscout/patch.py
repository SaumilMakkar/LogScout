"""Auto-patch mode: turn findings into a safe, reviewable diff.

Only edits we can make *safely* are generated:
  * except-handler gaps -> a log call as the first statement of the handler
    (replaces a lone `pass`)
  * `raise` without logging -> a log call directly before the raise
If an LLM suggestion is supplied it is used only when it is a single, parseable logger call
that references names that exist in the module; otherwise a literal-only template is used.
Everything else (network/DB/file calls ...) is reported as "manual": wrapping arbitrary code
in try/except automatically is too risky.
After editing, each file must still parse, otherwise its patch is discarded.
"""
from __future__ import annotations

import ast
import builtins
import difflib
import json
import textwrap
from dataclasses import dataclass, field
from pathlib import Path

from .logdetect import LOGGER_NAMES, is_log_call

HANDLER_KINDS = {"swallowed-exception", "bare-except-pass", "except-no-log"}


@dataclass
class PatchResult:
    diffs: dict[str, str] = field(default_factory=dict)      # rel path -> unified diff
    new_text: dict[str, str] = field(default_factory=dict)   # rel path -> patched source
    applied: list[str] = field(default_factory=list)
    manual: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def _module_names(tree: ast.Module) -> set[str]:
    names = set(dir(builtins))
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
            names.add(n.id)
        elif isinstance(n, ast.arg):
            names.add(n.arg)
        elif isinstance(n, ast.alias):
            names.add((n.asname or n.name).split(".")[0])
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(n.name)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            names.add(n.name)
    return names


def _logger_name(tree: ast.Module) -> str | None:
    for n in tree.body:
        if isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Name) and t.id in LOGGER_NAMES:
                    return t.id
    return None


def valid_suggestion(text: str, known: set[str], logger: str) -> str | None:
    """Return the suggestion as a one-line logger call, or None if unsafe."""
    try:
        mod = ast.parse(textwrap.dedent(text or "").strip())
    except SyntaxError:
        return None
    if len(mod.body) != 1 or not isinstance(mod.body[0], ast.Expr) or not is_log_call(mod.body[0].value):
        return None
    call = mod.body[0].value
    for n in ast.walk(call):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id not in known \
                and n.id not in LOGGER_NAMES:
            return None
    # rebind to the module's logger name
    root = call.func
    while isinstance(root, ast.Attribute):
        root = root.value
    original = textwrap.dedent(text).strip()
    if isinstance(root, ast.Name) and root.id == logger and "\n" not in original:
        return original  # keep the model's own formatting when nothing needs rewriting
    if isinstance(root, ast.Name) and root.id in LOGGER_NAMES:
        root.id = logger
    return ast.unparse(mod.body[0])


def _template_handler(fname: str, handler: ast.ExceptHandler, logger: str) -> str:
    etype = ast.unparse(handler.type) if handler.type else "exception"
    return f"{logger}.exception({json.dumps(f'{fname}: caught {etype}')})"


def _template_raise(fname: str, node: ast.Raise, logger: str) -> str:
    what = ast.unparse(node.exc).split("(")[0] if node.exc else "exception"
    return f"{logger}.error({json.dumps(f'{fname}: raising {what}')})"


def _logger_header(tree: ast.Module) -> tuple[int, list[str]]:
    """(insert-before 0-based index, lines) that define `logger` at module level."""
    imports = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
    has_logging = any(isinstance(n, ast.Import) and any(a.name == "logging" for a in n.names)
                      for n in imports)
    if imports:
        idx = imports[-1].end_lineno
    else:
        idx = 0
        if tree.body and isinstance(tree.body[0], ast.Expr) and \
                isinstance(getattr(tree.body[0], "value", None), ast.Constant):
            idx = tree.body[0].end_lineno
    new = ([] if has_logging else ["import logging"]) + ["logger = logging.getLogger(__name__)"]
    return idx, ["\n"] + [l + "\n" for l in new] if imports else [l + "\n" for l in new] + ["\n"]


def build_patches(items, files, base: Path) -> PatchResult:
    """items: list of (RiskPoint, suggestion_or_None).  files: list[ParsedFile]."""
    res = PatchResult()
    trees = {pf.path.resolve(): pf.tree for pf in files}
    per_file: dict[str, list] = {}
    for risk, sugg in items:
        per_file.setdefault(risk.file, []).append((risk, sugg))

    for rel, entries in per_file.items():
        path = (Path(base) / rel).resolve()
        tree = trees.get(path)
        if tree is None:
            continue
        src = path.read_text(encoding="utf-8")
        lines = src.splitlines(keepends=True)
        known = _module_names(tree)
        existing = _logger_name(tree)
        logger = existing or "logger"
        edits: dict[int, tuple[str, str, str]] = {}   # line -> (mode, indent, text)
        label = lambda r: f"{r.file}:{r.line} {r.kind}"  # noqa: E731

        for risk, sugg in entries:
            node, fname = risk.node, risk.function.split("::")[-1]
            if risk.kind in HANDLER_KINDS and isinstance(node, ast.ExceptHandler):
                first = node.body[0]
                if first.lineno == node.lineno:
                    res.skipped.append(f"{label(risk)}: one-line handler, edit by hand")
                    continue
                text = (valid_suggestion(sugg, known, logger) if sugg else None) \
                    or _template_handler(fname, node, logger)
                indent = lines[first.lineno - 1][: first.col_offset]
                lone_pass = len(node.body) == 1 and isinstance(first, ast.Pass)
                edits[first.lineno] = ("replace" if lone_pass else "before", indent, text)
            elif risk.kind == "raise-no-log" and isinstance(node, ast.Raise):
                if not lines[node.lineno - 1].lstrip().startswith("raise"):
                    res.skipped.append(f"{label(risk)}: inline raise, edit by hand")
                    continue
                indent = lines[node.lineno - 1][: node.col_offset]
                edits.setdefault(node.lineno, ("before", indent, _template_raise(fname, node, logger)))
            else:
                res.manual.append(f"{label(risk)} in {fname}: needs a try/except or log call by hand")
                continue
            res.applied.append(label(risk))

        if not edits:
            continue
        for ln in sorted(edits, reverse=True):
            mode, indent, text = edits[ln]
            new_line = f"{indent}{text}\n"
            if mode == "replace":
                lines[ln - 1] = new_line
            else:
                lines.insert(ln - 1, new_line)
        if existing is None:
            idx, header = _logger_header(tree)
            # edits above the import block shift it down by one line each
            idx += sum(1 for ln, (mode, _, _) in edits.items() if mode == "before" and ln <= idx)
            lines[idx:idx] = header
        new_src = "".join(lines)
        try:
            ast.parse(new_src)
        except SyntaxError:
            res.skipped.append(f"{rel}: patched file failed to parse, left untouched")
            res.applied = [a for a in res.applied if not a.startswith(rel + ":")]
            continue
        res.new_text[rel] = new_src
        res.diffs[rel] = "".join(difflib.unified_diff(
            src.splitlines(keepends=True), new_src.splitlines(keepends=True),
            fromfile=f"a/{rel}", tofile=f"b/{rel}"))
    return res
