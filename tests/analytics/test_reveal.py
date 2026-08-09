from __future__ import annotations

from pathlib import Path

from perfsage_jmeter_mcp.analytics import reveal


def test_argv_mounts_the_jtl_directory_and_the_output_directory(tmp_path: Path) -> None:
    argv = reveal.build_argv(tmp_path / "results.jtl", tmp_path / "out")

    assert argv[:3] == ["docker", "run", "--rm"]
    assert f"{tmp_path}:/data" in argv
    assert "/data/results.jtl" in argv


def test_missing_docker_or_image_degrades_with_a_pointer_to_the_repo(tmp_path: Path) -> None:
    def runner(argv: list[str]) -> tuple[int, str, str]:
        return 127, "", "docker: command not found"

    report = reveal.generate(tmp_path / "r.jtl", tmp_path / "out", runner=runner)

    assert report.available is False
    assert "github.com/perfsage/reveal" in report.detail


def test_successful_generation_points_at_the_index_html(tmp_path: Path) -> None:
    output = tmp_path / "out"
    output.mkdir()

    def runner(argv: list[str]) -> tuple[int, str, str]:
        (output / "index.html").write_text("<html></html>")
        return 0, "done", ""

    report = reveal.generate(tmp_path / "r.jtl", output, runner=runner)

    assert report.available is True
    assert report.index_html == output / "index.html"
