from fastapi_canon import Feature

from app.authentication.infrastructure.provider import AuthenticationProvider

authentication = Feature(
    name="authentication",
    providers=(AuthenticationProvider,),
)
