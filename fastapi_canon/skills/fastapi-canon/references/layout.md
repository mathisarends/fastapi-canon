# Wire a feature

Keep business rules and services in plain Python. Bind their dependencies
in a Dishka provider. `Composition` builds one container for the app.

```python
projects = Feature(name="projects", routers=[router], providers=[ProjectsProvider])
app = Composition(features=[projects], prefix="/api").build(FastAPI())
```

- Use static `provide(Impl, provides=Port, scope=Scope.REQUEST)` bindings
  so the error checker can follow calls. Group related features in a `Bundle`.
- From `fastapi_canon.integrations`, use `FeatureIntegrations` for contributions
  and `AppIntegrations` for shared configuration. Pass each via `integrations=`
  on `Feature` and `Composition` respectively.
- For structured request logs, see `fastapi_canon.logging`. For tracing,
  pair feature instrumentation with app telemetry in
  `fastapi_canon.integrations.opentelemetry`.
