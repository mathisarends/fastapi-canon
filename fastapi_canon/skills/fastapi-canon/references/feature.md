# Add an HTTP operation

Map a domain exception once. With `Application`, `raises=` registers the
Problem Details response and documents it in OpenAPI.

```python
# presentation/errors.py
from fastapi_canon.error import NotFound

NOT_FOUND = NotFound(ProjectMissing)
```

```python
# presentation/router.py
from fastapi_canon import Inject, Router

from . import errors

router = Router(namespace="projects", prefix="/projects")


@router.get("/{project_id}", raises=[errors.NOT_FOUND])
async def get(project_id: int, service: Inject[ProjectService]) -> Project:
    return await service.get(project_id)
```

Omit these options when the defaults fit.

- `operation_id` comes from the namespace and `name=` or the function name (`projects.get`).
  An included router adds its namespace to the parent's (`projects.members.get`).
  Pin it to preserve a published ID across a rename.
- `response_model` follows the JSON return type (`Project`). Override it
  only for a different public schema. SSE rejects `response_model`.
- `status_code` defaults to 200 even for POST. Set it for 201 Created.
  With `CanonResponse`, specify the status only there (`empty()` defaults to 204).

## Access and files

- For shared access, put `requires=` on the parent router. Use `@authenticated(denied=...)`
  to supply a typed identity and `@gate()` to check permissions. A gate that
  returns a class instead of `bool` supplies it through `Inject[T]`.
- Use FastAPI `UploadFile` for multipart, `BinaryBody` on `bytes` or
  `AsyncIterator[bytes]` for raw request bodies and
  `response=CanonResponse.binary("application/pdf")` for a PDF download.
