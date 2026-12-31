# Wire a feature

Read `[checks.structure]` before creating a feature. Use `fastapi-canon new feature jobs`
for a configured feature package. Keep related services in `application/service.py` or split
them by responsibility under `application/services/`. Export services from
`application/__init__.py`. Run `fastapi-canon check structure` and
`fastapi-canon explain naming/router-name` for rule guidance.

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
- Import `Logging` from `fastapi_canon.integrations.logging` and `Telemetry` and
  `Instrumentation` from `fastapi_canon.integrations.opentelemetry`.
