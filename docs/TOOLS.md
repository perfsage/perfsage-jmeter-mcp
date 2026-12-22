# Tools

Each tool returns `{"ok": true, ...}` on success or `{"ok": false, "error": {type, attempted, failure, values}}` on failure. Examples below were captured from a real local invocation against the package fixtures and a provisioned `~`-style root (`/tmp/perfsage-smoke`).

---

## `diagnose_environment`

Read-only environment diagnosis. No downloads.

**Parameters:** none

**Example call:** `diagnose_environment()`

**Example response:**

```json
{
  "ok": true,
  "platform": { "system": "darwin", "arch": "aarch64" },
  "java": {
    "present": true,
    "home": "/tmp/perfsage-smoke/jdk/current",
    "executable": "/tmp/perfsage-smoke/jdk/current/bin/java",
    "major": 21,
    "supported": true,
    "detail": "openjdk version \"21.0.12\" 2026-07-21 LTS"
  },
  "jmeter": {
    "present": true,
    "home": "/tmp/perfsage-smoke/jmeter/apache-jmeter-5.6.3",
    "executable": "/tmp/perfsage-smoke/jmeter/apache-jmeter-5.6.3/bin/jmeter",
    "version": "5.6.3",
    "supported": true,
    "detail": "managed: /tmp/perfsage-smoke/jmeter/apache-jmeter-5.6.3/bin/jmeter (rc=0)"
  },
  "plugins": {
    "installed": [
      "jpgc-casutg",
      "jpgc-tst",
      "jpgc-json",
      "jpgc-dummy",
      "perfsage-slo-reporter"
    ],
    "missing": [],
    "ext_dir": "/tmp/perfsage-smoke/jmeter/apache-jmeter-5.6.3/lib/ext"
  },
  "docker_available": false,
  "ready": true,
  "problems": []
}
```

---

## `ensure_environment`

Diagnose and heal the local JMeter runtime.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `allow_download` | bool | `true` | When false, skip downloads and only reuse existing managed installs |
| `force_docker` | bool | `false` | When true and Docker is available, set `execution_mode=docker` even if native is ready; fails closed if Docker is missing |

**Example call:** `ensure_environment(allow_download=true, force_docker=false)`

**Example response:**

```json
{
  "ok": true,
  "ready": true,
  "execution_mode": "native",
  "actions": [
    {
      "component": "java",
      "action": "already_satisfied",
      "detail": "Java 21 at /tmp/perfsage-smoke/jdk/current"
    },
    {
      "component": "jmeter",
      "action": "already_satisfied",
      "detail": "JMeter 5.6.3 at /tmp/perfsage-smoke/jmeter/apache-jmeter-5.6.3"
    },
    {
      "component": "plugins",
      "action": "already_satisfied",
      "detail": "All plugins present: jpgc-casutg, jpgc-tst, jpgc-json, jpgc-dummy, perfsage-slo-reporter"
    }
  ],
  "report": {
    "platform": { "system": "darwin", "arch": "aarch64" },
    "java": {
      "present": true,
      "home": "/tmp/perfsage-smoke/jdk/current",
      "executable": "/tmp/perfsage-smoke/jdk/current/bin/java",
      "major": 21,
      "supported": true,
      "detail": "openjdk version \"21.0.12\" 2026-07-21 LTS"
    },
    "jmeter": {
      "present": true,
      "home": "/tmp/perfsage-smoke/jmeter/apache-jmeter-5.6.3",
      "executable": "/tmp/perfsage-smoke/jmeter/apache-jmeter-5.6.3/bin/jmeter",
      "version": "5.6.3",
      "supported": true,
      "detail": "managed: /tmp/perfsage-smoke/jmeter/apache-jmeter-5.6.3/bin/jmeter (rc=0)"
    },
    "plugins": {
      "installed": [
        "jpgc-casutg",
        "jpgc-tst",
        "jpgc-json",
        "jpgc-dummy",
        "perfsage-slo-reporter"
      ],
      "missing": [],
      "ext_dir": "/tmp/perfsage-smoke/jmeter/apache-jmeter-5.6.3/lib/ext"
    },
    "docker_available": false,
    "ready": true,
    "problems": []
  }
}
```

