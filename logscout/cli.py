from __future__ import annotations

import json
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from .callgraph import build_call_graph
from .parser import parse_repo
from .pipeline import SEV_ORDER, collect_gaps

app = typer.Typer(help="LogScout: find failure points where logging is missing.", no_args_is_help=True)
console = Console()


def _collect(path, threshold, changed):
    try:
        return collect_gaps(path, threshold, changed)
    except RuntimeError as e:  # git problems (not a repo, bad ref)
        console.print(f"[red]git error:[/] {e}")
        raise typer.Exit(2)


@app.command()
def graph(path: Path = typer.Argument(Path("."), exists=True)):
    """Print the function call graph of a repo."""
    files = parse_repo(path)
    g = build_call_graph(files)
    console.print(f"[bold]{g.number_of_nodes()}[/] functions, [bold]{g.number_of_edges()}[/] call edges")
    for n in sorted(g.nodes):
        callees = sorted(g.successors(n))
        if callees:
            console.print(f"[cyan]{n}[/] -> " + ", ".join(callees), markup=True, highlight=False)


@app.command()
def scan(
    path: Path = typer.Argument(Path("."), exists=True),
    threshold: float = typer.Option(None, help="Report risks with coverage below this (default 0.7)."),
    changed: str = typer.Option(None, "--changed", help="Only report files changed vs this git ref (e.g. HEAD, origin/main)."),
    fmt: str = typer.Option("table", "--format", help="table | json"),
    fail: bool = typer.Option(False, "--fail", help="Exit 1 if any high-severity gap is found (for CI)."),
):
    """Scan a repo for risk points that lack logging."""
    gaps, *_ = _collect(path, threshold, changed)
    if fmt == "json":
        typer.echo(json.dumps([r.to_dict() for r in gaps], indent=2))
    else:
        t = Table(title=f"LogScout: {len(gaps)} logging gap(s)")
        for c in ("Sev", "Kind", "Location", "Function", "Cov", "Detail"):
            t.add_column(c)
        colors = {"high": "red", "medium": "yellow", "low": "green"}
        for r in gaps:
            t.add_row(f"[{colors[r.severity]}]{r.severity}[/]", r.kind, f"{r.file}:{r.line}",
                      r.function.split("::")[-1], f"{r.coverage:.1f}", r.detail, )
        console.print(t)
    if fail and any(r.severity == "high" for r in gaps):
        raise typer.Exit(1)


@app.command()
def review(
    path: Path = typer.Argument(Path("."), exists=True),
    provider: str = typer.Option("anthropic", help="anthropic | groq"),
    model: str = typer.Option(None, help="Model name (defaults per provider)."),
    limit: int = typer.Option(20, help="Max risk points to send to the LLM (cost cap)."),
    threshold: float = typer.Option(None, help="Only review risks with coverage below this (default 0.7)."),
    changed: str = typer.Option(None, "--changed", help="Only review files changed vs this git ref."),
    fmt: str = typer.Option("table", "--format", help="table | json"),
    no_cache: bool = typer.Option(False, "--no-cache"),
):
    """Static scan, then ask Claude about uncovered points only. Needs ANTHROPIC_API_KEY or GROQ_API_KEY."""
    from .llm import CACHE_FILE, review_risks

    gaps, files, g, base, _cfg = _collect(path, threshold, changed)
    funcs = {fn.qualname: fn for pf in files for fn in pf.functions}
    cache = None if no_cache else base / CACHE_FILE
    if len(gaps) > limit:
        console.print(f"[yellow]{len(gaps)} gaps found; reviewing the top {limit} (--limit).[/]")
    reviews = review_risks(gaps, funcs, g, model=model, cache_path=cache, limit=limit, provider=provider)
    real = [r for r in reviews if r.needs_logging]
    if fmt == "json":
        typer.echo(json.dumps([r.to_dict() for r in real], indent=2))
        return
    console.print(f"[bold]{len(real)}[/] of {len(reviews)} flagged points need logging "
                  f"({len(reviews) - len(real)} dismissed by the LLM as false alarms)\n")
    for r in real:
        k = r.risk
        console.print(f"[bold]{k.file}:{k.line}[/] [{r.severity}] {k.kind} in {k.function.split('::')[-1]}",
                      highlight=False)
        console.print(f"  why: {r.why}", highlight=False)
        console.print(f"  fix: add after line {r.insert_after_line}:  {r.suggestion}\n", highlight=False)


