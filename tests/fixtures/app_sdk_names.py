from fastapi import FastAPI

from fastapi_canon import Composition, Feature, Router, WebSocket, public


async def read(value: dict[str, int]) -> dict[str, int]:
    return value


def _router(namespace: str) -> Router:
    router = Router(requires=public, namespace=namespace)
    router.ws.method()(read)
    return router


app = Composition(
    websocket=WebSocket(requires=public),
    features=[
        Feature(
            name="names",
            routers=[_router(key) for key in ("record", "promise", "index")],
        )
    ],
).build(FastAPI())