---

## `import_traffic`

Import HAR, OpenAPI, or Postman into a normalised Flow.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `source_path` | str | required | Path to the traffic document |
| `kind` | str | `"auto"` | `auto` \| `har` \| `openapi` \| `postman` |
| `base_url` | str \| null | `null` | Override base URL for OpenAPI |
| `include_static` | bool | `false` | Keep images/CSS/JS/fonts when true |

**Example call:** `import_traffic(source_path="tests/recorder/fixtures/login_flow.har", kind="har")`

**Example response (truncated to request index/URL):**

```json
{
  "ok": true,
  "request_count": 4,
  "flow": {
    "name": "login_flow",
    "source": "har",
    "requests": [
      { "index": 0, "method": "GET", "url": "https://shop.perfsage.test/login" },
      { "index": 1, "method": "POST", "url": "https://shop.perfsage.test/api/auth/login" },
      { "index": 2, "method": "GET", "url": "https://shop.perfsage.test/api/cart?session_id=550e8400-e29b-41d4-a716-446655440000" },
      { "index": 3, "method": "POST", "url": "https://shop.perfsage.test/api/cart/c-9931/checkout" }
    ]
  }
}
```

---

## `correlate_flow`

Detect dynamic values and rewrite the flow with JMeter variables.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `flow` | object | required | Flow JSON from `import_traffic` |
| `confidence_floor` | float | `0.6` | Minimum confidence to auto-correlate |

**Example call:** `correlate_flow(flow=<imported.flow>, confidence_floor=0.6)`

**Example response (first two correlations):**

```json
{
  "ok": true,
  "report": {
    "correlations": [
      {
        "variable": "csrf_token",
        "value": "8f14e45fceea167a5a36dedd4bea2543",
        "source_index": 0,
        "target_indexes": [1],
        "extractor": {
          "kind": "regex",
          "variable": "csrf_token",
          "expression": "name=\"csrf_token\"\\s+value=\"([^\"]+)\"",
          "match_number": 1,
          "default_value": "NOT_FOUND",
          "scope": "body"
        },
        "confidence": 0.95,
        "kind": "hex",
        "locations": ["body"]
      },
      {
        "variable": "token",
        "value": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.7Hn3",
        "source_index": 1,
        "target_indexes": [2, 3],
        "extractor": {
          "kind": "json",
          "variable": "token",
          "expression": "$.token",
          "match_number": 1,
          "default_value": "NOT_FOUND",
          "scope": "body"
        },
        "confidence": 0.99,
        "kind": "jwt",
        "locations": ["header:Authorization"]
      }
    ],
    "cookie_managed": ["SESSION"],
    "suggestions": []
  },
  "flow": {
    "name": "login_flow",
    "sample_body": "{\"user\":\"demo\",\"pass\":\"demo\",\"csrf_token\":\"${csrf_token}\"}"
  }
}
```

---

## `generate_jmx`

Build an Apache JMeter 5.6.3 plan from a correlated flow and workload. Every sampler keeps the scheme, host and port of its recorded URL, and the plan has no host override. To test another environment, change the URLs in the flow before you generate the plan.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `flow` | object | required | Correlated flow JSON |
| `correlation_report` | object | required | Report from `correlate_flow` |
| `workload` | object | required | `{strategy, threads, duration_seconds, ...}` |
| `output_path` | str \| null | `null` | Defaults under `~/.perfsage/runs/` |

**Example call** (flow/report truncated from `login_flow.har` after `correlate_flow`; two of four requests/correlations shown):

