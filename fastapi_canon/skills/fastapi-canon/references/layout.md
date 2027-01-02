# Wire a feature

Read `select`, `ignore` and the layout in `[checks.structure]` before creating a feature.
Keep related services in `application/service.py` or split
them by responsibility under `application/services/`. Export services from
`application/__init__.py`. Run `fastapi-canon check structure` and
`fastapi-canon explain naming/router-name` for rule guidance.

Put technical code that several features build on into a slice under `platform/`
beside `features/`, with the same layers. Add `feature.py` when the slice registers
providers or routers. Health probes belong there too.

```text
app/
  features/decks/     what users call
  platform/streams/   feature.py, application/ports.py, infrastructure/redis.py
```

```python
from app.platform.streams.application import Streams  # any use case
from app.platform.database.infrastructure import EntityRow  # infrastructure only
```

Never import a feature from a platform slice. Keep only the composition root
outside `features/` and `platform/`.

- Declare the values that routes and use cases read in a plain model under
  `application`. Bind the `Settings` subclass from `infrastructure` with
  `-> AnyOf[EnvironmentSettings, Environment]` and inject `Environment`.
- Import shared error mappings in the feature's `presentation/errors.py`, as in
  `from app.platform.api.presentation import CONFLICT`, and use `errors.CONFLICT`.

Keep business rules and services in plain Python. Bind their dependencies
in a Dishka provider. `Application` builds one container for the app. Serve it with
`fastapi-canon serve --app module:app`.

```python
projects = Feature(name="projects", routers=[router], providers=[ProjectsProvider])
app = Application(features=[projects], prefix="/api")
```

- Use static `provide(Impl, provides=Port, scope=Scope.REQUEST)` bindings
  so the error checker can follow calls.
- Declare `raises=` and `integrations=[Instrumentation(ProjectService)]` on `Feature`.
  Set `background=` and `integrations=[Logging(), Telemetry()]` on `Application`.
- Pass settings to integrations and middleware with `ref(AppSettings)`, as in
  `Logging(level=settings.log_level)` and
  `Middleware(CORSMiddleware, allow_origins=[settings.frontend_url])`.
  Never construct settings in the module or factory.
- Import `Logging` from `fastapi_canon.integrations.logging` and `Telemetry` and
  `Instrumentation` from `fastapi_canon.integrations.opentelemetry`.
