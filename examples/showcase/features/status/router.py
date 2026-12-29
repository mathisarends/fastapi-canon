from fastapi_canon import Router, public

router = Router(requires=public, tags=["status"])


@router.get("/health", operation_id="get_health")
async def health() -> dict[str, str]:
    return {"status": "ok"}
