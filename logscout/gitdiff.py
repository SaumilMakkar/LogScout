"""Find files changed relative to a git ref, so big repos / PRs scan only what matters."""
from __future__ import annotations

import subprocess
from pathlib import Path


def _git(args: list[str], cwd: Path) -> str:
    res = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or "git failed")
    return res.stdout


def changed_python_files(base: Path, ref: str = "HEAD") -> set[Path]:
    """Absolute paths of .py files changed vs `ref` (committed diff, working tree and untracked)."""
    base = Path(base).resolve()
    root = Path(_git(["rev-parse", "--show-toplevel"], base).strip())
    names = _git(["diff", "--name-only", "--diff-filter=ACMR", ref], root).splitlines()
    names += _git(["ls-files", "--others", "--exclude-standard"], root).splitlines()
    return {(root / n).resolve() for n in names if n.endswith(".py")}
