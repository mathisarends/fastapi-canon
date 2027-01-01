# Releases

[PyPI](https://pypi.org/project/fastapi-canon/) lists the published versions. Each
[GitHub Release](https://github.com/mathisarends/fastapi-canon/releases) holds the notes,
wheel, sdist and manifest.

## Prepare a version

1. Before 1.0, a breaking change needs the next minor version. Write its migration under
   `### Breaking changes`.
2. Update `pyproject.toml`, `fastapi_canon/_version.py`, self-pins, the reference service
   range, `uv.lock` and the README and guide installs. Replace Git sources
   with the published package bounds when available.
3. [Regenerate the committed clients](development.md#regenerate-clients) with their manifests.
4. Run the [release checks](development.md#verify-release-artifacts) and the validation below.
5. Merge to `main` and wait for `ci.yml` on that commit.

```console
uv run --locked python scripts/release.py validate --package fastapi-canon --version NEXT_VERSION
```

## Dispatch a dry run

```console
gh workflow run release.yml --repo mathisarends/fastapi-canon --ref main -f package=fastapi-canon -f version=NEXT_VERSION -f dry_run=true
gh run list --repo mathisarends/fastapi-canon --workflow release.yml --limit 10
```

Download `release-fastapi-canon-VERSION` within 90 days for the artifacts and notes.

## Publish when explicitly authorized

Date the changelog section as `## VERSION - YYYY-MM-DD`, commit it and pass CI again. Then:

```console
gh workflow run release.yml --repo mathisarends/fastapi-canon --ref main -f package=fastapi-canon -f version=NEXT_VERSION -f dry_run=false
```

Verify the PyPI install and hashes, the `fastapi-canon-vVERSION` tag and the GitHub Release.

## Resume a failed release

Allow two minutes each for PyPI to expose the hashes and the version to installers.
If verification still fails, check the logs before rerunning. Stop on a hash mismatch.

```console
gh run rerun RUN_ID --failed --repo mathisarends/fastapi-canon
```

- Rerun failed jobs in the original run. Upload only missing original files.
- Never rebuild a published version or move a tag.
- A source fix needs a new commit, CI and a new dry run.
- Leave workflows unchanged until publication finishes.

## Publisher setup

PyPI's Trusted Publisher must match these values. A dry run does not test them.

| Field | Value |
| --- | --- |
| Owner | `mathisarends` |
| Repository | `fastapi-canon` |
| Workflow | `release.yml` |
| Environment | `pypi`, which deploys from `main` only |
