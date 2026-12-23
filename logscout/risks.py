"""Rule-based risk-point detection."""
from __future__ import annotations

import ast
from dataclasses import dataclass

from .logdetect import contains_log
from .parser import FunctionInfo

NETWORK_ROOTS = {"requests", "httpx", "urllib", "urllib3", "aiohttp", "socket", "boto3", "smtplib"}
DB_METHODS = {"execute", "executemany", "executescript", "commit", "fetchall", "fetchone"}
SUBPROCESS = {"run", "call", "check_call", "check_output", "Popen"}
FILE_METHODS = {"read_text", "write_text", "read_bytes", "write_bytes"}
PARSE_CALLS = {("json", "loads"), ("json", "load"), ("yaml", "load"), ("yaml", "safe_load"),
               ("pickle", "load"), ("pickle", "loads")}

SEVERITY = {
    "swallowed-exception": "high",
    "bare-except-pass": "high",
    "except-no-log": "medium",
    "raise-no-log": "medium",
    "network-call": "high",
    "db-call": "high",
    "subprocess-call": "medium",
    "file-io": "medium",
    "parse-call": "medium",
}


@dataclass
class RiskPoint:
    kind: str
    function: str
    file: str
    line: int
    detail: str
    severity: str
    node: ast.AST | None = None
    coverage: float = 0.0       # filled by the coverage checker
    covered_by: str = ""

    def to_dict(self) -> dict:
        return {"kind": self.kind, "function": self.function, "file": self.file,
                "line": self.line, "detail": self.detail, "severity": self.severity,
                "coverage": round(self.coverage, 2), "covered_by": self.covered_by}


def _dotted(node: ast.AST) -> str:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def classify_call(call: ast.Call) -> tuple[str, str] | None:
    name = _dotted(call.func)
    if not name:
        return None
    parts = name.split(".")
    root, last = parts[0], parts[-1]
    if name == "open" or last in FILE_METHODS:
        return "file-io", name
    if (root, last) in PARSE_CALLS:
        return "parse-call", name
    if (root == "subprocess" and last in SUBPROCESS) or name in {"os.system", "os.popen"}:
        return "subprocess-call", name
    if root in NETWORK_ROOTS and len(parts) > 1:
        return "network-call", name
    if last in DB_METHODS and len(parts) > 1:
        return "db-call", name
    return None


def _is_swallow(handler: ast.ExceptHandler) -> bool:
    return all(isinstance(s, (ast.Pass, ast.Continue)) or
               (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))
               for s in handler.body)


def _type_str(h: ast.ExceptHandler) -> str:
    return ast.unparse(h.type) if h.type else "bare"


def detect_risks(fn: FunctionInfo) -> list[RiskPoint]:
    """Find risk points directly inside `fn` (nested defs are analysed on their own)."""
    risks: list[RiskPoint] = []
    rel = fn.qualname.split("::")[0]

    def add(kind, node, detail):
        risks.append(RiskPoint(kind, fn.qualname, rel, node.lineno, detail, SEVERITY[kind], node))

    def visit(node: ast.AST):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            if isinstance(child, ast.ExceptHandler):
                logged = contains_log(child.body)
                reraises = any(isinstance(n, ast.Raise) for s in child.body for n in ast.walk(s))
                if not logged and not reraises:
                    if child.type is None and _is_swallow(child):
                        add("bare-except-pass", child, "bare `except:` that silently passes")
                    elif _is_swallow(child):
                        add("swallowed-exception", child, f"`except {_type_str(child)}` silently ignored")
                    else:
                        add("except-no-log", child, f"`except {_type_str(child)}` handled without logging")
            elif isinstance(child, ast.Raise):
                add("raise-no-log", child, f"`{ast.unparse(child)[:50]}`")
            elif isinstance(child, ast.Call):
                c = classify_call(child)
                if c:
                    add(c[0], child, f"`{c[1]}(...)`")
            visit(child)

    visit(fn.node)
    # a `raise` inside an except handler that logs is fine
    ok_lines = {r.lineno for h in ast.walk(fn.node)
                if isinstance(h, ast.ExceptHandler) and contains_log(h.body)
                for r in ast.walk(h) if isinstance(r, ast.Raise)}
    return [r for r in risks if not (r.kind == "raise-no-log" and r.line in ok_lines)]
