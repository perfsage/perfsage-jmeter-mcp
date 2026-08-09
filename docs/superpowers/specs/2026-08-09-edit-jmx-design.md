# edit_jmx design (2026-08-09)

## Intent

Agents often already have a `.jmx` (or just generated one) and need to change workload or structure without re-recording. `edit_jmx` applies a list of typed operations and writes a **new** plan file by default.

Orchestration: `import_traffic` → `correlate_flow` → `generate_jmx` → **`edit_jmx`** → `run_test`.

## Decisions

- Structured `operations[]` only (LLM translates natural language).
- v1 scope: workload + sampler/controller/script edits on a **single** ThreadGroup plan.
- Write new file by default; `overwrite=true` required to replace `plan_path`.
- Engine: surgical ElementTree edit (not regenerate-from-Flow, not full third-party AST).

## MCP contract

```text
edit_jmx(plan_path, operations, output_path=null, overwrite=false)
→ { ok, path, summary, ops_applied, next_action [, jmx|jmx_truncated] }
```

Default output: `~/.perfsage/runs/edit-<id>/plan.jmx`.

### Selectors

Exactly one of `name` | `index` | `name_regex`. Optional `match`: `first` (default) or `all`. Multi-match without `all` → error.

### Operations

| op | Fields |
|---|---|
| `set_workload` | `workload` (`fixed`/`ramp`/`stress`/`burst`) |
| `change_method` | `method`, selector or `match: all` |
| `set_path` | `path`, selector |
| `set_header` | `header`, `value`, selector |
| `set_body` | `body`, selector |
| `rename_sampler` | `new_name`, selector |
| `wrap_loop` | `loops`, selector |
| `wrap_while` | `condition`, `max_loops` (default 100), selector |
| `add_jsr223` | `script`, `language` (default `groovy`; `beanshell` alias), `placement` (`before`/`after`/`child`), selector |

### Burst workload

- `threads` (baseline), `duration_seconds` (total), `burst_threads`, `burst_duration_seconds`, `burst_start_seconds`
- Prefer Ultimate Thread Group (`kg.apc.jmeter.threads.UltimateThreadGroup`); fallback SteppingThreadGroup with warning in `summary`.

`set_workload` replaces the TG element in place and **preserves** the TG `hashTree` children.

## Fail-closed

- Empty ops; unknown op/keys; bad selector; 0 matches; ambiguous matches
- Multiple thread groups / unsupported shape → `ScriptGenerationError`
- Overwrite without flag → error
- JSR223 script size cap 32 KiB; scripts run inside JMeter (documented)

## Package layout

`perfsage_jmeter_mcp/editor/` — `models`, `load`, `tree`, `apply`, `ops/*`.
