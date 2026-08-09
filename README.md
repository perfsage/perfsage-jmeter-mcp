# PerfSage JMeter MCP

Self-healing JMeter environments, auto-correlated scripts, adaptive workload discovery, and SLO-aware analysis for LLM agents.

Performance analysis that ends in a verdict, not a dashboard.

## What it does

- **Self-healing environment** — diagnoses Java/JMeter/plugins and heals under `~/.perfsage` (Docker fallback when the host cannot be provisioned).
- **Record and auto-correlate** — import HAR / OpenAPI / Postman, detect dynamic values, emit extractors and Cookie Manager wiring.
- **Adaptive capacity discovery** — step concurrency until the throughput knee, then recommend a sustained profile at 80% of knee threads.
- **Always-on guardrails** — abort runs when error rate, p95, or gateway streaks breach thresholds (relaxable with an explicit risk acknowledgement).
- **SLO and Kubernetes-aware reporting** — gate JTLs against `slo.properties`, optionally merge SignalPilot RCA and Reveal charts, compile Markdown/HTML/JSON led by a PASS/WARN/FAIL verdict with p95 and p99.

## Install

```bash
uvx perfsage-jmeter-mcp
```

```bash
pip install perfsage-jmeter-mcp
```

## Connect it

Add to Cursor / Claude Desktop MCP config (see `examples/cursor-mcp.json`):

```json
{
  "mcpServers": {
    "perfsage-jmeter": {
      "command": "uvx",
      "args": ["perfsage-jmeter-mcp"]
    }
  }
}
```

## The first thing it does

Every tool that needs JMeter calls `ensure_environment` first. The gate walks this matrix:

| Condition | Action |
|---|---|
| Java missing, or major outside 17–21 | Download Temurin JDK 21 into `~/.perfsage/jdk/` and use it for the JMeter process only |
| JMeter missing or below 5.6.3 | Download Apache JMeter 5.6.3 into `~/.perfsage/jmeter/`, verify SHA-512 against the ASF checksum |
| Required plugins missing | Install Plugin Manager + `jpgc-casutg`, `jpgc-tst`, `jpgc-json`, `jpgc-dummy`, `perfsage-slo-reporter` into `lib/ext` |
| Host provisioning impossible (no network / no write) | Fall back to Docker (`justb4/jmeter`) and report the fallback |
| Neither native nor Docker works | Return a structured failure: what was attempted, what failed, and the values seen |

Nothing is installed outside `~/.perfsage`. No shell profile, system `JAVA_HOME`, or package manager state is touched.

## Tools

| Tool | Description |
|---|---|
| `ensure_environment` | Diagnose and heal Java/JMeter/plugins/Docker |
| `diagnose_environment` | Read-only readiness report |
| `import_traffic` | HAR / OpenAPI / Postman → normalised Flow |
| `correlate_flow` | Detect dynamic values; rewrite the flow with variables |
| `generate_jmx` | Build a JMeter 5.6.3 plan from a correlated flow + workload |
| `run_test` | Execute a plan with guardrails; stream JTL results |
| `discover_workload` | Adaptive knee-point discovery via `-Jperfsage.threads` |
| `analyze_results` | JTL → metrics, bottlenecks, p95/p99 findings |
| `evaluate_slo` | Gate results against `slo.properties` |
| `correlate_with_signalpilot` | Merge Kubernetes RCA for the test window |
| `compile_report` | Unified Markdown + HTML + JSON with a verdict |

## Example session

```
You: Set up the performance environment.
Agent: ensure_environment → ready=true, execution_mode=native, Java 21 + JMeter 5.6.3 under ~/.perfsage

You: Import tests/recorder/fixtures/login_flow.har and correlate it.
Agent: import_traffic → 4 application requests
       correlate_flow → csrf_token (regex), token (JSONPath), cart_id, SESSION cookie-managed

You: Generate a fixed workload at 20 threads for 120 seconds and write the plan.
Agent: generate_jmx → plan with ${__P(perfsage.threads,20)} / ${__P(perfsage.duration,120)}

You: Find capacity on this plan.
Agent: discover_workload → knee at N threads, recommend fixed at 0.8N; p95/p99 per step

You: Compile the report with examples/slo.properties.
Agent: compile_report → FAIL/PASS/WARN leading with p95 and p99, artifacts under ~/.perfsage/runs/<id>/report/
```

## Ecosystem

- [Reveal](https://github.com/perfsage/reveal) — JTL analysis and chart pack
- [SLO Reporter](https://github.com/perfsage/perfsage-slo-reporter) — SLO gate format and Backend Listener
- [SignalPilot](https://github.com/perfsage/signalpilot) — Kubernetes RCA for the test window
- [perfsage.com](https://perfsage.com)

## Development

```bash
uv run --python 3.12 --extra dev pytest
uv run --python 3.12 --extra dev ruff check .
uv run --python 3.12 --extra dev mypy perfsage_jmeter_mcp
```

End-to-end coverage (real JMeter runtime) lives in `tests/test_end_to_end.py` under the `e2e` marker.

## License

MIT

Apache JMeter is a trademark of the Apache Software Foundation. This project is an independent tool and is not affiliated with or endorsed by the ASF.
