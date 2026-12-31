from app.authentication.application import AuthenticationFailed
from fastapi_canon import Error

authentication_required = Error(
    error=AuthenticationFailed,
    status=401,
    code="authentication_required",
    title="Authentication required",
    detail="Authentication required",
    headers={"WWW-Authenticate": "Bearer"},
    openapi_headers={
        "WWW-Authenticate": {
            "description": "Authentication scheme required by this API.",
            "schema": {"type": "string"},
        }
    },
)
