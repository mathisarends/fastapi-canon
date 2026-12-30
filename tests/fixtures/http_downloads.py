from fastapi import FastAPI

from fastapi_canon import Application, CanonResponse, Error, Feature, Router


class RecordingMissing(Exception):
    pass


recording_missing = Error(
    error=RecordingMissing,
    status=404,
    code="recording_missing",
    title="Recording missing",
)
recordings = Router(prefix="/recordings", namespace="recordings")


@recordings.get(
    "/{recording_id}",
    response=CanonResponse.binary("video/mp4"),
    raises=[recording_missing],
)
async def download(recording_id: str) -> bytes:
    return recording_id.encode()


@recordings.get("/", response=CanonResponse.binary("application/zip"))
async def archive() -> bytes:
    return b""


@recordings.get("/{recording_id}/title")
async def title(recording_id: str) -> str:
    return recording_id


app = Application(features=[Feature(name="recordings", routers=[recordings])]).build(
    FastAPI()
)
