from __future__ import annotations

import json
import os
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.env.detect import CommandRunner

_SIGNALPILOT_REPO = "https://github.com/perfsage/signalpilot"


def _ms_to_iso(ms: int) -> str:
    return (
        datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


@dataclass(frozen=True)
class KubernetesFinding:
    title: str
    confidence: float
    resource: str
    evidence: str
    remediation: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "confidence": self.confidence,
            "resource": self.resource,
            "evidence": self.evidence,
            "remediation": self.remediation,
        }


@dataclass(frozen=True)
class SignalPilotReport:
    available: bool
    namespace: str
    window_start_ms: int
    window_end_ms: int
    findings: tuple[KubernetesFinding, ...]
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "namespace": self.namespace,
            "window_start_ms": self.window_start_ms,
            "window_end_ms": self.window_end_ms,
            "findings": [finding.to_dict() for finding in self.findings],
            "detail": self.detail,
        }


def _candidate_bins() -> Sequence[Path]:
    return (
        Path.home() / ".local" / "bin" / "signalpilot",
        Path("/usr/local/bin/signalpilot"),
        Path("/opt/homebrew/bin/signalpilot"),
    )


def resolve_signalpilot_bin() -> str:
    env_bin = os.environ.get("SIGNALPILOT_BIN", "").strip()
    if env_bin:
        return env_bin
    which = shutil.which("signalpilot")
    if which:
        return which
    for candidate in _candidate_bins():
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return "signalpilot"


def build_argv(
    namespace: str,
    start_ms: int,
    end_ms: int,
    *,
    context: str | None = None,
) -> list[str]:
    argv = [
        resolve_signalpilot_bin(),
        "analyze",
        "--namespace",
        namespace,
        "--since",
        _ms_to_iso(start_ms),
        "--until",
        _ms_to_iso(end_ms),
        "--output",
        "json",
    ]
    if context is not None:
        argv.extend(["--context", context])
    return argv


def parse_signalpilot_json(payload: str) -> tuple[KubernetesFinding, ...]:
    try:
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise errors.AnalysisError(
            attempted="parse SignalPilot JSON",
            failure="payload is not valid JSON",
            values={"error": str(exc)},
        ) from exc

    if not isinstance(data, dict) or "findings" not in data:
        return ()

    raw_findings = data["findings"]
    if not isinstance(raw_findings, list):
        return ()

    findings: list[KubernetesFinding] = []
    for item in raw_findings:
        if not isinstance(item, dict):
            continue
        findings.append(
            KubernetesFinding(
                title=str(item.get("title", "")),
                confidence=float(item.get("confidence", 0.0)),
                resource=str(item.get("resource", "")),
                evidence=str(item.get("evidence", "")),
                remediation=str(item.get("remediation", "")),
            )
        )
    return tuple(findings)


def correlate(
    namespace: str,
    start_ms: int,
    end_ms: int,
    *,
    runner: CommandRunner,
    context: str | None = None,
) -> SignalPilotReport:
    argv = build_argv(namespace, start_ms, end_ms, context=context)
    code, stdout, stderr = runner(argv)

    if code == 127:
        return SignalPilotReport(
            available=False,
            namespace=namespace,
            window_start_ms=start_ms,
            window_end_ms=end_ms,
            findings=(),
            detail=(
                "SignalPilot is not installed; install from "
                f"{_SIGNALPILOT_REPO} to enable Kubernetes RCA correlation "
                "(or set SIGNALPILOT_BIN to the absolute CLI path)"
            ),
        )

    if code != 0:
        raise errors.AnalysisError(
            attempted="correlate with SignalPilot",
            failure=stderr.strip() or f"signalpilot exited with code {code}",
            values={"exit_code": code, "stderr": stderr},
        )

    findings = parse_signalpilot_json(stdout)
    return SignalPilotReport(
        available=True,
        namespace=namespace,
        window_start_ms=start_ms,
        window_end_ms=end_ms,
        findings=findings,
        detail="",
    )
