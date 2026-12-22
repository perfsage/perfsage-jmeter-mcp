# Publishing `perfsage-jmeter-mcp`

## CI

Every push/PR to `main` runs [`.github/workflows/ci.yml`](../.github/workflows/ci.yml):

- pytest on Python 3.10 / 3.11 / 3.12
- ruff on 3.12
- `uv build` + `twine check`

## PyPI release

[`.github/workflows/publish.yml`](../.github/workflows/publish.yml) publishes to **https://pypi.org/p/perfsage-jmeter-mcp** when a GitHub Release is published.

1. Bump `version` in `pyproject.toml` (and keep the git tag identical: `v0.2.0` ↔ `0.2.0`).
2. Merge to `main`.
3. Create a GitHub Release for tag `vX.Y.Z` (or `gh release create vX.Y.Z --generate-notes`).
4. The publish workflow builds and uploads via **Trusted Publishing** (OIDC). No `PYPI_TOKEN` secret is required once configured.

### One-time PyPI trusted publisher setup

The first `v0.2.0` publish failed with `invalid-publisher` until this is configured.

1. Sign in at https://pypi.org as the `perfsage` project owner.
2. Open https://pypi.org/manage/account/publishing/ → **Add a new pending publisher** (project does not exist yet):
   - PyPI Project Name: `perfsage-jmeter-mcp`
   - Owner: `perfsage`
   - Repository: `perfsage-jmeter-mcp`
   - Workflow name: `publish.yml`
   - Environment name: `pypi`
3. GitHub environment `pypi` is already created on the repo.
4. Re-run the failed publish workflow (or `gh release delete v0.2.0 && gh release create v0.2.0 …`, or Actions → Publish to PyPI → `confirm=publish`).

Alternative: create a PyPI API token and add GitHub Actions secret `PYPI_API_TOKEN`, then we can switch the workflow to token auth.

### Manual dispatch

Actions → **Publish to PyPI** → Run workflow with `confirm=publish` (same trusted publisher).

### Local smoke (before tagging)

```bash
uv build
uvx twine check dist/*
uv pip install --force-reinstall dist/*.whl
perfsage-jmeter-mcp --help   # or: python -m perfsage_jmeter_mcp --help
```

## Directories and the agent pack

These steps come after the PyPI release, because each listing points at the published package.

### Official MCP Registry

`server.json` describes the PyPI package as `io.github.perfsage/perfsage-jmeter-mcp`. The registry checks ownership in two ways:

- The `<!-- mcp-name: io.github.perfsage/perfsage-jmeter-mcp -->` line in `README.md`, which PyPI shows as the package description.
- A GitHub login with access to the `perfsage` organisation.

Keep `version` in `server.json` (top level and package) equal to the PyPI version; `tests/test_registry_metadata.py` checks it against the vendored schema.

```bash
mcp-publisher validate        # schema and registry rules, no publish
mcp-publisher login github
mcp-publisher publish
```

### Glama

`glama.json` names the maintainers who can claim the server on glama.ai; Glama needs it for repositories owned by an organisation.

### Smithery

Smithery no longer reads a repository file: `smithery.yaml` is retired, and listings are added from its website. There is nothing to commit.

### Agent pack (Cursor and Claude Code)

`plugins/perfsage` is the plugin. `.claude-plugin/marketplace.json` and `.cursor-plugin/marketplace.json` at the repository root list it. Keep the plugin `version` fields equal to the package version (`tests/test_agent_pack.py` checks them).

- Claude Code: once the pack is on the default branch, `/plugin marketplace add perfsage/perfsage-jmeter-mcp` works with no further step. `claude plugin validate .` and `claude plugin validate ./plugins/perfsage` check both manifests.
- Cursor: submit the repository on the Cursor Marketplace publish page; every plugin is reviewed before listing.
