# Wire a feature

Keep business rules and services in plain Python. Bind their dependencies
in a Dishka provider. `Composition` builds one container for the app.

```python
projects = Feature(name="projects", routers=[router], providers=[ProjectsProvider])
app = Composition(features=[projects], prefix="/api").build(FastAPI())
```

- Use static `provide(Impl, provides=Port, scope=Scope.REQUEST)` bindings
  so the error checker can follow calls. Group related features in a `Bundle`.
- Declare `tables=`, `instrumentation=`, `jobs=`, `raises=` and `mcp_mounts=` on `Feature`.
  Configure `database=`, `telemetry=`, `mcp=` and `webrtc=` on `Composition`.
- For structured request logs, see `fastapi_canon.logging`. For tracing,
  pair feature instrumentation with app telemetry in
  `fastapi_canon.integrations.opentelemetry`.
