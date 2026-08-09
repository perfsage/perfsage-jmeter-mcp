from __future__ import annotations

import json
import secrets
import time
from pathlib import Path
from typing import Any

from perfsage_jmeter_mcp import config, errors


class RunStore:
    """Persists run metadata under ``paths.runs``."""

    def __init__(self, paths: config.PerfSagePaths) -> None:
        self._paths = paths
        self._paths.runs.mkdir(parents=True, exist_ok=True)

    def new_run_id(self, prefix: str = "run") -> str:
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
        suffix = secrets.token_hex(2)
        return f"{prefix}-{stamp}-{suffix}"

    def record(self, run_id: str, payload: dict[str, Any]) -> Path:
        run_dir = self._paths.runs / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        path = run_dir / "run.json"
        data = dict(payload)
        data.setdefault("run_id", run_id)
        data.setdefault("created_at", time.time())
        path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return path

    def get(self, run_id: str) -> dict[str, Any]:
        path = self._paths.runs / run_id / "run.json"
        if not path.is_file():
            raise errors.AnalysisError(
                attempted="load run metadata",
                failure="run not found",
                values={"run_id": run_id, "path": str(path)},
            )
        payload: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        return payload

    def list_runs(self) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        if not self._paths.runs.is_dir():
            return entries
        for run_dir in self._paths.runs.iterdir():
            if not run_dir.is_dir():
                continue
            meta_path = run_dir / "run.json"
            if not meta_path.is_file():
                continue
            payload = json.loads(meta_path.read_text(encoding="utf-8"))
            entries.append(
                {
                    "run_id": str(payload.get("run_id", run_dir.name)),
                    "created_at": payload.get("created_at"),
                    "status": payload.get("status"),
                    "verdict": payload.get("verdict"),
                }
            )
        entries.sort(key=lambda item: float(item.get("created_at") or 0.0), reverse=True)
        return entries

    def latest(self) -> dict[str, Any] | None:
        listed = self.list_runs()
        if not listed:
            return None
        return self.get(str(listed[0]["run_id"]))
