"""Post LogScout findings as inline review comments on a GitHub pull request."""
from __future__ import annotations

import json
import os
import re
import urllib.request

API = "https://api.github.com"
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
MARKER = "<!-- logscout -->"


def diff_right_lines(patch: str | None) -> set[int]:
    """New-file line numbers visible in a unified-diff patch (valid targets for inline comments)."""
    lines: set[int] = set()
    cur = 0
    for row in (patch or "").splitlines():
        m = HUNK.match(row)
        if m:
            cur = int(m.group(1))
        elif row.startswith("-") or row.startswith("\\"):
            continue
        elif cur:
            lines.add(cur)
            cur += 1
    return lines


def _comment_body(risk, review=None) -> str:
    head = f"**LogScout** · `{risk.kind}` · {risk.severity}\n\n"
    if review is not None:
        body = head + f"{review.why}\n"
        if review.suggestion:
            body += (f"\nSuggested log line (after line {review.insert_after_line}):\n"
                     f"```python\n{review.suggestion}\n```\n")
        return body
    where = f", {risk.covered_by}" if risk.covered_by else ""
    return head + f"{risk.detail}: no logging found (coverage {risk.coverage:.1f}{where})."


def build_review(gaps, visible: dict[str, set[int]], reviews=None) -> dict:
    """Split findings into inline comments (line is in the diff) and a summary for the rest."""
    by_risk = {id(r.risk): r for r in (reviews or [])}
    inline, rest = [], []
    for g in gaps:
        rv = by_risk.get(id(g))
        if rv is not None and not rv.needs_logging:
            continue  # LLM dismissed it as a false alarm
        if g.line in visible.get(g.file, set()):
            inline.append({"path": g.file, "line": g.line, "side": "RIGHT",
                           "body": _comment_body(g, rv)})
        else:
            rest.append(g)
    body = (f"{MARKER}\n### LogScout\nFound **{len(inline) + len(rest)}** place(s) "
            "where logging looks missing.")
    if rest:
        body += "\n\nOutside the changed lines:\n" + "\n".join(
            f"- `{g.file}:{g.line}` {g.kind} ({g.severity})" for g in rest[:20])
    return {"body": body, "event": "COMMENT", "comments": inline}


def _request(method: str, url: str, token: str, data: dict | None = None):
    req = urllib.request.Request(
        url, method=method, data=json.dumps(data).encode() if data is not None else None,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                 "Content-Type": "application/json", "User-Agent": "logscout"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read() or b"null")


def pr_context() -> tuple[str, int]:
    """(owner/repo, PR number) from the Actions environment."""
    repo = os.environ["GITHUB_REPOSITORY"]
    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as f:
        return repo, json.load(f)["pull_request"]["number"]


def fetch_visible_lines(repo: str, pr: int, token: str) -> dict[str, set[int]]:
    out: dict[str, set[int]] = {}
    page = 1
    while True:
        files = _request("GET", f"{API}/repos/{repo}/pulls/{pr}/files?per_page=100&page={page}", token)
        for f in files:
            out[f["filename"]] = diff_right_lines(f.get("patch"))
        if len(files) < 100:
            return out
        page += 1


def post_review(repo: str, pr: int, token: str, payload: dict) -> None:
    _request("POST", f"{API}/repos/{repo}/pulls/{pr}/reviews", token, payload)


def fetch_existing_keys(repo: str, pr: int, token: str) -> set[tuple[str, int]]:
    """(path, line) of LogScout inline comments already on the PR, so re-runs don't repeat them."""
    keys: set[tuple[str, int]] = set()
    page = 1
    while True:
        cs = _request("GET", f"{API}/repos/{repo}/pulls/{pr}/comments?per_page=100&page={page}", token)
        for c in cs:
            if "**LogScout**" in (c.get("body") or ""):
                keys.add((c["path"], c.get("line") or c.get("original_line") or 0))
        if len(cs) < 100:
            return keys
        page += 1


def drop_existing(payload: dict, existing: set[tuple[str, int]]) -> dict:
    payload["comments"] = [c for c in payload["comments"] if (c["path"], c["line"]) not in existing]
    return payload
