# Architecture

`perfsage-jmeter-mcp` is a FastMCP stdio server that turns an LLM client into an autonomous performance engineer. Side effects are confined; analysis and scripting are pure transforms over recorded traffic and JTLs.

## Module map

| Package | Role |
|---|---|
| `perfsage_jmeter_mcp.config` | Pinned versions, paths under `~/.perfsage`, guardrail defaults |
| `perfsage_jmeter_mcp.errors` | Typed error hierarchy with attempted/failure/values |
| `perfsage_jmeter_mcp.env` | Detect + provision Java/JMeter/plugins/Docker |
| `perfsage_jmeter_mcp.recorder` | HAR / OpenAPI / Postman → `Flow` |
| `perfsage_jmeter_mcp.correlator` | Dynamic-value detection and extractors |
| `perfsage_jmeter_mcp.generator` | Workload profiles + JMX XML builder |
| `perfsage_jmeter_mcp.runner` | Process launch, guardrails, adaptive discovery |
| `perfsage_jmeter_mcp.analytics` | JTL summary, SLO gate, bottlenecks, Reveal, SignalPilot, report |
| `perfsage_jmeter_mcp.server` | FastMCP tools, resources, prompts, run store |

## System diagram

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

## Data flow: HAR → verdict

1. **Import** — `import_traffic` normalises a HAR (or OpenAPI/Postman) into a frozen `Flow` of `CapturedRequest` / `CapturedResponse`, filtering static assets by default.
2. **Correlate** — `correlate_flow` indexes dynamic shapes (UUID, JWT, hex, cookies, …), emits extractors above the confidence floor, rewrites later requests to `${var}`, and marks Set-Cookie names as cookie-managed.
3. **Generate** — `generate_jmx` emits a JMeter 5.6.3 plan with HTTP Defaults, Cookie Manager when needed, samplers, extractors, assertions, and thread/duration as `${__P(perfsage.threads,N)}` / `${__P(perfsage.duration,N)}` so discovery can override load without regenerating XML.
4. **Execute** — `run_test` / `discover_workload` call `ensure_environment`, launch native or Docker JMeter, stream the JTL into always-on guardrails, and record metadata under `~/.perfsage/runs/`.
5. **Analyze** — `analyze_results` streams the CSV JTL into per-label and overall metrics (always p95 + p99). `evaluate_slo` gates against `slo.properties`. Optional SignalPilot / Reveal enrichments attach Kubernetes RCA (SignalPilot >= 1.1 JSON envelope) and a Reveal analysis.
6. **Verdict** — `compile_report` builds Markdown/HTML/JSON led by FAIL (SLO or critical finding) → WARN (high finding) → PASS (p95/p99/throughput/samples).

## Side-effect boundary

Network downloads, plugin installs, process launches, and external CLI invocations live **only** in:

- `env/downloader.py` — HTTP fetch, archive extract, checksum verify
- `env/plugins.py` — Plugin Manager install + JAR manifest repair
- `runner/executor.py` — JMeter / Docker process lifecycle
- `analytics/signalpilot.py` — SignalPilot subprocess
- `analytics/reveal.py` — Reveal subprocess / Docker, optional upload to `REVEAL_URL`

Everything else (detect probes aside from read-only `java -version` / `jmeter --version`, correlation, JMX generation, JTL math, report rendering) is free of durable host mutation.