```json
{
  "flow": {
    "name": "login_flow",
    "source": "har",
    "requests": [
      {
        "index": 0,
        "method": "GET",
        "url": "https://shop.perfsage.test/login",
        "headers": { "Accept": "text/html" },
        "query": {},
        "body": null,
        "mime_type": null,
        "response": {
          "status": 200,
          "headers": { "Content-Type": "text/html" },
          "body": "<html><body><form><input type=\"hidden\" name=\"csrf_token\" value=\"8f14e45fceea167a5a36dedd4bea2543\"></…",
          "mime_type": "text/html"
        },
        "started_at": 1705312800.0
      },
      {
        "index": 1,
        "method": "POST",
        "url": "https://shop.perfsage.test/api/auth/login",
        "headers": { "Content-Type": "application/json" },
        "query": {},
        "body": "{\"user\":\"demo\",\"pass\":\"demo\",\"csrf_token\":\"${csrf_token}\"}",
        "mime_type": "application/json",
        "response": {
          "status": 200,
          "headers": {
            "Content-Type": "application/json",
            "Set-Cookie": "SESSION=abc123; Path=/"
          },
          "body": "{\"token\":\"eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.7Hn3\",\"session_id\":\"550e8400-e29b-41d4-a716-446655440…",
          "mime_type": "application/json"
        },
        "started_at": 1705312801.0
      }
    ]
  },
  "correlation_report": {
    "correlations": [
      {
        "variable": "csrf_token",
        "value": "8f14e45fceea167a5a36dedd4bea2543",
        "source_index": 0,
        "target_indexes": [1],
        "extractor": {
          "kind": "regex",
          "variable": "csrf_token",
          "expression": "name=\"csrf_token\"\\s+value=\"([^\"]+)\"",
          "match_number": 1,
          "default_value": "NOT_FOUND",
          "left_boundary": "",
          "right_boundary": "",
          "scope": "body"
        },
        "confidence": 0.95,
        "kind": "hex",
        "locations": ["body"]
      },
      {
        "variable": "token",
        "value": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.7Hn3",
        "source_index": 1,
        "target_indexes": [2, 3],
        "extractor": {
          "kind": "json",
          "variable": "token",
          "expression": "$.token",
          "match_number": 1,
          "default_value": "NOT_FOUND",
          "left_boundary": "",
          "right_boundary": "",
          "scope": "body"
        },
        "confidence": 0.99,
        "kind": "jwt",
        "locations": ["header:Authorization"]
      }
    ],
    "cookie_managed": ["SESSION"],
    "suggestions": []
  },
  "workload": {
    "strategy": "fixed",
    "threads": 2,
    "duration_seconds": 5,
    "ramp_up_seconds": 0,
    "loops": -1
  },
  "output_path": "/tmp/plan.jmx"
}
```

**Example response:**

```json
{
  "ok": true,
  "path": "/tmp/plan.jmx",
  "jmx": "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<jmeterTestPlan version=\"1.2\" properties=\"5.0\" jmeter=\"5.6.3\">..."
}
```

Plans larger than 200_000 characters return `jmx_truncated: true` instead of inline `jmx`.

---

## `generate_locust`

