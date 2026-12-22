# Changelog

## [0.4.0] - Unreleased

### Breaking

- Sample labels of correlated path segments changed from the value JMeter expanded at run time to the variable name: 0.3 wrote one label per value (`POST /api/cart/c-1234/checkout`, `POST /api/cart/c-5678/checkout`, …), 0.4 writes one label (`POST /api/cart/{cart_id}/checkout`). Plans generated with 0.4 do not match per-label baselines from 0.3 plans for those requests; regenerate the baseline run with 0.4 before comparing labels, for example in Reveal.
- `generate_jmx`, `generate_locust` and the other workload inputs reject an unknown `strategy` (allowed: fixed, ramp, stress, burst). Before, an unknown strategy silently built a standard thread group.

### Added

- `generate_locust` turns the flow, correlation report and workload used for `generate_jmx` into a runnable Locust locustfile.
  - Request names match the JMX samplers.
  - Correlation extractors (JSON path, regex, boundary) and cookies are replayed.
  - Think time and loops carry over as in the JMX, and users and spawn rate come from a `LoadTestShape`: fixed, ramp, stress and burst.
  - Query strings are sent exactly as the JMX sends them, never re-encoded.
  - Recorded credentials are replaced by `PERFSAGE_SECRET_*` environment variables, which the tool returns as `required_env`. A value counts as a credential when its field has a credential name (password, token, API key, …); names that only describe one (`token_type`, `auth_method`, `sort_key`) do not count. Such values are found in:
    - headers and query strings
    - form, multipart, JSON and XML bodies (including CDATA)
    - inline GraphQL arguments in a JSON `query`
    - the password in URL user info
    - JWTs anywhere.

    Copies of a credential of 8 or more characters are replaced too, whether whole, inside other text or percent-encoded. Not scrubbed: shorter copies inside other text, values whose field name does not mark them as credentials, and GraphQL arguments outside a JSON body.
  - `--host` replaces the first request's origin. Every other recorded origin is read from a `PERFSAGE_ORIGIN_<n>` variable, numbered by first appearance and returned as `origin_env`, that defaults to the recorded origin.
  - JSON bodies with NaN, Infinity or out-of-range numbers are sent byte for byte as recorded, like the JMX.
  - Every recorded value is written as a Python literal in a single substitution pass, so traffic cannot inject code into the file.
- The PerfSage agent pack (`plugins/perfsage`), one plugin for Cursor and Claude Code. It bundles the JMeter, SignalPilot and Reveal MCP servers and four playbooks:
  - release regression
  - capacity and sizing
  - JMeter to k6/Locust migration parity
  - incident to load test

  Marketplace manifests are at the repository root.
- `server.json` for the official MCP Registry (`io.github.perfsage/perfsage-jmeter-mcp`) and `glama.json` for Glama.

### Fixed

- A query that comes from the URL (a HAR entry with an empty `queryString`, or a Postman request) is kept as written. Before, it was decoded, so `?q=a%26b` was sent as `q=a&b` by the generated JMX.
- A correlated path segment in a sampler name (`POST /api/cart/${cart_id}/checkout`) was expanded by JMeter at run time, so every value got its own label. Sample labels now show the segment as `{cart_id}`; the same label is used in Locust scripts.
- `compile_report(use_reveal=true)` gave Reveal the raw JTL, in which every request of a generated plan appears twice (once more as its transaction controller), so Reveal counted each request twice. Reveal now gets a copy without those rows, in the run's `report/reveal/` folder, for analysis and upload.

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
