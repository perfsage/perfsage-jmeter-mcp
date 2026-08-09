from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

JMETER_VERSION: str = "5.6.3"
JMETER_DIR_NAME: str = "apache-jmeter-5.6.3"
JDK_FEATURE_VERSION: int = 21
SUPPORTED_JAVA_RANGE: range = range(17, 22)
REQUIRED_PLUGINS: tuple[str, ...] = (
    "jpgc-casutg",
    "jpgc-tst",
    "jpgc-json",
    "jpgc-dummy",
    "perfsage-slo-reporter",
)
DEFAULT_ERROR_RATE_THRESHOLD: float = 0.05
DEFAULT_P95_CEILING_MS: float = 5000.0
DEFAULT_GATEWAY_ERROR_STREAK: int = 20


@dataclass(frozen=True)
class PerfSagePaths:
    """Managed filesystem paths for PerfSage artifacts."""

    root: Path

    @property
    def jdk(self) -> Path:
        return self.root / "jdk"

    @property
    def jmeter(self) -> Path:
        return self.root / "jmeter"

    @property
    def plugins(self) -> Path:
        return self.root / "plugins"

    @property
    def runs(self) -> Path:
        return self.root / "runs"

    @property
    def cache(self) -> Path:
        return self.root / "cache"

    @classmethod
    def default(cls) -> PerfSagePaths:
        return cls(root=Path.home() / ".perfsage")

    @classmethod
    def for_root(cls, root: Path) -> PerfSagePaths:
        return cls(root=root)

    def ensure(self) -> None:
        for directory in (self.root, self.jdk, self.jmeter, self.plugins, self.runs, self.cache):
            directory.mkdir(parents=True, exist_ok=True)
