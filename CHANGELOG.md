# Changelog

## 0.3.0

### Fixed

- `correlate_with_signalpilot` failed on every call. It now uses the SignalPilot 1.1 CLI (`--window`, `--format json`), passes the kube context through `SIGNALPILOT_KUBE_CONTEXT`, and raises on any contract mismatch instead of returning no findings.
- `compile_report(use_reveal=true)` never produced output. It now runs `reveal analyze --json` with a native binary or the `aashu3201/reveal` image.
- A command timeout was reported as "not installed" (exit 127); it is now exit 124 and raises.
- `discover_workload` runs record their time window, so they can be correlated.
- `__version__` matches the package version.

### Added

- `deployment` parameter on `correlate_with_signalpilot`.
- Regressions, source coverage, degraded state and analysis window in reports.
- `REVEAL_BIN` and optional `REVEAL_URL` upload.

### Changed (breaking)

- SignalPilot >= 1.1 is required for Kubernetes correlation.
- `kubernetes.findings[].evidence` and `.remediation` are now lists of strings.
- `reveal.output_dir` and `reveal.index_html` are replaced by the analysis summary, `analysis_path` and `report_url`.
- Correlating a run with no recorded time window is an error.
