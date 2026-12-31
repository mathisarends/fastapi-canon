# 25. Check feature structure

All structure rules start off. Check a single convention without importing the app.

```console
fastapi-canon rules
fastapi-canon explain naming/router-name
fastapi-canon check structure src --select naming/router-name
fastapi-canon check structure src --preset canonical --fail-on warning
```

```text
src/app/features/jobs/presentation/router.py:3: naming/router-name [error] Rename 'job_router' to 'router' and update imports.
```

## Select rules

```toml
# fastapi-canon.toml
[checks.structure]
roots = ["src"]

[checks.structure.rules]
"naming/router-name" = "error"
```

Or opt into the full preset. Individual rules override groups. Groups override the preset.

```toml
# fastapi-canon.toml
[checks.structure]
roots = ["src"]
features = ["app.features"]
preset = "canonical"
fail-on = "warning"

[checks.structure.rules]
architecture = "error"
naming = "warning"
"naming/feature-name" = "off"
"naming/router-name" = { severity = "error", name = "router" }
"layout/generic-module" = { severity = "note", names = ["utils", "helpers"] }

[checks.structure.layout]
presentation = "api"
infrastructure = "infra"

[[checks.structure.ignore]]
rules = ["layout/router-location"]
paths = ["src/app/features/legacy/**"]
reason = "External callers import the router from legacy.routes."
```

| Group | Checks |
| --- | --- |
| `naming` | Sole module-level router, feature and background group, repeated module names |
| `layout` | Feature entry point, layers, declaration locations, empty layers and module/package conflicts |
| `architecture` | Layer imports, framework boundaries, public feature imports and cycles |
| `routing` | Inline contracts, router choice, result annotations and bare 204 responses |
| `errors` | Exception and mapping locations, unreferenced mappings and undocumented HTTP exceptions |
| `injection` | Service construction, service dependencies and forwarding providers |
| `redundancy` | Repeated gates, mappings and derived HTTP defaults |
| `composition` | Registration of features, routers, providers, [`Tables(...)`](09-database.md) and background groups |

Use `[tool.fastapi-canon.checks.structure]` in `pyproject.toml`. Paths start at the configuration
directory. `*` matches within one path segment, `**` spans directories.

## Grow a feature

```console
fastapi-canon new feature jobs
fastapi-canon new feature orders --directory src/app/features
```

The command creates a feature and router, using the configured layout. It refuses to overwrite
an existing package. Add the feature to your application.

```python
from app.features.jobs.feature import feature as jobs
from fastapi_canon import Application

app = Application(features=[jobs])
```

Default layout under `features/<name>/`. Only `feature.py` is required. Set `features` to
choose other parent packages. Each layer name can be changed under `checks.structure.layout`.

```text
jobs/
  feature.py
  domain/             entities.py, repository.py, errors.py
  application/        service.py, ports.py, errors.py
  infrastructure/     provider.py, repository.py, models.py
  presentation/       router.py, schemas.py, mapper.py, gates.py, errors.py, background.py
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

## Run in CI

```console
fastapi-canon check structure --config fastapi-canon.toml --format json --require-complete
fastapi-canon check
```

| Option | Effect |
| --- | --- |
| `--select` | Only named rules or groups, repeatable. Disabled selections run as errors. |
| `--config` | Repeat for separate applications. Positional import roots replace configuration. |
| `--fail-on` | Exit 1 from `error` (default), `warning` or `note`. Unused active ignores also fail. |
| `--require-complete` | Fail on an empty scan or unresolved registration lists |
| `--format json` | Reports include `diagnostics`, `incomplete` and `stale`. Invalid inputs exit 2. |

Bare `check` runs explicitly configured sections. Only [composition](23-checks-and-diagnostics.md)
imports the app. Use it to verify installation and injection. Static checks follow module-level
declarations and literal registration lists. Factories and runtime mutations can escape detection.
