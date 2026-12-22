# Changelog

## 0.3.0

### Fixed

- `correlate_with_signalpilot` failed on every call. It now uses the SignalPilot 1.1 CLI (`--window`, `--format json`), passes the kube context through `SIGNALPILOT_KUBE_CONTEXT`, and raises on any contract mismatch instead of returning no findings.
- `compile_report(use_reveal=true)` never produced output. It now runs `reveal analyze --json` with a native binary or the `aashu3201/reveal` image.
- A command timeout was reported as "not installed" (exit 127); it is now exit 124 and raises.
- `discover_workload` runs record their time window, so they can be correlated.
- `__version__` matches the package version.

- `compile_report` no longer aborts when SignalPilot, Reveal or the upload fails; the section reads FAILED and `integration_failures` flags it beside the verdict.
- A tool that cannot be executed (permissions, directory, wrong architecture) is a structured error (exit 126); subprocess output is decoded as UTF-8 on every platform.
- The Docker fallback works with Windows drive-letter paths and with Apple's container runtime, and removes its container after a timeout.
- A degraded SignalPilot analysis with no findings is reported as incomplete.

- Process stderr appears once in errors and reports, stripped of ANSI codes, with obvious secrets redacted and capped at about 2,000 characters (no `values.stderr`).
- Failure text is quoted as inline code in Markdown reports.
- An unwritable Reveal output path is a structured error; `,` or `"` in a JTL path that also has a colon is rejected for Docker; non-numeric extra Reveal config keys are ignored.
- A degraded SignalPilot result with no findings says so in `detail`.

### Added

- `REVEAL_TOKEN` bearer authentication for uploads.

- `deployment` parameter on `correlate_with_signalpilot`.
- Regressions, source coverage, degraded state and analysis window in reports.
- `REVEAL_BIN` and optional `REVEAL_URL` upload.

### Changed (breaking)

- SignalPilot >= 1.1 is required for Kubernetes correlation.
- `kubernetes.findings[].evidence` and `.remediation` are now lists of strings.
- `reveal.output_dir` and `reveal.index_html` are replaced by the analysis summary, `analysis_path` and `report_url`.
- Correlating a run with no recorded time window is an error.
