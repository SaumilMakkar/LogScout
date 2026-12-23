import subprocess

from logscout.pipeline import collect_gaps

RISKY = "import requests\n\ndef f(u):\n    return requests.get(u)\n"


def test_config_filters(tmp_path):
    (tmp_path / "a.py").write_text(RISKY, encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "t.py").write_text(RISKY, encoding="utf-8")
    assert len(collect_gaps(tmp_path)[0]) == 2
    (tmp_path / ".logscout.toml").write_text(
        '[logscout]\nexclude_paths = ["tests/*"]\n', encoding="utf-8")
    gaps = collect_gaps(tmp_path)[0]
    assert [g.file for g in gaps] == ["a.py"]
    (tmp_path / ".logscout.toml").write_text(
        '[logscout]\nignore_kinds = ["network-call"]\n', encoding="utf-8")
    assert collect_gaps(tmp_path)[0] == []


def test_inline_ignore(tmp_path):
    (tmp_path / "a.py").write_text(
        "import requests\n\ndef f(u):\n    return requests.get(u)  # logscout: ignore\n",
        encoding="utf-8")
    assert collect_gaps(tmp_path)[0] == []


def test_changed_only(tmp_path):
    def git(*a):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a],
                       cwd=tmp_path, check=True, capture_output=True)
    git("init", "-q")
    (tmp_path / "old.py").write_text(RISKY, encoding="utf-8")
    git("add", "."); git("commit", "-qm", "init")
    (tmp_path / "new.py").write_text(RISKY.replace("def f", "def g"), encoding="utf-8")
    assert {g.file for g in collect_gaps(tmp_path)[0]} == {"old.py", "new.py"}
    assert {g.file for g in collect_gaps(tmp_path, changed="HEAD")[0]} == {"new.py"}
