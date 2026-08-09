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
