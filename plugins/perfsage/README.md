# PerfSage agent pack

One plugin for Cursor and Claude Code. It bundles three MCP servers and four playbooks, so an agent can run a load test, compare it with the last release and explain the server side.

## What is inside

| Part | What it does |
|---|---|
| `perfsage-jmeter` MCP server | [PerfSage JMeter MCP](https://github.com/perfsage/perfsage-jmeter-mcp) (0.4.0 or later): imports traffic, correlates it, generates JMeter plans and Locust scripts, runs tests and reports. Started with `uvx`. |
| `signalpilot` MCP server | `signalpilot mcp` from [SignalPilot](https://github.com/perfsage/signalpilot): Kubernetes changes, issues and evidence for any time window. |
| `reveal` MCP server | `reveal mcp` from [Reveal](https://github.com/perfsage/reveal): runs, comparisons, load equivalence and trends from your local Reveal data. |
| `release-regression` skill | "Is this release slower than the last one, and why?" |
| `capacity-sizing` skill | "Capacity test and sizing." |
| `migration-parity` skill | "Prove parity when migrating JMeter to k6 or Locust." |
| `incident-to-load-test` skill | "Turn a production incident into a load test." |

> **Server availability.** The `signalpilot mcp` and `reveal mcp` commands ship in upcoming SignalPilot and Reveal releases. Until a server is installed, the client reports that it failed to start. The playbooks detect which tools are available and fall back to the `signalpilot` and `reveal` command-line tools and to JMeter MCP's own `correlate_with_signalpilot` and `compile_report`.

## Requirements

- [uv](https://docs.astral.sh/uv/) for `uvx` (JMeter MCP installs Java and JMeter itself when they are missing).
- Optional: `signalpilot` (1.1 or later) and `reveal` on `PATH` for the other two servers.

### Install SignalPilot

SignalPilot is published on PyPI as `perfsage-signalpilot`. The PyPI project named `signalpilot` is an unrelated tool, so do not install that. The playbooks need SignalPilot 1.1 or later (`--window` and `--format json`):

```bash
pipx install "perfsage-signalpilot>=1.1"
```

PyPI can lag behind a SignalPilot release; when it does, this command fails because no 1.1 version exists. Use one of these instead:

- Homebrew: `brew install perfsage/tap/signalpilot`
- krew, once SignalPilot is listed in the krew index: `kubectl krew install signalpilot`
- A binary or wheel from [GitHub releases](https://github.com/perfsage/signalpilot/releases)

If the binary is not on `PATH`, set `SIGNALPILOT_BIN`.

## Install in Claude Code

```text
/plugin marketplace add perfsage/perfsage-jmeter-mcp
/plugin install perfsage@perfsage
```

Run `/mcp` to see the three servers, and `/plugin` to enable or disable the pack. Claude Code namespaces the tools by plugin and server, for example `mcp__plugin_perfsage_perfsage-jmeter__run_test`.

To try a local checkout instead:

```bash
claude --plugin-dir ./plugins/perfsage
```

## Install in Cursor

Install **PerfSage** from the Cursor Marketplace once it is listed. A team admin can also import this repository as a team marketplace (Dashboard → Plugins & MCPs → New marketplace → Import from a repository); it carries `.cursor-plugin/marketplace.json`.

To try a local checkout, copy the plugin folder (Cursor skips symlinks that point outside the folder), then run **Developer: Reload Window**:

```bash
mkdir -p ~/.cursor/plugins/local
cp -R plugins/perfsage ~/.cursor/plugins/local/perfsage
```

Open **Customize** to check that the three MCP servers and four skills are listed.

## Connect Reveal to a shared hub

The bundled `reveal` server reads local Reveal data. To talk to a team Reveal server, run `reveal mcp --url URL --token TOKEN` as your own server entry, keeping the token in an environment variable rather than in the file:

```json
{
  "mcpServers": {
    "reveal-hub": {
      "command": "reveal",
      "args": ["mcp", "--url", "https://reveal.example.com", "--token", "${REVEAL_TOKEN}"]
    }
  }
}
```

Put it in `.mcp.json` (Claude Code) or `.cursor/mcp.json` (Cursor). Claude Code expands `${REVEAL_TOKEN}` from your environment; in Cursor, write `${env:REVEAL_TOKEN}`. Reveal's MCP server is read-only by default. Tools that change state (`set_run_metadata`, `abort_run`) need a token with the matching scope, and the playbooks only call them when you ask.

## Environment variables

JMeter MCP reads these when they are set:

| Variable | Used for |
|---|---|
| `REVEAL_URL`, `REVEAL_TOKEN` | Uploading results to a Reveal server from `compile_report` |
| `REVEAL_BIN` | Path to the `reveal` binary (otherwise `PATH`, then Docker) |
| `SIGNALPILOT_BIN` | Path to the `signalpilot` CLI |
| `SIGNALPILOT_PROMETHEUS_URL` | Read by SignalPilot; needed for windows that ended more than five minutes ago |

Generated Locust scripts read recorded credentials from `PERFSAGE_SECRET_*` variables, and unresolved inputs from `PERFSAGE_VAR_*` variables. The script names any that are missing when it starts. Locust's `--host` replaces only the origin of the first recorded request. Requests to any other recorded origin go to `PERFSAGE_ORIGIN_2`, `PERFSAGE_ORIGIN_3` and so on, which default to the recorded origins.

## License

MIT. Apache JMeter is a trademark of the Apache Software Foundation. This project is not affiliated with or endorsed by the ASF.
