# Wire a feature

Keep business rules and services in plain Python. Bind their dependencies
in a Dishka provider. `Composition` builds one container for the app.

```python
projects = Feature(name="projects", routers=[router], providers=[ProjectsProvider])
app = Composition(features=[projects], prefix="/api").build(FastAPI())
```

- Use static `provide(Impl, provides=Port, scope=Scope.REQUEST)` bindings
  so the error checker can follow calls. Group related features in a `Bundle`.
- Declare `tables=`, `instrumentation=`, `raises=` and `mcp_mounts=` on `Feature`.
  Configure `database=`, `telemetry=`, `mcp=`, `webrtc=`, `background=` and `workers=` on
  `Composition`.
- Import `Logging`, `Telemetry` and `Instrumentation` from `fastapi_canon.integrations`.
  Pair feature instrumentation with app telemetry.
