# 25. Check feature structure

Structure checks are opt-in and never import the app.

```console
fastapi-canon rules
fastapi-canon explain naming/router-name
fastapi-canon check structure src --select naming/router-name --fail-on warning
fastapi-canon check structure src --select routing
fastapi-canon check structure src --select errors/prefer-error-preset --fail-on note
fastapi-canon check structure src --select ALL --ignore layout/empty-layer
```

```text
src/app/features/jobs/presentation/router.py:3: naming/router-name [warning] Rename 'job_router' to 'router' and update imports.
```

## Select rules

```toml
# fastapi-canon.toml
[checks.structure]
select = ["architecture", "layout", "naming"]
ignore = ["layout/empty-layer"]
```

Mix rules and groups. `ignore` wins.

```toml
[checks.structure]
select = [
    "naming/router-name",
    "naming/feature-name",
    "layout/router-location",
    "errors/mapping-namespace",
    "errors/prefer-error-preset",
    "routing/mcp-binding",
    "routing/missing-parameter-annotation",
    "routing/missing-return-annotation",
    "routing/pydantic-return-model",
    "redundancy/response-class",
    "redundancy/operation-id",
]
```

`ALL` selects every rule.

```toml
[checks.structure]
select = ["ALL"]
```

| Rule | Write |
| --- | --- |
| `errors/mapping-namespace` | `from . import errors` and `raises=[errors.NOT_FOUND]` |
| `errors/prefer-error-declaration` | `raises=` for business errors, `http_statuses=` for [normalized HTTP exceptions](02-errors.md#keep-fastapis-responses). FastAPI's `responses=` does not count. |
| `errors/prefer-error-preset` | `NotFound(JobMissing)` for 404, `Conflict(JobTaken, code="duplicate_job")` for 409. See [presets](02-errors.md#define-an-error). |
| `injection/prefer-static-provider` | `jobs = provide(SqlJobs, provides=Jobs)` if it forwards every constructor dependency, including defaults |
| `settings/prefer-canon-settings` | [`fastapi_canon.integrations.settings.Settings`](16-logging.md#protect-application-events) registers secrets automatically. Keep `SettingsConfigDict`. |
| `routing/mcp-binding` | `mcp = router.mcp` and `@mcp.tool()` |
| `routing/missing-parameter-annotation` (error) | Type parameters even with defaults. Avoid `Any`. |
| `routing/missing-return-annotation` (error) | Annotate results even with `response_model=`. Use `-> None` with `status_code=204` for empty responses. |
| `routing/pydantic-return-model` (error) | Return a Pydantic model or list of models for HTTP JSON. Non-JSON `Response` subclasses and 204 are exempt. |
| `routing/prefer-buffered-body` | [`Annotated[bytes, BinaryBody(...)]`](08-file-transfers.md#raw-bodies) for joined streams with `max_body_size=` |
| `routing/undocumented-response-header` | [`CanonResponse.binary(..., headers=[...])`](08-file-transfers.md#downloads) for headers you send |
| `redundancy/response-class` | `@router.get("/")` when `JSONResponse` is the default |
| `redundancy/operation-id` | `@router.get("/", name="list")` for `jobs.list` on `Router(namespace="jobs")` |
| `redundancy/shared-raises` | `Router(raises=[errors.UNAVAILABLE])` when every operation declares it |
| `redundancy/path-prefix` | `Router(prefix="/jobs")`, `@router.get("")` and `@router.get("/{job_id}")` |
| `redundancy/transport-raises`, `redundancy/raises-group` | `raises=_CREATE_ERRORS` on each transport or handler |

```python
# presentation/schemas.py
from pydantic import BaseModel


class Job(BaseModel):
    id: int
```

```python
# presentation/router.py
from .schemas import Job


@router.get("/")
async def list_jobs(limit: int = 20) -> list[Job]:
    return await load_jobs(limit)
```

## Customize selected rules

Rule settings override group settings. Neither enables a rule.

```toml
[checks.structure]
select = ["ALL"]
ignore = ["naming/feature-name"]
roots = ["src"]
reference-roots = ["../shared/src"]  # resolve types without checking them
features = ["app.features"]
fail-on = "warning"
require-complete = true

[checks.structure.rules]
architecture = "error"
naming = "warning"
"naming/router-name" = { severity = "error", name = "router" }
"layout/generic-module" = { severity = "note", names = ["utils", "helpers"] }

[checks.structure.layout]
presentation = "api"
infrastructure = "infra"

[[checks.structure.per-file-ignores]]
rules = ["layout/router-location"]
paths = ["src/app/features/legacy/**"]
reason = "External callers import the router from legacy.routes."
```

| Group | Checks |
| --- | --- |
| `naming` | Sole module-level router, feature and background group, repeated module names |
| `layout` | Feature entry point, layers, declaration locations, empty layers and module/package conflicts |
| `architecture` | Layer imports, framework boundaries, public feature imports and cycles |
| `routing` | Inline contracts, router choice, [MCP binding](12-mcp.md#a-tool), handler types, JSON models, 204 responses, joined bodies and headers |
| `errors` | Exception and mapping locations, mapping names and imports, matching presets, unused mappings and HTTP exceptions without Canon declarations |
| `injection` | Service construction, dependencies and forwarding providers |
| `settings` | Direct subclasses of `pydantic_settings.BaseSettings` |
| `redundancy` | Repeated gates, mappings, paths, response classes, operation IDs and other HTTP defaults |
| `composition` | Registration of features, routers (including `Worker(routers=...)`), providers, [`Tables(...)`](09-database.md) and background groups |

Use `[tool.fastapi-canon.checks.structure]` in `pyproject.toml`. Paths start at the configuration
directory. Without `roots`, Canon checks `src/` or, if missing, that directory.
In `per-file-ignores`, `*` matches within one path segment and `**` spans directories.

## Grow a feature

Only `features/<name>/feature.py` is required. Override parent packages with `features`.
Each needs a Python module within the source roots. Rename layers under `checks.structure.layout`.

```text
jobs/
  feature.py
  domain/             entities.py, repository.py, errors.py
  application/        service.py, ports.py, errors.py
  infrastructure/     provider.py, repository.py, models.py
  presentation/       router.py, schemas.py, mapper.py, gates.py, errors.py, background.py
```

Keep `jobs/__init__.py` empty. Share names through a literal `__all__` list or tuple
in each layer's `__init__.py`.

| Importing layer | Allowed layers in another feature |
| --- | --- |
| Domain | `domain` |
| Application | `domain`, `application` |
| Infrastructure | `domain`, `application` |
| Presentation | `domain`, `application`, `presentation` |

```python
# jobs/domain/__init__.py
from .entities import Job

__all__ = ["Job"]


# alarms/domain/entities.py
from app.features.jobs.domain import Job
```

Infrastructure and deeper modules stay private. Layer rules cover re-exports.

Keep mappings in `presentation/errors.py` or re-export them from `presentation/errors/__init__.py`. Drop the `_ERROR` suffix.

```python
# presentation/errors.py
from fastapi_canon.error import NotFound

from app.features.jobs.application import JobMissing

NOT_FOUND = NotFound(JobMissing)
```

```python
# presentation/router.py
from . import errors


@router.get("/{job_id}", raises=[errors.NOT_FOUND])
async def get(job_id: int) -> Job: ...
```

```python
# jobs/presentation/__init__.py
from .errors import NOT_FOUND as JOB_NOT_FOUND

__all__ = ["JOB_NOT_FOUND"]


# alarms/presentation/router.py
from app.features.jobs.presentation import JOB_NOT_FOUND
```

Keep related services together or replace `service.py` with `services/`.

```python
# application/services/scheduling.py
class SchedulingService: ...


# application/services/execution.py
class ExecutionService: ...


# application/__init__.py
from .services.execution import ExecutionService
from .services.scheduling import SchedulingService

__all__ = ["ExecutionService", "SchedulingService"]
```

Use `routers/`, `providers/`, `repositories/`, `mappers/` and `backgrounds/` for split modules.
Plural filenames keep their spelling. Alias routers when composing them.

```python
# feature.py
from fastapi_canon import Feature

from .presentation.routers.admin import router as admin
from .presentation.routers.public import router as public

feature = Feature(name="jobs", routers=[admin, public])
```

```python
from app.features.jobs.feature import feature as jobs
from fastapi_canon import Application

app = Application(features=[jobs])
```

## Run at commit time

Install Canon in the project's `.venv`. Pre-commit builds the hook with Rust.
Use the same revision for both.

```yaml
# .pre-commit-config.yaml
repos:
  - repo: https://github.com/mathisarends/fastapi-canon
    rev: <pinned-revision>
    hooks:
      - id: fastapi-canon-check
```

The hook runs `check --static`, the configured `structure` and
[`errors`](07-error-checking.md) checks, on code affected by a change. Its worker
stops after 30 idle minutes. Set `CI=1` to run without it.

## Run in CI

```console
fastapi-canon check structure --config fastapi-canon.toml --format json --require-complete
fastapi-canon check
```

| Option | Effect |
| --- | --- |
| `--select` | Replace the configured selection. Repeat or separate names with commas. |
| `--ignore` | Exclude more groups or rules in the same format. |
| `--config` | Repeat for separate applications. Positional import roots replace configuration. |
| `--fail-on` | Exit 1 from `error` (default), `warning` or `note`. Unused active per-file ignores also fail. |
| `--require-complete` | Fail on an empty scan or unresolved registration lists. Set `require-complete = true` for bare `check`. |
| `--format json` | Includes `diagnostics`, `incomplete` and `stale`. Invalid inputs exit 2. |

Bare `check` runs configured sections. Only [composition](23-checks-and-diagnostics.md)
imports the app. Static checks follow module-level declarations and literal registration
lists. Factories and runtime mutations can escape detection.
