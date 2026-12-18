from fastapi import status
from fastapi_canon import APIRouter

from app.presentation.schemas import HealthResponse

router = APIRouter(namespace="system", tags=["system"])


@router.get(
    "/health",
    operation_id="system.health",
    response_model=HealthResponse,
    status_code=status.HTTP_200_OK,
)
async def health() -> HealthResponse:
    return HealthResponse(status="ok")
