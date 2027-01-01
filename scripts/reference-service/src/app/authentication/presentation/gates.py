from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.application import CurrentUser
from app.authentication.application import AuthenticationFailed, TokenVerifier
from fastapi_canon import Inject, authenticated

from . import errors

bearer = HTTPBearer(
    auto_error=False,
    scheme_name="BearerAuth",
    description="Opaque bearer token for the local reference service.",
)


@authenticated(denied=errors.AUTHENTICATION_REQUIRED)
async def signed_in(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None,
        Depends(bearer),
    ],
    verifier: Inject[TokenVerifier],
) -> CurrentUser:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AuthenticationFailed
    return verifier.verify(token=credentials.credentials)
