from logscout.bench import run_benchmark


def test_bench_catches_removed_logs(tmp_path):
    (tmp_path / "svc.py").write_text(
        "import logging, requests\n"
        "logger = logging.getLogger(__name__)\n\n"
        "def a(u):\n    try:\n        return requests.get(u)\n    except Exception:\n"
        "        logger.exception('a failed')\n        raise\n\n"
        "def b(u):\n    try:\n        return requests.post(u)\n    except Exception:\n"
        "        logger.error('b failed')\n        return None\n", encoding="utf-8")
    r = run_benchmark(tmp_path, n=5)
    assert r.seeded == 2 and r.caught == 2
    assert r.recall == 1.0 and r.precision == 1.0