@app.command()
def patch(
    path: Path = typer.Argument(Path("."), exists=True),
    apply: bool = typer.Option(False, "--apply", help="Write the changes (default: only print the diff)."),
    provider: str = typer.Option(None, help="Optional: use LLM suggestions (anthropic | groq)."),
    model: str = typer.Option(None),
    limit: int = typer.Option(20, help="Max points sent to the LLM."),
    changed: str = typer.Option(None, "--changed", help="Only patch files changed vs this git ref."),
):
    """Auto-patch: insert missing log calls where it is safe, print a diff (or --apply)."""
    from .patch import build_patches

    gaps, files, g, base, _cfg = _collect(path, None, changed)
    funcs = {fn.qualname: fn for pf in files for fn in pf.functions}
    if provider and gaps:
        from .llm import review_risks
        reviews = review_risks(gaps[:limit], funcs, g, model=model, provider=provider,
                               cache_path=base / ".logscout_cache.json")
        items = [(r.risk, r.suggestion) for r in reviews if r.needs_logging]
    else:
        items = [(r, None) for r in gaps]
    res = build_patches(items, files, base)
    for d in res.diffs.values():
        typer.echo(d)
    if apply:
        for rel, text in res.new_text.items():
            (base / rel).write_text(text, encoding="utf-8")
    console.print(f"\n[bold]{len(res.applied)}[/] patch(es) {'applied' if apply else 'proposed'}, "
                  f"[bold]{len(res.manual)}[/] need manual work, {len(res.skipped)} skipped.")
    for m in res.manual[:15] + res.skipped:
        console.print(f"  - {m}", highlight=False)
    if res.diffs and not apply:
        console.print("Run again with --apply to write these changes.")


@app.command("pr-comment")
def pr_comment(
    path: Path = typer.Argument(Path("."), exists=True),
    base_ref: str = typer.Option(None, help="Git ref to diff against (default: origin/$GITHUB_BASE_REF)."),
    provider: str = typer.Option(None, help="Optional LLM filter: anthropic | groq."),
    model: str = typer.Option(None),
    limit: int = typer.Option(20),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print the review instead of posting."),
):
    """Inside GitHub Actions: comment inline on the pull request's changed lines."""
    import os

    from . import github as gh

    ref = base_ref or f"origin/{os.environ.get('GITHUB_BASE_REF', 'main')}"
    gaps, files, g, base, _cfg = _collect(path, None, ref)
    reviews = None
    if provider and gaps:
        from .llm import review_risks
        funcs = {fn.qualname: fn for pf in files for fn in pf.functions}
        gaps = gaps[:limit]
        reviews = review_risks(gaps, funcs, g, model=model, provider=provider,
                               cache_path=base / ".logscout_cache.json")
    if dry_run:
        visible = {gp.file: {gp.line} for gp in gaps}  # pretend every line is in the diff
        typer.echo(json.dumps(gh.build_review(gaps, visible, reviews), indent=2))
        return
    if not gaps:
        console.print("No logging gaps in changed files.")
        return
    token = os.environ["GITHUB_TOKEN"]
    repo, pr = gh.pr_context()
    payload = gh.build_review(gaps, gh.fetch_visible_lines(repo, pr, token), reviews)
    payload = gh.drop_existing(payload, gh.fetch_existing_keys(repo, pr, token))
    if not payload["comments"]:
        console.print("All findings were already commented on; nothing new to post.")
        return
    gh.post_review(repo, pr, token, payload)
    console.print(f"Posted review with {len(payload['comments'])} inline comment(s).")


@app.command()
def bench(
    path: Path = typer.Argument(..., exists=True, file_okay=False),
    n: int = typer.Option(30, help="How many log calls to remove."),
    seed: int = typer.Option(0, help="Random seed (reproducible)."),
):
    """Benchmark: delete log calls from a copy of a repo, measure how many the scanner catches."""
    from .bench import run_benchmark

    r = run_benchmark(path, n=n, seed=seed)
    console.print(f"Baseline gaps in original repo: {r.baseline_gaps}")
    console.print(f"Seeded removals: [bold]{r.seeded}[/]   caught: [bold]{r.caught}[/]")
    console.print(f"Recall:    [bold green]{r.recall:.0%}[/]")
    console.print(f"Precision: [bold green]{r.precision:.0%}[/]  "
                  f"({r.explained_new_gaps}/{r.new_gaps} new gaps explained by the seeding)")
    for m in r.missed[:10]:
        console.print(f"  missed: {m.file}:{m.line} in {m.function.split('::')[-1]}", highlight=False)


if __name__ == "__main__":
    app()
