from dataclasses import dataclass

from dishka import Provider, Scope
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from fastapi_canon import Composition, Feature, Inject, Router, WebSocket, public


class Greeting(BaseModel):
    text: str


@dataclass(frozen=True)
class Greeter:
    salutation: str


greeting = Router(requires=public, namespace="greeting")


@greeting.ws.method()
async def say(name: str, greeter: Inject[Greeter]) -> Greeting:
    return Greeting(text=f"{greeter.salutation}, {name}!")


providers = Provider()
providers.provide(lambda: Greeter("Hello"), provides=Greeter, scope=Scope.APP)
app = Composition(
    websocket=WebSocket(requires=public),
    features=[Feature(name="greeting", routers=[greeting], providers=[providers])],
).build(FastAPI())


def main() -> None:
    with TestClient(app) as client, client.websocket_connect("/ws") as socket:
        socket.send_json(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "greeting.say",
                "params": {"name": "World"},
            }
        )
        print(socket.receive_json())


if __name__ == "__main__":
    main()
