from dataclasses import dataclass

from dishka import Provider, Scope
from fastapi import FastAPI
from pydantic import BaseModel

from fastapi_canon import Application, Feature, Inject, Router


class Greeting(BaseModel):
    text: str


@dataclass(frozen=True)
class Greeter:
    salutation: str


greeting = Router(namespace="greeting")


@greeting.ws.method()
async def say(name: str, greeter: Inject[Greeter]) -> Greeting:
    return Greeting(text=f"{greeter.salutation}, {name}!")


providers = Provider()
providers.provide(lambda: Greeter("Hello"), provides=Greeter, scope=Scope.APP)
app = Application(
    features=[Feature(name="greeting", routers=[greeting], providers=[providers])]
).build(FastAPI())
