from fastapi_canon import Feature

from .infrastructure.provider import AuthenticationProvider

authentication = Feature(
    name="authentication",
    providers=(AuthenticationProvider,),
)
