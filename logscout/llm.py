"""LLM reviewer: asks Claude about uncovered risk points only.

Only the flagged function plus a little caller/callee context is sent; never the whole repo.
Results are cached on disk so unchanged code is never re-reviewed.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

import networkx as nx

from .parser import FunctionInfo
from .risks import RiskPoint

DEFAULT_MODEL = "claude-opus-5-5"
CACHE_FILE = ".logscout_cache.json"
MAX_SNIPPET_LINES = 60

SCHEMA = {
    "type": "object",
    "properties": {
        "needs_logging": {"type": "boolean"},
        "severity": {"type": "string", "enum": ["low", "medium", "high", "critical"]},
        "why_it_can_fail": {"type": "string"},
        "suggested_log_line": {"type": "string"},
        "insert_after_line": {"type": "integer"},
    },
    "required": ["needs_logging", "severity", "why_it_can_fail",
                 "suggested_log_line", "insert_after_line"],
    "additionalProperties": False,
}

SYSTEM = (
    "You are a senior reliability engineer reviewing Python code for missing logging at "
    "points of failure. You get one flagged risk point inside a function, plus the code of "
    "its direct callers/callees. Decide whether logging is genuinely needed there. If a caller "
    "already logs the failure with enough context, or the operation is trivially safe, set "
    "needs_logging=false. Otherwise suggest ONE concrete logger call (use `logger`, lazy %s "
    "formatting, include identifying context like ids/urls, use logger.exception inside an "
    "except block) and the line number after which to insert it. Be concise."
)


@dataclass
class Review:
    risk: RiskPoint
    needs_logging: bool
    severity: str
    why: str
    suggestion: str
    insert_after_line: int

    def to_dict(self) -> dict:
        d = self.risk.to_dict()
        d.update(needs_logging=self.needs_logging, llm_severity=self.severity, why=self.why,
                 suggested_log_line=self.suggestion, insert_after_line=self.insert_after_line)
        return d


def _snippet(fn: FunctionInfo, numbered: bool = True) -> str:
    lines = fn.file.read_text(encoding="utf-8", errors="replace").splitlines()
    chunk = lines[fn.lineno - 1: fn.end_lineno][:MAX_SNIPPET_LINES]
    if numbered:
        return "\n".join(f"{fn.lineno + i}: {l}" for i, l in enumerate(chunk))
    return "\n".join(chunk)


def build_prompt(risk: RiskPoint, funcs: dict[str, FunctionInfo], graph: nx.DiGraph) -> str:
    fn = funcs[risk.function]
    parts = [
        f"File: {risk.file}",
        f"Risk: {risk.kind} at line {risk.line}: {risk.detail}",
        f"Static coverage score: {risk.coverage} ({risk.covered_by or 'no logging found'})",
        "", "## Function under review (with line numbers)", _snippet(fn),
    ]
    callers = list(graph.predecessors(risk.function))[:3] if risk.function in graph else []
    callees = list(graph.successors(risk.function))[:3] if risk.function in graph else []
    for label, names in (("Caller", callers), ("Callee", callees)):
        for q in names:
            if q in funcs:
                parts += ["", f"## {label}: {q}", _snippet(funcs[q], numbered=False)]
    return "\n".join(parts)


def _key(model: str, prompt: str) -> str:
    return hashlib.sha256(f"{model}\n{prompt}".encode()).hexdigest()


class Cache:
    def __init__(self, path: Path | None):
        self.path, self.data = path, {}
        if path and path.exists():
            try:
                self.data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self.data = {}

    def get(self, k):
        return self.data.get(k)

    def put(self, k, v):
        self.data[k] = v

    def save(self):
        if self.path:
            self.path.write_text(json.dumps(self.data, indent=1), encoding="utf-8")


def ask_claude(client, model: str, prompt: str) -> dict:
    resp = client.messages.create(
        model=model,
        max_tokens=2000,
        system=SYSTEM,
        messages=[{"role": "user", "content": prompt}],
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
    )
    if resp.stop_reason == "refusal":
        raise RuntimeError("model refused")
    text = next(b.text for b in resp.content if b.type == "text")
    return json.loads(text)


def load_dotenv(path: Path | None = None) -> None:
    """Minimal .env loader: KEY=VALUE lines; real environment variables win."""
    import os

    path = path or Path.cwd() / ".env"
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            v = v.strip().strip('"').strip("'")
            if v:
                os.environ.setdefault(k.strip(), v)


GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_DEFAULT_MODEL = "openai/gpt-oss-120b"
JSON_HINT = (
    "\n\nRespond with ONLY a JSON object with exactly these keys: needs_logging (bool), "
    "severity (one of low|medium|high|critical), why_it_can_fail (string), "
    "suggested_log_line (string), insert_after_line (integer)."
)


def ask_groq(model: str, prompt: str, api_key: str | None = None) -> dict:
    """Call Groq's OpenAI-compatible endpoint (no extra dependency needed)."""
    import os
    import urllib.request

    load_dotenv()
    key = api_key or os.environ.get("GROQ_API_KEY")
    if not key:
        raise RuntimeError("GROQ_API_KEY is not set")
    body = json.dumps({
        "model": model,
        "messages": [{"role": "system", "content": SYSTEM + JSON_HINT},
                     {"role": "user", "content": prompt}],
        "response_format": {"type": "json_object"},
        "temperature": 0,
    }).encode()
    req = urllib.request.Request(GROQ_URL, data=body, headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json",
        "User-Agent": "logscout/0.1"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read())
    return _normalize(json.loads(data["choices"][0]["message"]["content"]))


def _normalize(d: dict) -> dict:
    sev = str(d.get("severity", "medium")).lower()
    return {
        "needs_logging": bool(d.get("needs_logging", True)),
        "severity": sev if sev in {"low", "medium", "high", "critical"} else "medium",
        "why_it_can_fail": str(d.get("why_it_can_fail", "")),
        "suggested_log_line": str(d.get("suggested_log_line", "")),
        "insert_after_line": int(d.get("insert_after_line") or 0),
    }


def review_risks(risks: list[RiskPoint], funcs: dict[str, FunctionInfo], graph: nx.DiGraph,
                 client=None, model: str | None = None, cache_path: Path | None = None,
                 limit: int | None = None, provider: str = "anthropic") -> list[Review]:
    """provider: 'anthropic' (default) or 'groq'."""
    if provider == "groq":
        model = model or GROQ_DEFAULT_MODEL
        ask = lambda prompt: ask_groq(model, prompt)  # noqa: E731
    else:
        model = model or DEFAULT_MODEL
        if client is None:
            load_dotenv()
            import anthropic
            client = anthropic.Anthropic()
        ask = lambda prompt: ask_claude(client, model, prompt)  # noqa: E731
    cache = Cache(cache_path)
    out: list[Review] = []
    for r in risks[:limit]:
        prompt = build_prompt(r, funcs, graph)
        k = _key(f"{provider}:{model}", prompt)
        data = cache.get(k)
        if data is None:
            try:
                data = ask(prompt)
            except Exception as e:  # network/API/refusal: skip this point, keep going
                data = {"needs_logging": True, "severity": r.severity,
                        "why_it_can_fail": f"(LLM review failed: {type(e).__name__}: {e})"[:200],
                        "suggested_log_line": "", "insert_after_line": r.line}
            else:
                cache.put(k, data)
        out.append(Review(r, data["needs_logging"], data["severity"], data["why_it_can_fail"],
                          data["suggested_log_line"], data["insert_after_line"]))
    cache.save()
    return out
