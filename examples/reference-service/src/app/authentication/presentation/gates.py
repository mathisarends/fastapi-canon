from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi_canon import Inject, authenticated

from app.application import CurrentUser
from app.authentication.application import AuthenticationFailed, TokenVerifier

from .errors import authentication_required

bearer = HTTPBearer(
    auto_error=False,
    scheme_name="BearerAuth",
    description="Opaque bearer token for the local reference service.",
)


@authenticated(denied=authentication_required)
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
