from fastapi_canon import Router, public

from .schemas import HealthResponse

router = Router(requires=public, namespace="system", tags=["system"])


@router.get("/health")
async def health() -> HealthResponse:
    return HealthResponse(status="ok")
