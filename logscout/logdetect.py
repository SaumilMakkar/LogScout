"""Heuristics to recognise logging calls."""
from __future__ import annotations

import ast

LOG_METHODS = {"debug", "info", "warning", "warn", "error", "exception",
               "critical", "fatal", "log"}
LOGGER_NAMES = {"logger", "logging", "log", "_logger", "_log", "LOGGER", "LOG", "structlog"}


def _root_name(node: ast.AST) -> str | None:
    while isinstance(node, ast.Attribute):
        node = node.value
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Call):  # logging.getLogger(...).error(...)
        return _root_name(node.func)
    return None


def is_log_call(node: ast.AST) -> bool:
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
        return False
    if node.func.attr not in LOG_METHODS:
        return False
    root = _root_name(node.func.value)
    return bool(root) and (root in LOGGER_NAMES or "log" in root.lower())


def contains_log(nodes) -> bool:
    if isinstance(nodes, ast.AST):
        nodes = [nodes]
    return any(is_log_call(n) for top in nodes for n in ast.walk(top))
