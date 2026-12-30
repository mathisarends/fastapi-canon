# Wire a feature

Keep business rules and services in plain Python. Bind their dependencies
in a Dishka provider. `Application` builds one container for the app. Serve it with
`fastapi-canon serve --app module:app`.

```python
projects = Feature(name="projects", routers=[router], providers=[ProjectsProvider])
app = Application(features=[projects], prefix="/api")
```

- Use static `provide(Impl, provides=Port, scope=Scope.REQUEST)` bindings
  so the error checker can follow calls. Group related features in a `Bundle`.
- Declare `tables=`, `instrumentation=`, `raises=` and `mcp_mounts=` on `Feature`.
  Configure `database=`, `telemetry=`, `mcp=`, `webrtc=` and `background=` on
  `Application`.
- Import `Logging`, `Telemetry` and `Instrumentation` from `fastapi_canon.integrations`.
  Pair feature instrumentation with app telemetry.
