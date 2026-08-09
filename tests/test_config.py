from __future__ import annotations

from pathlib import Path

from perfsage_jmeter_mcp import config


def test_default_paths_live_under_dot_perfsage_in_home() -> None:
    paths = config.PerfSagePaths.default()

    assert paths.root == Path.home() / ".perfsage"
    assert paths.jdk == paths.root / "jdk"
    assert paths.jmeter == paths.root / "jmeter"
    assert paths.plugins == paths.root / "plugins"
    assert paths.runs == paths.root / "runs"
    assert paths.cache == paths.root / "cache"


def test_ensure_creates_every_managed_directory(tmp_path: Path) -> None:
    paths = config.PerfSagePaths.for_root(tmp_path / "managed")

    paths.ensure()

    for directory in (paths.root, paths.jdk, paths.jmeter, paths.plugins, paths.runs, paths.cache):
        assert directory.is_dir()


def test_ensure_is_idempotent(tmp_path: Path) -> None:
    paths = config.PerfSagePaths.for_root(tmp_path / "managed")
    paths.ensure()

    paths.ensure()

    assert paths.root.is_dir()


def test_pinned_versions_match_the_spec() -> None:
    assert config.JMETER_VERSION == "5.6.3"
    assert config.JMETER_DIR_NAME == "apache-jmeter-5.6.3"
    assert config.JDK_FEATURE_VERSION == 21
    assert list(config.SUPPORTED_JAVA_RANGE) == [17, 18, 19, 20, 21]
    assert config.REQUIRED_PLUGINS == (
        "jpgc-casutg", "jpgc-tst", "jpgc-json", "jpgc-dummy", "perfsage-slo-reporter"
    )
