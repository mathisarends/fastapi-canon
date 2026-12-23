from dataclasses import dataclass, field

from fastapi_canon import Inject, WebSocketNamespace
from fastapi_canon.websockets import MessageType, Socket, SocketProtocol
from fastapi_canon.websockets.codegen.bindings import BindingContext, SocketBinding

from tests.fixtures.websocket_calls import socket_of

echo = WebSocketNamespace("echo")


@socket_of(
    echo,
    "session",
    protocol=SocketProtocol("echo", version="1", schemas=("echo.json",)),
    messages=(MessageType.TEXT,),
)
async def session(socket: Inject[Socket]) -> None:
    async for message in socket:
        assert isinstance(message, str)
        await socket.send(f"echo:{message}")


@socket_of(echo, "raw")
async def raw(socket: Inject[Socket]) -> None:
    async for message in socket:
        await socket.send(message)


PYTHON_SESSION = '''
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from ..sockets import Socket


class EchoSession:
    """Sends one text message and reads one reply."""

    def __init__(self, socket: Socket) -> None:
        self.socket = socket

    async def call(self, text: str) -> str | bytes:
        await self.socket.send(text)
        return await self.socket.receive()


@asynccontextmanager
async def open_echo(
    socket: AbstractAsyncContextManager[Socket],
) -> AsyncIterator[EchoSession]:
    async with socket as opened:
        yield EchoSession(opened)
'''

TYPESCRIPT_SESSION = """
import type { Socket } from "../sockets";

/** Sends one text message and reads one reply. */
export class EchoSession {
  constructor(readonly socket: Socket) {}

  async call(text: string): Promise<string> {
    await this.socket.send(text);
    return String(await this.socket.receive());
  }

  [Symbol.asyncDispose](): Promise<void> {
    return this.socket.close();
  }
}

export async function openEcho(socket: Socket): Promise<EchoSession> {
  return new EchoSession(socket);
}
"""


@dataclass
class EchoBinding:
    protocol: str = "echo"
    contexts: list[BindingContext] = field(default_factory=list)

    def bind(self, context: BindingContext) -> SocketBinding:
        self.contexts.append(context)
        if context.language == "python":
            return SocketBinding("echo", PYTHON_SESSION, "open_echo", "EchoSession")
        return SocketBinding("echo", TYPESCRIPT_SESSION, "openEcho", "EchoSession")
