from fastapi_canon import APIRouter

from app.presentation.schemas import HealthResponse

router = APIRouter(namespace="system", tags=["system"])


@router.get(
    "/health",
    operation_id="system.health",
)
async def health() -> HealthResponse:
    return HealthResponse(status="ok")