Build a runnable [Locust](https://locust.io) locustfile from the same correlated flow, correlation report and workload as `generate_jmx`.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `flow` | object \| str | required | Correlated flow JSON or the `flow_path` from `correlate_flow` |
| `correlation_report` | object | required | Report from `correlate_flow` |
| `workload` | object | required | Same schema as `generate_jmx`; `throughput_rpm` is rejected |
| `output_path` | str \| null | `null` | Defaults to `~/.perfsage/runs/locust-*/locustfile.py` |

**What the file contains:**

- **Requests:** one Locust request per flow request, named like the JMX sampler (`POST /api/auth/login`), so results from both tools line up per label in Reveal. A request fails when the status differs from the recorded 2xx status (otherwise 200).
- **Correlation:** extractors are replayed from the correlation report (JSON path, regex, boundary; body or headers). A value that is not found takes the extractor's default and fails that request with `correlation <name> not found`. Cookies are kept by the Locust session.
- **Load:** a `LoadTestShape` built from the workload: fixed and ramp (users and spawn rate), stress (steps of 10 % every `ramp_up_seconds`) and burst. Locust stops when the last stage ends, so the file needs no `-u`, `-r` or `-t` flags. `think_time_ms` is slept before each request. As in the JMX, `loops` (when not `-1`) stops each user after that many iterations for fixed and ramp, while stress and burst users repeat the flow until the last stage ends.
- **Wire format:** query strings go out exactly as recorded, as the JMX sends them (`hello%20world` stays `hello%20world`). JSON bodies that carry variables are rebuilt with `json.dumps`, so values with quotes or backslashes keep them valid. `br` and `zstd` are removed from a recorded `Accept-Encoding`, because Locust cannot decode them without optional packages.
- **Secrets:** a value is treated as a credential when its field has a credential name (password, token, secret, API key, session, PIN, …). Names that only describe a credential are excluded, either by their last word (`token_type`, `auth_method`, `password_policy`) or because they name a plain key (`sort_key`, `primary_key`, `public_key`). Credentials are found in:
  - Authorization, API-key and other credential headers.
  - Credential fields in query strings and in form, multipart, JSON and XML/SOAP bodies, including CDATA. In JSON, everything under a credential key is covered (list items and numbers too), except fields that only describe it.
  - Credential-named string arguments written inline in a GraphQL `query` inside a JSON body.
  - The password in URL user info, which is sent as basic auth.
  - JWTs anywhere.

  Each secret is replaced by a `PERFSAGE_SECRET_<NAME>` environment variable. A secret of 8 or more characters is also found where it is copied: as another whole value (a `confirm` field, an echoed header, which gets its own variable naming the secret it copies), inside other text, or percent-encoded (re-encoded the same way at run time). Shorter copies are left alone, because short values such as `name` or `password` collide with ordinary data; a field whose name does not mark it as a credential is not scrubbed either. A JSON body with NaN, Infinity or numbers such as `1e999` is kept byte for byte, as the JMX sends it, with its secrets replaced in place. Recorded `Cookie` headers are dropped; the session collects its own cookies. Unresolved `${name}` inputs (for example OpenAPI path parameters) become `PERFSAGE_VAR_<NAME>`. The file fails at start, naming every missing variable.
- **Hosts:** `--host` replaces `HOST`, the origin of the first request, and nothing else. Each other recorded origin gets a `PERFSAGE_ORIGIN_<n>` variable, listed in `origin_env` and in the file's docstring, that defaults to the recorded origin. Origins are numbered in order of first appearance, starting at 2 (`HOST` is the first). A value that is not `http(s)://host[:port]` with a port from 1 to 65535 stops the file at start. Set those variables to send the other requests elsewhere; until you do, they go to the recorded hosts.

**Example call:** the same `flow` and `correlation_report` as the `generate_jmx` example, with:

```json
{
  "workload": {
    "strategy": "ramp",
    "threads": 50,
    "ramp_up_seconds": 25,
    "duration_seconds": 300,
    "think_time_ms": 1000
  },
  "output_path": "/tmp/locustfile.py"
}
```

**Example response** (`locustfile` omitted):

```json
{
  "ok": true,
  "path": "/tmp/locustfile.py",
  "required_env": [
    {
      "name": "PERFSAGE_SECRET_PASS",
      "description": "\"pass\" in the body of POST /api/auth/login",
      "secret": true
    }
  ],
  "origin_env": [],
  "command": "locust -f /tmp/locustfile.py --headless",
  "next_action": "Set PERFSAGE_SECRET_PASS in the environment, then run: locust -f /tmp/locustfile.py --headless. --host replaces https://shop.perfsage.test only."
}
```

The generated file declares the load as data, for example `STAGES = [(300, 50, 2.0)]` (end second, users, spawn rate) and `THINK_TIME_SECONDS = 1.0`. Files larger than 200_000 characters return `locustfile_truncated: true` instead of inline `locustfile`. Locust itself is not a dependency of this package; install it where the test runs (`pip install locust`).

---

## `edit_jmx`

Apply structured edits to an existing single-ThreadGroup `.jmx` and write a **new** plan by default. The LLM translates natural-language asks into `operations[]`.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `plan_path` | str | required | Source `.jmx` |
| `operations` | list[object] | required | Ordered edit ops (see below) |
| `output_path` | str \| null | `null` | Defaults to `~/.perfsage/runs/edit-<id>/plan.jmx` |
| `overwrite` | bool | `false` | Required to replace `plan_path` in place |

**Ops:** `set_workload`, `change_method`, `set_path`, `set_header`, `set_body`, `rename_sampler`, `wrap_loop`, `wrap_while`, `add_jsr223`.

Selectors use exactly one of `name` / `index` / `name_regex`, plus optional `match` (`first`\|`all`).

**Workload strategies:** `fixed`, `ramp`, `stress`, `burst` (`burst_threads`, `burst_duration_seconds`, `burst_start_seconds`). Burst emits Ultimate Thread Group.

**Example call** (burst + wrap a checkout while cart has items + force GET→POST):

```json
{
  "plan_path": "/tmp/plan.jmx",
  "operations": [
    {
      "op": "set_workload",
      "workload": {
        "strategy": "burst",
        "threads": 20,
        "duration_seconds": 1200,
        "burst_threads": 100,
        "burst_duration_seconds": 300,
        "burst_start_seconds": 600
      }
    },
    {
      "op": "wrap_while",
      "condition": "${cart_count}>0",
      "max_loops": 25,
      "name_regex": ".*checkout.*"
    },
    {
      "op": "change_method",
      "method": "POST",
      "match": "all",
      "from_method": "GET"
    }
  ],
  "output_path": "/tmp/plan-burst.jmx"
}
```

**Example response:**

```json
{
  "ok": true,
  "path": "/tmp/plan-burst.jmx",
  "summary": "set_workload strategy=burst threads=20; wrap_while …; change_method → POST …",
  "ops_applied": ["set_workload strategy=burst threads=20", "wrap_while …", "change_method → POST (N sampler(s))"],
  "next_action": "Call run_test with plan_path=/tmp/plan-burst.jmx (or edit_jmx again for further changes).",
  "jmx": "<?xml version=\"1.0\" encoding=\"UTF-8\"?>…"
}
```

JSR223 scripts (`add_jsr223`, default language `groovy`; `beanshell` alias) run inside JMeter — cap 32 KiB; no sandbox.

---

## `run_test`

Execute a JMX with always-on guardrails. Calls `ensure_environment` first.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `plan_path` | str | required | Path to the `.jmx` |
| `guardrails` | object \| null | defaults | Thresholds; loose bounds need `acknowledged_risk` / `i_understand_the_risk` |
| `properties` | object \| null | `{}` | Passed as `-Jkey=value` |
| `generate_html_report` | bool | `true` | JMeter `-e -o` HTML report directory |
| `timeout_seconds` | float \| null | `3600` | Wall-clock timeout |

**Example call:** `run_test(plan_path="/tmp/health.jmx", generate_html_report=false, timeout_seconds=60)`

**Example response:**

```json
{
  "ok": true,
  "run_id": "run-20260809-161145-292f",
  "status": "completed",
  "execution_mode": "native",
  "results_path": "/tmp/perfsage-smoke/runs/run-20260809-161145-292f/results.jtl",
  "summary": {
    "overall": {
      "label": "overall",
      "count": 7340,
      "error_rate": 0.0,
      "p95_ms": 1.0,
      "p99_ms": 22.0,
      "throughput_rps": 2449.9332443257676
    }
  },
  "provisioning": { "ready": true, "execution_mode": "native" }
}
```

---

## `discover_workload`

Find a capacity knee by stepping concurrency via `-Jperfsage.threads`. Calls `ensure_environment` first. The plan must use `${__P(perfsage.threads,...)}` / `${__P(perfsage.duration,...)}`.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `plan_path` | str | required | Path to the `.jmx` |
| `discovery` | object \| null | defaults | Adaptive ladder config (see fields below) |
| `guardrails` | object \| null | defaults | Same as `run_test` |

`discovery` object fields (`DiscoveryConfig`):

| Name | Type | Default | Description |
|---|---|---|---|
| `start_threads` | int | `5` | Threads for the first step |
| `step_threads` | int | `5` | Thread increment per step |
| `max_threads` | int | `200` | Hard ceiling on concurrency |
| `max_steps` | int | `12` | Maximum ladder steps |
| `hold_seconds` | int | `60` | Per-step hold (`-Jperfsage.duration`) |
| `warmup_seconds` | int | `15` | Warmup inside each hold (must be `< hold_seconds`) |
| `throughput_gain_floor` | float | `0.05` | Min relative throughput gain before a plateau can be declared |
| `latency_multiplier` | float | `1.5` | p95 ceiling vs baseline p95 used with the gain floor for knee detection |

**Example call:**

```json
{
  "plan_path": "/tmp/health.jmx",
  "discovery": {
    "start_threads": 1,
    "step_threads": 1,
    "max_threads": 2,
    "max_steps": 2,
    "hold_seconds": 3,
    "warmup_seconds": 0,
    "throughput_gain_floor": 0.05,
    "latency_multiplier": 1.5
  }
}
```

**Example response:**

```json
{
  "ok": true,
  "steps": [
    {
      "step": 0,
      "threads": 1,
      "throughput_rps": 2419.74479516454,
      "p95_ms": 1.0,
      "p99_ms": 22.0,
      "error_rate": 0.0,
      "status": "completed"
    },
    {
      "step": 1,
      "threads": 2,
      "throughput_rps": 4074.7913188647744,
      "p95_ms": 1.0,
      "p99_ms": 28.0,
      "error_rate": 0.0,
      "status": "completed"
    }
  ],
  "knee": null,
  "stop_reason": "max_threads",
  "saturation_throughput_rps": 4074.7913188647744,
  "recommended": null,
  "verdict": "No saturation knee found; peak throughput 4074.7913188647744 req/s with p95 1.0 ms and p99 28.0 ms (stop_reason=max_threads).",
  "run_id": "discover-20260809-161201-b762",
  "provisioning": { "ready": true, "execution_mode": "native" },
  "results_path": "/tmp/perfsage-smoke/runs/discover-20260809-161201-b762-step-1/results.jtl"
}
```

---

## `analyze_results`

Summarise a JTL and rank bottleneck findings at p95/p99.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `results_path` | str | required | Path to CSV JTL |

**Example call:** `analyze_results(results_path="tests/analytics/fixtures/sample_results.jtl")`

**Example response (truncated):**

```json
{
  "ok": true,
  "summary": {
    "overall": {
      "label": "overall",
      "count": 10,
      "errors": 1,
      "error_rate": 0.1,
      "avg_ms": 684.0,
      "p50_ms": 215.0,
      "p95_ms": 2907.499999999995,
      "p99_ms": 4581.500000000001,
      "throughput_rps": 1.1111111111111112,
      "tail_ratio": 21.3093023255814,
      "duration_seconds": 9.0
    }
  },
  "findings": [
    {
      "severity": "critical",
      "category": "error_endpoint",
      "label": "GET /api/cart",
      "message": "GET /api/cart error_rate=0.5 exceeds threshold 0.01",
      "evidence": {
        "p95_ms": 347.5,
        "p99_ms": 349.5,
        "error_rate": 0.5
      }
    },
    {
      "severity": "high",
      "category": "slow_endpoint",
      "label": "GET /login",
      "message": "GET /login p95=4267.999999999998 ms (p99=4853.5999999999985 ms) exceeds slow threshold 1000.0 ms"
    }
  ]
}
```

---

## `evaluate_slo`

Gate JTL results against an `slo.properties` file.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `results_path` | str | required | Path to CSV JTL |
| `slo_path` | str | required | Path to SLO properties |

**Example call:** `evaluate_slo(results_path="tests/analytics/fixtures/sample_results.jtl", slo_path="tests/analytics/fixtures/slo.properties")`

**Example response:**

```json
{
  "ok": true,
  "passed": false,
  "compliance_pct": 16.7,
  "summary": "SLO gate failed: compliance 16.7% (1/6 passed)",
  "results": [
    {
      "definition": { "scope": "global", "metric": "p95", "comparator": "<=", "threshold": 250.0 },
      "observed": 2907.499999999995,
      "passed": false,
      "message": "global p95=2907.499999999995 <= 250.0 (failed)"
    },
    {
      "definition": { "scope": "global", "metric": "throughput", "comparator": ">=", "threshold": 0.5 },
      "observed": 1.1111111111111112,
      "passed": true,
      "message": "global throughput=1.1111111111111112 >= 0.5 (passed)"
    }
  ]
}
```

---

## `correlate_with_signalpilot`

Merge Kubernetes RCA from SignalPilot for a recorded run window.

**Requires SignalPilot >= 1.1** (`pipx install "perfsage-signalpilot>=1.1"` or `brew install perfsage/tap/signalpilot`; not the unrelated `signalpilot` PyPI project). When the CLI is missing, returns `available=false` (not an error). SignalPilot 1.0 returns an upgrade error.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `run_id` | str | required | Run recorded by `run_test` or `discover_workload` |
| `namespace` | str | required | Kubernetes namespace |
| `context` | str \| null | `null` | Kube context, passed as `SIGNALPILOT_KUBE_CONTEXT` |
| `deployment` | str \| null | `null` | Limit the analysis to one deployment |

**Environment:** `SIGNALPILOT_BIN`, `SIGNALPILOT_KUBECONFIG`, `SIGNALPILOT_PROMETHEUS_URL`. Windows that ended more than a few minutes ago need Prometheus.

**Invocation:** `signalpilot analyze <namespace> --window START..END --format json --run-id <run_id> [--deployment NAME]`

**Example call:** `correlate_with_signalpilot(run_id="run-7", namespace="shop", context="staging")`

**Example response (illustrative values, truncated):**

```json
{
  "ok": true,
  "available": true,
  "namespace": "shop",
  "schema": "perfsage.signalpilot.analysis/1.0",
  "signalpilot_version": "1.1.0",
  "run_id": "run-7",
  "window": { "start": "2026-12-22T14:00:00Z", "end": "2026-12-22T14:30:00Z", "step_s": 15 },
  "findings": [
    {
      "severity": "high",
      "title": "CPU throttling on api",
      "resource": "Pod/api-1",
      "confidence": 0.92,
      "evidence": ["prometheus/cpu_throttled [high] Pod/api-1 at 2026-12-22T14:05:00Z: 83% of CPU periods throttled (value=0.83)"],
      "remediation": ["Raise the CPU limit: kubectl set resources deploy/api --limits=cpu=2"]
    }
  ],
  "regressions": [{ "metric": "latency_p95", "before_mean": 120.0, "after_mean": 300.0, "pct_change": 1.5, "z_score": 4.2, "is_regression": true }],
  "source_coverage": [{ "source": "kube_api", "status": "skipped", "detail": "current-state source" }],
  "degraded": false,
  "collection_errors": [],
  "detail": ""
}
```

`pct_change` is a fraction (`1.5` = +150%). A response that does not match the `analysis/1.x` contract is an `AnalysisError` naming the field. A degraded analysis with no findings is reported as incomplete, not as a clean result.

---

## `compile_report`

Compile Markdown/HTML/JSON artifacts with a verdict-led summary.

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `run_id` | str | required | Previously recorded run |
| `slo_path` | str \| null | `null` | Optional SLO file |
| `namespace` | str \| null | `null` | Optional SignalPilot namespace |
| `use_reveal` | bool | `false` | Add a Reveal analysis (see below) |
| `use_knee_results` | bool | `false` | For discovery runs, report on the knee step |

**Example call:** `compile_report(run_id="doc-sample-1", slo_path="tests/analytics/fixtures/slo.properties")`

**Example response:**

```json
{
  "ok": true,
  "verdict": "FAIL: 5 SLO(s) breached — global p95=2907.499999999995 <= 250.0 (failed)",
  "paths": {
    "markdown": "/tmp/perfsage-smoke/runs/doc-sample-1/report/report.md",
    "html": "/tmp/perfsage-smoke/runs/doc-sample-1/report/report.html",
    "json": "/tmp/perfsage-smoke/runs/doc-sample-1/report/report.json"
  },
  "report": {
    "run_id": "doc-sample-1",
    "summary": { "overall": { "p95_ms": 2907.499999999995, "p99_ms": 4581.500000000001 } }
  }
}
```

### Reveal analysis (`use_reveal=true`)

Needs either:

- the `reveal` binary (2.x) from [releases](https://github.com/perfsage/reveal/releases), found via `REVEAL_BIN`, `PATH`, `~/.local/bin`, `/usr/local/bin` or `/opt/homebrew/bin`; or
- Docker, which runs `aashu3201/reveal:latest analyze` with the JTL bind-mounted read-only (`--mount`; a path containing `,` or `"` is rejected). A container still running at the timeout is removed.

With neither, `report.reveal.available` is `false` and `detail` says how to install. Global `p99` and `error_rate` SLOs from `slo_path` become `--p99-ms` / `--error-rate-pct`; the p90 objective stays at Reveal's default (1000 ms), so Reveal's verdict can differ from the MCP verdict and does not change it.

`report.reveal` holds `engine`, `verdict`, `slo_pass`, `slo_config`, `breached_labels`, `kpis` (p50/p90/p95/p99, error rate %, throughput, samples), `warmup_seconds`, `knee`, `analysis_path` (raw JSON under the run's `report/reveal/`) and `report_url`.

Set `REVEAL_URL` to also upload the JTL to a running Reveal server (`POST /api/uploads/upload`); `report_url` links to it. The upload is independent of the local analysis.

**`REVEAL_TOKEN`** (optional): an API token with the `ingest` scope (`rvl_…`, Reveal 2.1; `reveal token create --name mcp --scope ingest`), sent as `Authorization: Bearer <token>`. It is never written to reports or error values. HTTP 401/403 reads `token missing or lacks ingest scope`. Do not combine it with credentials in `REVEAL_URL`, and use `https` for a server that is not on this machine.

### Integration failures

`compile_report` always delivers the JTL analysis and SLO verdict. If SignalPilot, the Reveal analysis or the upload fails, that section reads `FAILED` with `attempted`, `failure` and `values` (not the same as "not installed", which reads `Unavailable`), and the failure is flagged beside the verdict:

```json
{
  "verdict": "PASS: …",
  "integration_failures": [
    { "integration": "Reveal upload", "attempted": "upload JTL to Reveal", "failure": "…", "values": { "host": "reveal.local" } }
  ]
}
```

The same detail is in `report.kubernetes.failure`, `report.reveal.failure` and `report.reveal.upload_error`. The verdict does not include failed integrations, so CI gates should also check `integration_failures`. The standalone `correlate_with_signalpilot` tool returns `ok: false` instead.
