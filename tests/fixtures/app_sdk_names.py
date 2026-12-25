from fastapi import FastAPI

from fastapi_canon import Composition, Feature, Router


async def read(value: dict[str, int]) -> dict[str, int]:
    return value


def _router(namespace: str) -> Router:
    router = Router(namespace=namespace)
    router.ws.method()(read)
    return router


app = Composition(
    features=[
        Feature(
            name="names",
            routers=[_router(key) for key in ("record", "promise", "index")],
        )
    ],
).build(FastAPI())
