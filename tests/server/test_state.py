from __future__ import annotations

from pathlib import Path

import pytest

from perfsage_jmeter_mcp import config, errors
from perfsage_jmeter_mcp.server.state import RunStore


def _store(tmp_path: Path) -> RunStore:
    paths = config.PerfSagePaths.for_root(tmp_path)
    paths.ensure()
    return RunStore(paths)


def test_run_ids_are_unique_and_prefixed(tmp_path: Path) -> None:
    store = _store(tmp_path)

    first = store.new_run_id()
    second = store.new_run_id()

    assert first != second
    assert first.startswith("run-")


def test_recorded_runs_are_retrievable(tmp_path: Path) -> None:
    store = _store(tmp_path)

    store.record("run-1", {"status": "completed", "verdict": "PASS: p95 200 ms, p99 280 ms"})

    assert store.get("run-1")["status"] == "completed"


def test_unknown_run_raises(tmp_path: Path) -> None:
    with pytest.raises(errors.AnalysisError):
        _store(tmp_path).get("absent")


def test_runs_are_listed_newest_first(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.record("run-1", {"status": "completed", "created_at": 1.0, "verdict": "PASS"})
    store.record("run-2", {"status": "failed", "created_at": 2.0, "verdict": "FAIL"})

    listed = store.list_runs()

    assert [entry["run_id"] for entry in listed] == ["run-2", "run-1"]
    assert store.latest()["run_id"] == "run-2"  # type: ignore[index]


def test_latest_is_none_before_any_run(tmp_path: Path) -> None:
    assert _store(tmp_path).latest() is None
