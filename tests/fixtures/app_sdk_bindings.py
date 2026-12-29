from fastapi import FastAPI
from pydantic import BaseModel

from fastapi_canon import Composition, Feature, Inject, Router, public
from fastapi_canon.websockets import Socket, SocketProtocol
from fastapi_canon.websockets.codegen.bindings import BindingContext, SocketBinding


class Reply(BaseModel):
    answer: str


class Greeting(BaseModel):
    room: str


router = Router(requires=public, namespace="rooms")


@router.socket("/rooms/{room}", protocol=SocketProtocol(name="room"))
async def join(room: str, socket: Inject[Socket[Reply, Greeting]]) -> None:
    await socket.send(Greeting(room=room))
    async for reply in socket:
        await socket.send(Greeting(room=reply.answer))


app = Composition(features=[Feature(name="rooms", routers=[router])]).build(FastAPI())


class RoomBinding:
    protocol = "room"
    accepts_typed_messages = True

    def bind(self, context: BindingContext) -> SocketBinding:
        return SocketBinding("room", SOURCE, "join", "Room", options="Options")


BINDING = RoomBinding()

SOURCE = """
import type { BoundSockets } from "../sockets";

export type Room = BoundSockets["rooms.join"];
export type Options = { onGreeting?: (room: string) => void };

export async function join(socket: Room, options?: Options): Promise<Room> {
  const greeting = await socket.receive();
  options?.onGreeting?.(greeting.room);
  return socket;
}
"""
