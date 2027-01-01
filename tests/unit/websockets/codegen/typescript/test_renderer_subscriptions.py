import shutil
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path
from textwrap import dedent
from typing import Annotated, Literal

import pytest
from pydantic import Field

from fastapi_canon import Error, Inject, Resumable, Resume, Router
from fastapi_canon.websockets.codegen import TypeScriptClientOptions
from fastapi_canon.websockets.definition import ServiceDefinition
from tests.fixtures.contracts import contract_of
from tests.fixtures.websocket_calls import group_of
from tests.fixtures.websocket_runtime import write_typescript_runtime
from tests.fixtures.websockets import CamelModel


class SessionParams(CamelModel):
    session_id: str


class SessionEvent(CamelModel):
    value: str


class SessionMissing(Exception):
    def __init__(self, session_id: str) -> None:
        self.session_id = session_id


def _failure(error: SessionMissing) -> SessionParams:
    return SessionParams(session_id=error.session_id)


SESSION_MISSING = Error(
    error=SessionMissing, status=404, code="session_missing", extensions=_failure
)


def test_generated_typescript_subscription(tmp_path: Path) -> None:
    pnpm = shutil.which("pnpm.cmd") or shutil.which("pnpm")
    node = shutil.which("node.exe") or shutil.which("node")
    if pnpm is None or node is None:
        pytest.skip("Node.js and pnpm are required")
    router = Router(namespace="session")

    @router.ws.stream(raises=[SESSION_MISSING])
    async def events(params: SessionParams) -> AsyncIterator[SessionEvent]:
        yield SessionEvent(value=params.session_id)

    @router.ws.stream()
    async def log(resume: Inject[Resume]) -> AsyncIterator[Resumable[SessionEvent]]:
        yield Resumable(SessionEvent(value="next"), "next")

    service = ServiceDefinition()
    service.socket("/ws", groups=[group_of(router)])
    write_typescript_runtime(
        contract_of(service, title="Session", base_url="ws://localhost").to_openrpc(),
        tmp_path / "generated",
        TypeScriptClientOptions(client_name="SessionClient"),
    )
    formatted = subprocess.run(
        [
            pnpm,
            "exec",
            "prettier",
            "--check",
            str(tmp_path / "generated"),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert formatted.returncode == 0, formatted.stdout + formatted.stderr
    runner = tmp_path / "subscription.test.ts"
    runner.write_text(
        dedent(
            """
            import { SessionClient, SessionMissingError } from "./generated";

            let notify: ((value: unknown) => void) | undefined;
            let unsubscribed = false;
            const transport = {
              async request(method: string, params?: object): Promise<unknown> {
                if (method === "session.events.open") {
                  if (JSON.stringify(params) !== '{"sessionId":"abc"}')
                    throw new Error("wrong params");
                  setTimeout(() => notify?.({
                    method: "session.events",
                    params: { streamId: "1", payload: { value: "abc" } },
                  }), 0);
                  return { streamId: "1" };
                }
                if (method === "session.events.cancel") {
                  unsubscribed = true;
                  return null;
                }
                throw new Error(method);
              },
              async *streamMessages(): AsyncIterable<unknown> {
                while (true) yield await new Promise<unknown>((resolve) => {
                  notify = resolve;
                });
              },
              async close(): Promise<void> {},
            };

            async function main(): Promise<void> {
              const client = SessionClient.withTransports(transport);
              await using live = await client.session.events({ sessionId: "abc" });
              for await (const event of live) {
                if (event.value !== "abc") throw new Error("wrong payload");
                break;
              }
              if (!unsubscribed) throw new Error("unsubscribe was not sent");
              await client.close();

              const failingTransport = {
                async request(method: string): Promise<unknown> {
                  return method.endsWith(".open") ? { streamId: "1" } : null;
                },
                async *streamMessages(): AsyncIterable<unknown> {
                  await new Promise((resolve) => setTimeout(resolve, 0));
                  yield {
                    method: "session.events",
                    params: {
                      streamId: "1", complete: false,
                      error: {
                        code: -32000, message: "Session missing",
                        data: {
                          problem: {
                            type: "urn:fastapi-canon:problem/session_missing",
                            title: "Session missing",
                            code: "session_missing",
                            sessionId: "abc",
                          },
                        },
                      },
                    },
                  };
                },
                async close(): Promise<void> {},
              };
              const failingClient = SessionClient.withTransports(failingTransport);
              let caught = false;
              let reopens = 0;
              const reopened = (): number => reopens;
              const onReopen = async (): Promise<void> => {
                await new Promise((resolve) => setTimeout(resolve, 1));
                reopens++;
              };
              try {
                const stream = await failingClient.session.events(
                  { sessionId: "abc" },
                  { onReopen },
                );
                for await (const event of stream) {
                  throw new Error(`unexpected event: ${event.value}`);
                }
              } catch (error) {
                if (!(error instanceof SessionMissingError)) throw error;
                if (error.problem.sessionId !== "abc") {
                  throw new Error("wrong problem");
                }
                caught = true;
              } finally {
                await failingClient.close();
              }
              if (!caught) throw new Error("missing subscription failure");
              if (reopened() !== 0) throw new Error("a declared error reopened");

              type Listener = (...args: any[]) => void;
              class FakeSocket {
                readyState = 1;
                readonly #listeners = new Map<string, Listener[]>();
                constructor(readonly generation: number) {}

                addEventListener(
                  type: "open" | "close" | "error", listener: () => void,
                ): void;
                addEventListener(
                  type: "message",
                  listener: (event: { readonly data: unknown }) => void,
                ): void;
                addEventListener(type: string, listener: Listener): void {
                  const listeners = this.#listeners.get(type) ?? [];
                  listeners.push(listener);
                  this.#listeners.set(type, listeners);
                }

                send(raw: string): void {
                  const request = JSON.parse(raw) as { id: number; method: string };
                  this.#emit("message", { data: JSON.stringify({
                    jsonrpc: "2.0", id: request.id,
                    result: request.method.endsWith(".open")
                      ? { streamId: "1" } : null,
                  }) });
                  if (request.method === "session.log.open") {
                    const after = JSON.parse(raw).params?.["x-canon-after"];
                    const entries = ["one", "two", "three", "four", "five"];
                    if (this.generation === 4 && !["three", "four"].includes(after))
                      throw new Error("expected last delivered cursor, got " + after);
                    const start = after ? entries.indexOf(after) + 1 : 0;
                    for (const cursor of entries.slice(start, this.generation === 3 ? 4 : 5)) {
                      this.#emit("message", { data: JSON.stringify({
                        jsonrpc: "2.0", method: "session.log",
                        params: { streamId: "1", payload: { value: cursor }, cursor },
                      }) });
                    }
                    if (this.generation === 4) this.#emit("message", { data: JSON.stringify({
                      jsonrpc: "2.0", method: "session.log",
                      params: { streamId: "1", complete: true },
                    }) });
                  } else if (request.method.endsWith(".open")) {
                    this.#emit("message", { data: JSON.stringify({
                      jsonrpc: "2.0", method: "session.events",
                      params: {
                        streamId: "1",
                        payload: { value: String(this.generation) },
                      },
                    }) });
                  }
                }

                close(): void { this.readyState = 3; }
                disconnect(): void {
                  this.readyState = 3;
                  this.#emit("close", {});
                }
                #emit(type: string, event: object): void {
                  for (const listener of this.#listeners.get(type) ?? []) {
                    listener(event);
                  }
                }
              }

              const sockets: FakeSocket[] = [];
              const reconnecting = await SessionClient.connect({
                reconnect: true,
                reconnectInitialDelayMs: 1,
                socketFactory: () => {
                  const socket = new FakeSocket(sockets.length + 1);
                  sockets.push(socket);
                  return socket;
                },
              });
              const events = await reconnecting.session.events(
                { sessionId: "abc" },
                { onReopen },
              );
              if ((await events.next()).value?.value !== "1" || reopened() !== 0) {
                throw new Error("first event missing");
              }
              sockets[0].disconnect();
              if ((await events.next()).value?.value !== "2" || reopened() !== 1) {
                throw new Error("the reopen was not reported before its event");
              }
              await events.return?.();
              if (reopened() !== 1) throw new Error("the reopen was reported twice");
              const failing = await reconnecting.session.events(
                { sessionId: "abc" },
                { onReopen: () => { throw new Error("snapshot failed"); } },
              );
              await failing.next();
              sockets[1].disconnect();
              const failure = await failing.next().catch((error: unknown) => error);
              if (!(failure instanceof Error) || failure.message !== "snapshot failed")
                throw new Error("the callback failure was lost");
              const logs = await reconnecting.session.log({ resume: true });
              const seen: string[] = [];
              for await (const entry of logs) {
                seen.push(entry.value);
                if (seen.length === 3) sockets[2].disconnect();
              }
              if (seen.join() !== "one,two,three,four,five")
                throw new Error("resume lost buffered events " + seen);
              await reconnecting.close();
              if (sockets.length !== 4) {
                throw new Error("subscription was not reconnected");
              }

              const waiting = await SessionClient.connect({
                lazy: true,
                reconnect: true,
                socketFactory: () => { throw new Error("server is down"); },
              });
              const waitingAbort = new AbortController();
              const opening = waiting.session
                .events({ sessionId: "abc" }, { signal: waitingAbort.signal })
                .catch((error: unknown) => error);
              setTimeout(() => waitingAbort.abort("stop waiting"), 5);
              if ((await opening) !== "stop waiting")
                throw new Error("abort did not end the wait");
              await waiting.close();
            }
            void main();
            """
        ),
        encoding="utf-8",
        newline="\n",
    )
    compiled = tmp_path / "compiled"
    checked = subprocess.run(
        [
            pnpm,
            "exec",
            "tsc",
            "--strict",
            "--target",
            "ES2022",
            "--rewriteRelativeImportExtensions",
            "--module",
            "Node16",
            "--moduleResolution",
            "Node16",
            "--lib",
            "ES2022,DOM,ESNext.Disposable",
            "--skipLibCheck",
            "--outDir",
            str(compiled),
            str(runner),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr
    behavior = subprocess.run(
        [node, str(compiled / "subscription.test.js")],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert behavior.returncode == 0, behavior.stdout + behavior.stderr


class Snapshot(CamelModel):
    type: Literal["snapshot"] = "snapshot"


class LampChanged(CamelModel):
    type: Literal["lamp.changed"] = "lamp.changed"
    lamp_id: str


type HomeEvent = Annotated[Snapshot | LampChanged, Field(discriminator="type")]


def test_generated_typescript_streams_keep_the_name_of_a_union(tmp_path: Path) -> None:
    pnpm = shutil.which("pnpm.cmd") or shutil.which("pnpm")
    node = shutil.which("node.exe") or shutil.which("node")
    if pnpm is None or node is None:
        pytest.skip("Node.js and pnpm are required")
    router = Router(namespace="home")

    @router.ws.stream()
    async def watch() -> AsyncIterator[HomeEvent]:
        yield Snapshot()

    service = ServiceDefinition()
    service.socket("/ws", groups=[group_of(router)])
    write_typescript_runtime(
        contract_of(service, title="Home", base_url="ws://localhost").to_openrpc(),
        tmp_path / "generated",
        TypeScriptClientOptions(client_name="HomeClient"),
    )
    runner = tmp_path / "union.test.ts"
    runner.write_text(
        dedent(
            """
            import {
              HomeClient,
              type HomeEvent,
              type WebSocketStream,
            } from "./generated";

            let notify: ((value: unknown) => void) | undefined;
            const transport = {
              async request(method: string): Promise<unknown> {
                if (method !== "home.watch.open") return null;
                setTimeout(() => notify?.({
                  method: "home.watch",
                  params: {
                    streamId: "1",
                    payload: { type: "lamp.changed", lampId: "desk" },
                  },
                }), 0);
                return { streamId: "1" };
              },
              async *streamMessages(): AsyncIterable<unknown> {
                while (true) yield await new Promise<unknown>((resolve) => {
                  notify = resolve;
                });
              },
              async close(): Promise<void> {},
            };

            function lamp(event: HomeEvent): string {
              return event.type === "lamp.changed" ? event.lampId : "";
            }

            async function main(): Promise<void> {
              const client = HomeClient.withTransports(transport);
              const live: WebSocketStream<HomeEvent> = await client.home.watch();
              for await (const event of live) {
                if (lamp(event) !== "desk") throw new Error("wrong payload");
                break;
              }
              await client.close();
            }
            void main();
            """
        ),
        encoding="utf-8",
        newline="\n",
    )
    compiled = tmp_path / "compiled"
    checked = subprocess.run(
        [
            pnpm,
            "exec",
            "tsc",
            "--strict",
            "--target",
            "ES2022",
            "--rewriteRelativeImportExtensions",
            "--module",
            "Node16",
            "--moduleResolution",
            "Node16",
            "--lib",
            "ES2022,DOM,ESNext.Disposable",
            "--skipLibCheck",
            "--outDir",
            str(compiled),
            str(runner),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr
    behavior = subprocess.run(
        [node, str(compiled / "union.test.js")],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert behavior.returncode == 0, behavior.stdout + behavior.stderr
