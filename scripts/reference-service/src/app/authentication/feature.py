from fastapi_canon import Feature

from .infrastructure.provider import AuthenticationProvider

feature = Feature(
    name="authentication",
    providers=(AuthenticationProvider,),
)
