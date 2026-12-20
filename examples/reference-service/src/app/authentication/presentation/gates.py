from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi_canon import Inject, authenticated

from app.authentication.application import (
    AuthenticatedPrincipal,
    AuthenticationFailed,
    TokenVerifier,
)
from app.authentication.presentation.errors import authentication_required

bearer = HTTPBearer(
    auto_error=False,
    scheme_name="BearerAuth",
    description="Opaque bearer token for the local reference service.",
)


@authenticated(error=authentication_required)
async def signed_in(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None,
        Depends(bearer),
    ],
    verifier: Inject[TokenVerifier],
) -> AuthenticatedPrincipal:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AuthenticationFailed
    return verifier.verify(token=credentials.credentials)
