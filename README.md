# LogScout

Finds the places in a Python codebase where something can fail but **nothing is logged**, then
(optionally) asks an LLM whether logging is really needed and suggests the exact log line.

```
Repo -> AST parser -> Call graph -> Risk detector -> Log-coverage checker -> LLM reviewer -> Report / PR comments / patch
```

Static analysis does the cheap, fast work. The LLM only sees the few flagged functions
(plus their direct callers and callees), never the whole repo, and results are cached.

## Install

```bash
pip install -e .          # Python 3.11+
```

## Quick start

```bash
logscout scan path/to/repo                 # static scan, no API key needed
logscout scan . --changed origin/main      # only files changed vs a git ref
logscout review . --provider groq          # + LLM review (false-alarm filter + suggested log lines)
logscout patch . --provider groq           # print a diff that inserts the missing logs
logscout patch . --apply                   # ...and write it
logscout graph .                           # print the call graph
logscout bench path/to/repo --n 40         # accuracy benchmark (see below)
```

(`python -m logscout ...` works too.)

Example, `logscout scan tests/sample`:

```
 Sev    | Kind               | Location  | Function | Cov | Detail
 high   | swallowed-exception| app.py:15 | parse    | 0.0 | `except ValueError` silently ignored
 high   | network-call       | app.py:9  | fetch    | 0.4 | `requests.get(...)`
 medium | parse-call         | app.py:14 | parse    | 0.0 | `json.loads(...)`
```

### API keys

Copy `.env.example` to `.env` and fill in **one** of:

```
GROQ_API_KEY=...        # --provider groq      (default model: openai/gpt-oss-120b)
ANTHROPIC_API_KEY=...   # --provider anthropic (default model: claude-opus-5-5)
```

`.env` is git-ignored. Override the model with `--model`. Model names change over time; if a
provider returns 404, pick a current one from its model list.

## What it detects

| Kind | Example |
|---|---|
| `swallowed-exception`, `bare-except-pass` | `except ValueError: pass` |
| `except-no-log` | handler that handles the error but never logs |
| `raise-no-log` | `raise` with no log |
| `network-call` | `requests.get`, `httpx`, `urllib`, `socket`, ... |
| `db-call` | `.execute()`, `.commit()`, `.fetchall()` ... |
| `file-io`, `subprocess-call`, `parse-call` | `open`, `subprocess.run`, `json.loads`, `pickle.load` ... |

Each risk gets a **coverage score**:

| Score | Meaning |
|---|---|
| 1.0 | inside a `try` whose handler logs |
| 0.7 | a log call within 8 lines, same function |
| 0.5 | the function logs, but far from the risk (probably unrelated) |
| 0.4 | a caller (within 2 hops) logs |
| 0.0 | nothing logs it |

Anything below the threshold (default 0.7) is reported.

## Cutting noise

`.logscout.toml` in the scanned repo:

```toml
[logscout]
threshold = 0.7
min_severity = "medium"
exclude_paths = ["tests/*", "migrations/*"]
ignore_kinds = ["file-io"]
ignore_functions = ["*.__repr__", "main"]
```

Silence a single spot with `# logscout: ignore` on the risky line or the line above it.

## Auto-patch

`logscout patch` only makes edits that are safe to automate:

- a log call as the first statement of an `except` handler (replacing a lone `pass`)
- a log call right before a `raise` that has none
- adds `import logging` / `logger = logging.getLogger(__name__)` if the module has no logger

An LLM suggestion is used only if it is one parseable logger call that references names that
exist in the module; otherwise a literal-only template is used. Every patched file must still
parse or it is left untouched. Network/DB/file/parse calls are listed as "needs manual work",
because wrapping arbitrary code in `try/except` automatically is too risky. Always review the
diff (that is the default; nothing is written without `--apply`).

## GitHub Action

Inline review comments on the changed lines of a pull request. See
[.github/workflows/logscout.yml](.github/workflows/logscout.yml):

```yaml
on: pull_request
permissions: { contents: read, pull-requests: write }
jobs:
  logscout:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with: { fetch-depth: 0 }
      - uses: your-user/logscout@main
        # with: { provider: groq }
        # env:  { GROQ_API_KEY: "${{ secrets.GROQ_API_KEY }}" }
```

Re-runs skip findings that already have a LogScout comment. `logscout pr-comment --dry-run`
prints the review instead of posting it.

## Accuracy

`logscout bench` deletes real log calls (that guard a risky call) from a copy of a repo and
checks whether the scanner notices. On [Scrapy](https://github.com/scrapy/scrapy) (seed 0):

| | |
|---|---|
| Log calls removed | 32 (one per function) |
| Caught | 26, **recall 81%** |
| Precision | 100% (every new gap traced back to a removal) |
| Gaps in the untouched repo | 504 |

Read these numbers with care:

- The 504 baseline gaps are the false-alarm side of the trade-off. Many are acceptable
  (for example a `json.loads` on trusted data). That is what the LLM filter, config file and
  `--changed` are for.
- "Precision" here measures whether new gaps are explained by the removals, not whether every
  baseline gap is a real bug.
- The misses are mostly functions where two log calls sit close together, so removing one
  leaves the other within the 8-line window.
- One repo, one seed. Treat it as a sanity check, not a benchmark suite.

## Limitations

- Python only (tree-sitter would be the path to JS/Java).
- The call graph resolves calls by bare function name, so same-named functions in different
  files can be linked wrongly.
- Logging is recognised by name (`logger`, `logging`, `log`, ... and anything containing "log").
  Custom logging wrappers may be missed.
- The `anthropic` provider is covered by unit tests with a fake client; the `groq` provider has
  been run live. The GitHub Action's posting step has not been run against a real PR yet.

## Development

```bash
pip install -e ".[dev]"
pytest
```

Layout: `parser.py` (AST) / `callgraph.py` / `risks.py` / `coverage.py` / `llm.py` /
`patch.py` / `github.py` / `bench.py` / `config.py` / `gitdiff.py` / `pipeline.py` / `cli.py`.
