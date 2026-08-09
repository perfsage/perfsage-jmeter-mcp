from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.env.detect import CommandRunner

REVEAL_IMAGE = "perfsage/reveal:latest"
_REVEAL_REPO = "https://github.com/perfsage/reveal"


@dataclass(frozen=True)
class RevealReport:
    available: bool
    output_dir: Path | None
    index_html: Path | None
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "output_dir": str(self.output_dir) if self.output_dir is not None else None,
            "index_html": str(self.index_html) if self.index_html is not None else None,
            "detail": self.detail,
        }


def build_argv(
    jtl: Path,
    output_dir: Path,
    image: str = REVEAL_IMAGE,
) -> list[str]:
    return [
        "docker",
        "run",
        "--rm",
        "-v",
        f"{jtl.parent}:/data",
        "-v",
        f"{output_dir}:/out",
        image,
        "--input",
        f"/data/{jtl.name}",
        "--output",
        "/out",
    ]


def generate(
    jtl: Path,
    output_dir: Path,
    *,
    runner: CommandRunner,
    image: str = REVEAL_IMAGE,
) -> RevealReport:
    argv = build_argv(jtl, output_dir, image=image)
    code, _stdout, stderr = runner(argv)

    if code == 127:
        return RevealReport(
            available=False,
            output_dir=None,
            index_html=None,
            detail=(
                "Docker or Reveal image is unavailable; install from "
                f"{_REVEAL_REPO} to enable JTL chart generation"
            ),
        )

    if code != 0:
        raise errors.AnalysisError(
            attempted="generate Reveal charts",
            failure=stderr.strip() or f"reveal docker run exited with code {code}",
            values={"exit_code": code, "stderr": stderr},
        )

    index_html = output_dir / "index.html"
    return RevealReport(
        available=True,
        output_dir=output_dir,
        index_html=index_html,
        detail="",
    )
