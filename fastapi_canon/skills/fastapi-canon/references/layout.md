# Wire a feature

Read `select`, `ignore` and the layout in `[checks.structure]` before creating a feature.
Keep related services in `application/service.py` or split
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
- Pass settings to integrations with `ref(AppSettings)`, as in
  `Logging(level=settings.log_level)` and `Database(url=settings.database_url)`.
  Never construct settings in the module or factory.
- Import `Logging` from `fastapi_canon.integrations.logging` and `Telemetry` and
  `Instrumentation` from `fastapi_canon.integrations.opentelemetry`.
