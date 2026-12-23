"""`.logscout.toml` config + inline `# logscout: ignore` comments."""
from __future__ import annotations

import fnmatch
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

SEV_RANK = {"low": 0, "medium": 1, "high": 2}
CONFIG_NAME = ".logscout.toml"
IGNORE_MARK = "logscout: ignore"


@dataclass
class Config:
    threshold: float = 0.7
    min_severity: str = "low"
    exclude_paths: list[str] = field(default_factory=list)
    ignore_kinds: list[str] = field(default_factory=list)
    ignore_functions: list[str] = field(default_factory=list)


def load_config(base: Path) -> Config:
    """Reads [logscout] from <base>/.logscout.toml (falls back to defaults)."""
    p = Path(base) / CONFIG_NAME
    if not p.is_file():
        return Config()
    data = tomllib.loads(p.read_text(encoding="utf-8")).get("logscout", {})
    known = {k: v for k, v in data.items() if k in Config.__dataclass_fields__}
    return Config(**known)


def _ignored_inline(base: Path, rel: str, line: int, cache: dict) -> bool:
    if rel not in cache:
        try:
            cache[rel] = (Path(base) / rel).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            cache[rel] = []
    lines = cache[rel]
    for i in (line - 1, line - 2):  # same line, or the line above
        if 0 <= i < len(lines) and IGNORE_MARK in lines[i]:
            return True
    return False


def apply_filters(risks, cfg: Config, base: Path):
    cache: dict = {}
    out = []
    for r in risks:
        if SEV_RANK[r.severity] < SEV_RANK.get(cfg.min_severity, 0):
            continue
        if r.kind in cfg.ignore_kinds:
            continue
        if any(fnmatch.fnmatch(r.file, pat) for pat in cfg.exclude_paths):
            continue
        fname = r.function.split("::")[-1]
        if any(fnmatch.fnmatch(fname, pat) for pat in cfg.ignore_functions):
            continue
        if _ignored_inline(base, r.file, r.line, cache):
            continue
        out.append(r)
    return out
