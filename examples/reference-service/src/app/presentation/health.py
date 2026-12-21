from fastapi_canon import Router

from app.presentation.schemas import HealthResponse

router = Router(namespace="system", tags=["system"])


@router.get(
    "/health",
    operation_id="system.health",
)
async def health() -> HealthResponse:
    return HealthResponse(status="ok")
