# 94. Repository migration

Canon lives at
[`mathisarends/fastapi-canon`](https://github.com/mathisarends/fastapi-canon).
It moved there from `mathisarends/canon`, and the former
`mathisarends/fastapi_canon` URL redirects to it. The package name and Python
imports never changed.

## Release evidence

Old releases stay where they were published:

| Releases | Location |
| --- | --- |
| Standalone Canon through 0.4.0 | [`fastapi_canon` releases](https://github.com/mathisarends/fastapi_canon/releases), including the original `v0.4.0` tag |
| Canon 0.5.0 to 0.8.1 and the separate transports | [`canon` releases](https://github.com/mathisarends/canon/releases) with tags, workflow runs and artifacts |
| Unified Canon from 0.10.0 | [`fastapi_canon` releases](https://github.com/mathisarends/fastapi_canon/releases) with `fastapi-canon-v` tags |

Do not move tags or recreate old artifacts. Resume an earlier publication from its
original repository, run and artifacts. The changelogs of the predecessors are in
the [historical snapshot](https://github.com/mathisarends/fastapi_canon/tree/21c74910ea7304cb136af7bfb3953dcafcc2325d/docs/history).

## Source history

| Source | Commit |
| --- | --- |
| Imported `canon/main` | [`64b9aca`](https://github.com/mathisarends/canon/commit/64b9aca2798c8f0359351d896ea2953e25a5e19e) |
| Former standalone `fastapi_canon/main` | [`f275d31`](https://github.com/mathisarends/fastapi_canon/commit/f275d3129671296bc9565155e641488e77d42074) |
| Single-distribution consolidation | [PR 18](https://github.com/mathisarends/canon/pull/18) |

The migration kept both histories without rewriting commits.

## Cutover

Canon 0.10.0 was the first release from this repository, on 2026-11-01. The
[release record](93-releases.md#current-versions) links its evidence.

PyPI's Trusted Publisher for `fastapi-canon` must match the repository:

| Field | Value |
| --- | --- |
| Owner | `mathisarends` |
| Repository | `fastapi-canon` |
| Workflow filename | `release.yml` |
| Environment | `pypi` |

The GitHub environment `pypi` only deploys from `main`. Verify these fields before
the next publication, because a [dry run](93-releases.md#dispatch-a-dry-run) does
not test the connection to PyPI. Remove the former `canon` publisher once no
recovery depends on it.
