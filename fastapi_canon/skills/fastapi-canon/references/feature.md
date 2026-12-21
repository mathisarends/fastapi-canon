# Add an HTTP operation

Map a domain exception once. With `Composition`, `raises=` registers the
Problem Details response and documents it in OpenAPI.

```python
from fastapi_canon import Error, Inject, Router

missing = Error(error=ProjectMissing, status=404, code="project_missing")
router = Router(namespace="projects", prefix="/projects")


@router.get("/{project_id}", raises=[missing])
async def get(project_id: int, service: Inject[ProjectService]) -> Project:
    return await service.get(project_id)
```

- Keep `operation_id="projects.get"` stable when renaming the handler.
- For shared access, put `requires=` on the parent router. Use `@authenticated`
  to supply a typed identity and `@gate` to check permissions.
- Use FastAPI `UploadFile` for multipart, `BinaryBody` for raw streams and
  `response=CanonResponse.binary("application/pdf")` for a PDF download.
