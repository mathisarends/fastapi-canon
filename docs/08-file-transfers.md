# 8. File transfers

Upload files, stream raw bodies and serve downloads on the same `Router`.
Install `fastapi-canon[uploads]` for multipart forms.

## Uploads

```python
from typing import Annotated

from fastapi import Form, UploadFile
from fastapi_canon import Router

router = Router(namespace="files")


@router.post("/projects/{project_id}/files")
async def upload(
    project_id: str,
    files: list[UploadFile],
    title: Annotated[str, Form()],
) -> list[str]:
    return [file.filename or "unnamed" for file in files]
```

This is plain FastAPI. Invalid forms answer with a problem.

Send one file or several with the generated [Python client](06-codegen.md#one-python-package):

```python
await api.files.upload(
    project_id="apollo",
    body={
        "files": [b"raw bytes", ("plan.pdf", pdf, "application/pdf")],
        "title": "Plans",
    },
)
```

`None` omits a field. Import `FilesUploadForm` from the client to annotate a body.

## Limits

```python
@router.post("/reports", max_body_size=10_000_000, form_limits={"max_files": 5})
```

Oversized bodies return a 413 problem, too many files a 400. The contract includes
the 413 on routes with a request body or their own `max_body_size=`.

For an app-wide limit with a cross-origin frontend, declare CORS in
`outer_middleware` so early 413 responses include CORS headers.

```python
from fastapi import FastAPI
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware

from fastapi_canon import Composition, Feature

app = Composition(
    features=[Feature(name="files", routers=[router])],
    outer_middleware=[
        Middleware(
            CORSMiddleware,
            allow_origins=["https://app.example.com"],
            allow_methods=["POST", "PUT"],
        ),
    ],
).build(FastAPI(max_body_size=10_000_000))
```

## Raw bodies

Read a small body at once. The route or its router needs `max_body_size=`:

```python
from fastapi_canon import BinaryBody

type Picture = Annotated[bytes, BinaryBody("image/jpeg")]


@router.put("/avatar", max_body_size=2_000_000)
async def upload_avatar(picture: Picture) -> int:
    return len(picture)
```

Consume a large body as it arrives:

```python
from collections.abc import AsyncIterator


@router.put("/files")
async def upload_raw(
    chunks: Annotated[AsyncIterator[bytes], BinaryBody("application/octet-stream")],
) -> int:
    size = 0
    async for chunk in chunks:
        size += len(chunk)
    return size
```

## Downloads

Declare the media type with `CanonResponse` and return any FastAPI response:

```python
from fastapi.responses import FileResponse
from fastapi_canon import CanonResponse


@router.get(
    "/documents/{document_id}",
    raises=[document_missing],
    response=CanonResponse.binary("application/pdf", headers=["Content-Disposition"]),
)
async def document(document_id: UUID) -> FileResponse:
    return FileResponse(storage.path(document_id), media_type="application/pdf")
```

Check access before returning. Once a download has started, an error can only
cut it short. For a `StreamingResponse`, open [short scopes](09-database.md#authenticated-streams)
inside the iterator when you need database access. More response contracts are in the
[router reference](20-routers.md#success-response-contracts).

### Read a download while it arrives

```ts
const response = await api.documents.document.stream({ documentId }, { signal });
console.log(response.headers.get("Content-Disposition"));
await response.body?.pipeTo(destination);
```

Read or cancel the body. `timeoutMs` covers opening, `signal` also reading. A dropped
connection raises the native Fetch error, without retries. Python
[always streams](06-codegen.md#one-python-package).

## Stop work when the client disconnects

A plain handler keeps running after the client has gone. To stop long work, wait
for the `http.disconnect` message instead of polling `is_disconnected()`:

```python
async def disconnected(request: Request) -> None:
    while (await request.receive())["type"] != "http.disconnect":
        pass


@router.post("/exports", raises=[client_gone])
async def export(request: Request, build: Inject[BuildExport]) -> Export:
    work = asyncio.create_task(build())
    gone = asyncio.create_task(disconnected(request))
    try:
        await asyncio.wait([work, gone], return_when=asyncio.FIRST_COMPLETED)
        if not work.done():
            raise ClientGone
        return work.result()
    finally:
        work.cancel()
        gone.cancel()
```

Raising the declared `ClientGone` rolls back the request's transaction. SSE and
`StreamingResponse` generators are cancelled on disconnect without this.

Runnable: [`examples/uploads`](../examples/uploads/app.py)
(`uv run --frozen uvicorn examples.uploads.app:app --reload`).

---

Previous: [7. Error checking](07-error-checking.md) · [Docs](README.md) · Next: [9. Database](09-database.md)
