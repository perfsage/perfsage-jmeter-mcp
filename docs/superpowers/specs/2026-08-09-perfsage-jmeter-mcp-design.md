# PerfSage JMeter MCP — Design Specification

**Date:** 2026-08-09
**Status:** Approved
**Owner:** Aashish Bajpai (PerfSage)

## 1. Product Vision

`perfsage-jmeter-mcp` is a Model Context Protocol server that turns any LLM client (Cursor, Claude Desktop, CI agents) into an autonomous performance engineer. It removes the four things that make JMeter work slow and manual:

1. Environment setup failures (missing/incompatible Java, missing JMeter, missing plugins).
2. Manual correlation of dynamic values (tokens, session IDs, CSRF nonces).
3. Guesswork in workload modelling (how much load is "the right amount"?).
4. Disconnected client-side results and server-side telemetry.

It is the LLM entry point to the existing PerfSage ecosystem: [Reveal](https://github.com/perfsage/reveal) (JTL analysis, 29 charts), [perfsage-slo-reporter](https://github.com/perfsage/perfsage-slo-reporter) (SLO gate), and [SignalPilot](https://github.com/perfsage/signalpilot) (Kubernetes RCA).

**Brand line:** analysis, not dashboards. Every output ends in a verdict and a next action, and every latency claim is stated at p95/p99, never as an average.

## 2. Tech Stack Decision

Python 3.10+ with the official `mcp` SDK (FastMCP).

Rationale: the PerfSage ecosystem is Python (Reveal, SignalPilot, slo-ai-agents). A Python MCP server can call Reveal and SignalPilot in-process or by subprocess without a second runtime, ships to PyPI beside the rest of the brand, and matches the `from perfsage import SLOReporter` API surface already advertised on perfsage.com.

## 3. Architecture

```mermaid
flowchart TD
    subgraph LLM [LLM Client]
        Agent[Cursor / Claude / CI Agent]
    end

    subgraph Server [perfsage-jmeter-mcp]
        Router[FastMCP Tool Router]
        Env[Environment Engine - first check]
        Rec[Recorder - HAR / Playwright / OpenAPI]
        Cor[Correlation Engine]
        Gen[JMX Builder]
        Run[Execution Engine]
        Guard[Guardrails]
        Ana[Analytics - JTL / SLO / Reveal / SignalPilot]
    end

    subgraph Host [Host]
        Runtime[JDK + JMeter + plugins under ~/.perfsage]
        Docker[Docker fallback runner]
        K8s[Kubernetes cluster]
        Art[Artifacts - JTL / HTML / JSON]
    end

    Agent <-->|MCP stdio| Router
    Router --> Env
    Env --> Runtime
    Env -.fallback.-> Docker
    Router --> Rec --> Cor --> Gen --> Run
    Run --> Guard
    Run --> Runtime
    Run --> Art
    Router --> Ana
    Ana --> K8s
    Ana --> Art
```

## 4. Feature Modules

### Module 1 — Environment Engine (runs first, always)

Every tool that needs JMeter calls the environment gate before doing anything else.

Diagnoses:
- OS and CPU architecture (macOS arm64/x64, Linux x64/arm64, Windows).
- Java: `JAVA_HOME`, `java -version`, major version, vendor.
- JMeter: `JMETER_HOME`, `jmeter --version`, resolved version.
- Plugins: JARs present in `<jmeter>/lib/ext`.
- Docker availability as fallback.

Heals, in order of least invasive first:
| Condition | Action |
|---|---|
| Java missing, or major version outside 17-21 | Download Temurin JDK 21 to `~/.perfsage/jdk/`, use it for the JMeter process only. Never mutates the user's shell profile. |
| JMeter missing or below 5.6.3 | Download Apache JMeter 5.6.3 to `~/.perfsage/jmeter/apache-jmeter-5.6.3`, verify SHA-512 against the ASF checksum. |
| Plugins missing | Install `jmeter-plugins-manager` and required plugin set into `lib/ext` via `PluginsManagerCMD`. |
| Host provisioning impossible (no network, no write permission) | Fall back to Docker execution and report the fallback explicitly. |
| Neither possible | Raise with what was attempted, what failed, and the exact values seen. |

Required plugin set: `jpgc-casutg` (Ultimate/Stepping thread groups, needed by adaptive discovery), `jpgc-tst` (throughput shaping), `jpgc-json`, `jpgc-cmn`, `jpgc-dummy`.

Everything lives under `~/.perfsage/` and is idempotent: a second call after a successful heal is a no-op that returns `already_satisfied`.

### Module 2 — Recorder

Normalises three input sources into one `Flow` model (ordered list of `CapturedRequest`/`CapturedResponse`):
- HAR 1.2 files (from Chrome DevTools, Playwright, Charles).
- Playwright trace/network JSON captured live via the Playwright MCP.
- OpenAPI 3.x specs and Postman v2.1 collections (synthesised flows, no live traffic).

Filters static asset noise (images, fonts, CSS, JS, analytics beacons) by default so the generated script tests the application, not the CDN.

### Module 3 — Correlation Engine

For each response, index candidate dynamic values. For each later request, find values that came from an earlier response. Classify and emit the right extractor:

| Detected | Extractor emitted |
|---|---|
| JSON body value | JSON Extractor with JSONPath |
| HTML form hidden input / `name="csrf"` | Regular Expression Extractor |
| `Set-Cookie` header | Cookie Manager (no extractor needed) |
| `Authorization: Bearer <jwt>` | JSON Extractor on the login response + Header Manager reference |
| Value framed by stable literals | Boundary Extractor |

Rules: only correlate values that actually vary between two recordings of the same flow when two recordings are supplied; with a single recording, correlate values whose shape matches a dynamic-value signature (UUID, JWT, hex >= 16, base64 >= 20, opaque session key) and report a confidence score per candidate. Never silently correlate a value below the confidence floor — report it as a suggestion instead.

### Module 4 — JMX Builder

Emits Apache JMeter 5.6.3 compatible XML. Supported elements: Test Plan, Thread Group and `jpgc` Ultimate Thread Group, HTTP Request Defaults, Header Manager, Cookie Manager, Cache Manager, HTTP Sampler, Transaction Controller, JSON/Regex/Boundary Extractors, Response Assertion, CSV Data Set Config, User Defined Variables, Constant/Uniform timers, Backend Listener (wired to the PerfSage SLO Reporter when present).

Output must open cleanly in the JMeter GUI — validated by round-tripping through `jmeter -n -t <file> --? ` style plan load in tests.

### Module 5 — Execution Engine

Runs `jmeter -n -t plan.jmx -l results.jtl -e -o report/` with the environment resolved by Module 1, streaming JTL rows while the test runs.

Strategies:
- `fixed` — constant concurrency for a duration.
- `ramp` — linear ramp to target, then hold.
- `stress` — step increases with no upper bound until guardrails trip.
- `adaptive_discovery` — see Module 6.

Docker fallback runs the same plan in `justb4/jmeter` with the working directory mounted.

### Module 6 — Adaptive Workload Discovery

When the user has no workload profile, find one.

Algorithm: run steps of increasing concurrency. At each step, hold for `hold_seconds`, discard the first `warmup_seconds`, and record throughput, p95, p99, and error rate. Stop when any of:
- Throughput gain between consecutive steps falls below 5% while p95 rises above 1.5x the baseline step — the **knee**.
- Error rate exceeds the guardrail.
- Maximum steps reached.

Report the knee step, the saturation throughput, and a recommended sustained profile at 80% of knee concurrency. Optionally chain straight into a `fixed` run at that profile.

### Module 7 — Guardrails

Evaluated on the streaming JTL during every run. Abort and mark the run `aborted_by_guardrail` when, over a rolling window:
- error rate > threshold (default 5%),
- p95 > ceiling (default 5000 ms),
- consecutive 502/503/504 count exceeds threshold.

Guardrails are always on; they can be relaxed but not disabled without an explicit `i_understand_the_risk` flag.

### Module 8 — Analytics and Ecosystem Integration

- **JTL parser:** streaming CSV/XML JTL reader producing per-label and overall metrics: count, error %, avg, p50, p90, p95, p99, min, max, throughput, tail ratio (p99 / p50).
- **SLO evaluation:** reads `slo.properties` in the format used by `perfsage-slo-reporter` and returns per-SLO PASS/FAIL plus an overall verdict suitable for a CI gate.
- **Reveal integration:** invokes the Reveal Docker container against the JTL to produce the 29-chart HTML report when Docker is available; degrades to the built-in report when not.
- **SignalPilot integration:** given a namespace and the test's time window, invokes SignalPilot to produce ranked Kubernetes findings and merges them into the report so a latency knee is explained by the pod that throttled.
- **Report compiler:** one HTML report, one Markdown summary, one JSON gate artifact. The Markdown leads with the verdict.

### Module 9 — MCP Surface

Tools:
| Tool | Purpose |
|---|---|
| `ensure_environment` | Diagnose and heal Java/JMeter/plugins/Docker. Always safe to call. |
| `diagnose_environment` | Read-only version of the above. |
| `import_traffic` | HAR / Playwright trace / OpenAPI / Postman to normalised flow JSON. |
| `correlate_flow` | Detect dynamic values, return correlation report. |
| `generate_jmx` | Build a JMX from a correlated flow plus workload options. |
| `run_test` | Execute a JMX with a strategy and guardrails. |
| `discover_workload` | Adaptive knee-point discovery. |
| `analyze_results` | JTL to metrics, bottlenecks, tail-latency findings. |
| `evaluate_slo` | Gate results against `slo.properties`. |
| `correlate_with_signalpilot` | Merge Kubernetes RCA for the test window. |
| `compile_report` | Unified HTML + Markdown + JSON. |

Resources: `perfsage://env/status`, `perfsage://runs`, `perfsage://runs/{run_id}/summary`, `perfsage://runs/{run_id}/report`.

Prompts: `setup-perf-environment`, `record-and-script`, `find-capacity`, `explain-the-regression`.

## 5. Non-Goals

- No GUI. No hosted service. No proprietary result format.
- No modification of the user's shell profile, `JAVA_HOME`, or system package manager state.
- No load generation against a host the caller has not named explicitly.

## 6. Success Criteria

1. On a machine with the wrong Java version and no JMeter, `ensure_environment` produces a working runtime without sudo and without touching the user's shell.
2. A recorded login-then-action HAR produces a JMX that replays green on the first attempt, with the session token correlated automatically.
3. `discover_workload` on a rate-limited demo API reports a knee within 10% of the known limit.
4. Every report states p95 and p99, never an average alone.
5. `pytest` passes with no warnings, on Python 3.10 through 3.13.

## 7. Trademark

Apache JMeter is a trademark of the Apache Software Foundation. This project is an independent tool and is not affiliated with or endorsed by the ASF. The attribution appears in the README and in the MCP server description.
