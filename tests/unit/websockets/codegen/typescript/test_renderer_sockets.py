import shutil
import subprocess
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from textwrap import dedent
from typing import Any

import pytest

from fastapi_canon.websockets.codegen import (
    TypeScriptClientOptions,
    UnsupportedSchemaError,
)
from tests.fixtures.websocket_runtime import (
    render_typescript_runtime,
    write_typescript_runtime,
)

_RUNNER = """
import {
  GreetingClient,
  Socket,
  WebSocketClosedError,
  WebSocketConnectError,
  WebSocketFailedError,
  WebSocketRefusedError,
  WebSocketOpenerError,
} from "./generated";

type Listener = (...args: any[]) => void;
type Message = string | ArrayBuffer | ArrayBufferView;

const sockets: FakeMessageSocket[] = [];
const encoder = new TextEncoder();
const decoder = new TextDecoder();

// Echoes every message with its original type, like a transparent proxy.
class FakeMessageSocket {
  readyState = 1;
  binaryType: BinaryType = "blob";
  readonly received: Message[] = [];
  closedByClient = false;
  readonly #listeners = new Map<string, Listener[]>();

  constructor(readonly url: string) {
    sockets.push(this);
  }

  finish(code: number) {
    for (const data of ["one", "two", "three"]) this.#emit(data);
    this.#close(code, "finished");
  }

  deny() {
    this.readyState = 0;
    setTimeout(() => this.#close(1008, "browser_not_found"));
    return this;
  }

  addEventListener(type: string, listener: Listener): void {
    const listeners = this.#listeners.get(type) ?? [];
    listeners.push(listener);
    this.#listeners.set(type, listeners);
  }

  send(data: Message): void {
    this.received.push(data);
    setTimeout(() => {
      if (data === "done") this.#close(1000, "");
      else if (data === "missing") this.#close(1008, "Unknown browser");
      else if (data === "fail") this.#close(1011, "Browser CDP unavailable");
      else this.#emit(typeof data === "string" ? data : toBuffer(data));
    });
  }

  close(): void {
    this.closedByClient = true;
    this.readyState = 3;
  }

  #emit(data: string | ArrayBuffer): void {
    for (const listener of this.#listeners.get("message") ?? []) {
      listener({ data });
    }
  }

  #close(code: number, reason: string): void {
    this.readyState = 3;
    for (const listener of this.#listeners.get("close") ?? []) {
      listener({ code, reason });
    }
  }
}

function toBuffer(data: ArrayBuffer | ArrayBufferView): ArrayBuffer {
  if (data instanceof ArrayBuffer) return data;
  return new Uint8Array(data.buffer, data.byteOffset, data.byteLength).slice()
    .buffer;
}

function assert(condition: unknown, message: string): asserts condition {
  if (!condition) throw new Error(message);
}

async function rejection(promise: Promise<unknown>): Promise<unknown> {
  try {
    await promise;
  } catch (error) {
    return error;
  }
  throw new Error("Expected a rejection");
}

async function main(): Promise<void> {
  const client = await GreetingClient.connect({
    lazy: true,
    socketConnectionFactory: (url) => new FakeMessageSocket(String(url)) as never,
  });

  {
    await using cdp = await client.browser.cdp();
    assert(cdp instanceof Socket, "sockets open a Socket");
    assert(cdp.endpoint.protocol?.name === "cdp", "declared protocol name");
    assert(cdp.endpoint.protocol?.version === "1.3", "declared protocol version");
    assert(sockets.at(-1)!.url === "wss://api/browser/cdp", "socket url");
    await cdp.send('{"id":1,"method":"Page.enable"}');
    await cdp.send(encoder.encode("frame"));
    const text = await cdp.receive();
    assert(text === '{"id":1,"method":"Page.enable"}', `text ${String(text)}`);
    const binary = await cdp.receive();
    assert(binary instanceof ArrayBuffer, "binary messages stay binary");
    assert(decoder.decode(binary) === "frame", "binary content");
    await cdp.send("done");
    const rest: unknown[] = [];
    for await (const message of cdp) rest.push(message);
    assert(rest.length === 0, "iteration ends on a normal close");
    const closed = await rejection(cdp.receive());
    assert(closed instanceof WebSocketClosedError, "receive() after close");
  }

  for (const code of [1000, 1001, 1008, 1011]) {
    const buffered = await client.browser.cdp();
    const first = buffered.receive();
    sockets.at(-1)!.finish(code);
    const received = [await first];
    let failure: unknown;
    try {
      for await (const message of buffered) received.push(message);
    } catch (error) {
      failure = error;
    }
    assert(received.join() === "one,two,three", "drain frames before close");
    if (code === 1000 || code === 1001) {
      assert(!failure, "only a normal close ends iteration");
      const end = await rejection(buffered.receive());
      assert(end instanceof WebSocketClosedError, "no more frames");
    } else {
      const expected = code === 1008 ? WebSocketRefusedError : WebSocketFailedError;
      assert(failure instanceof expected, "propagate a buffered failure");
      assert(failure.closeCode === code && failure.reason === "finished",
        "retain the original close information");
      const again = await rejection(buffered.receive());
      assert(again === failure, "preserve failure after draining");
    }
  }

  const local = await client.browser.cdp();
  await local.send("one");
  await local.send("two");
  await new Promise(resolve => setTimeout(resolve, 0));
  await local.close();
  assert((await rejection(local.receive())) instanceof WebSocketClosedError,
    "local close releases buffered input");

  const missing = await client.browser.cdp();
  await missing.send("missing");
  const refusal = await rejection(missing.receive());
  assert(refusal instanceof WebSocketRefusedError, "1008 is a refusal");
  assert(refusal.reason === "Unknown browser", "refusal reason");
  assert(refusal.code === "websocket_refused", "free text is not an error code");

  const failing = await client.browser.cdp();
  await failing.send("fail");
  const failure = await rejection(failing.receive());
  assert(failure instanceof WebSocketFailedError, "1011 fails the socket");
  assert(failure.closeCode === 1011, `code ${failure.code}`);

  const tab = await client.browser.tabs.cdp({ tabId: "tab-7" });
  assert(sockets.at(-1)!.url === "wss://api/tabs/tab-7/cdp", "call variables");
  await tab.send("page");
  const page: string = await tab.receive();
  assert(page === "page", "text sockets receive strings");
  // @ts-expect-error text sockets send only strings
  const textOnly = await rejection(tab.send(encoder.encode("binary")));
  assert(textOnly instanceof TypeError, "undeclared message types fail");
  await tab.close();
  assert(sockets.at(-1)!.closedByClient, "close() closes the socket");

  await using display = await client.display.rfb();
  await display.send(encoder.encode("frame"));
  const frame: ArrayBuffer = await display.receive();
  assert(decoder.decode(frame) === "frame", "binary sockets receive buffers");
  // @ts-expect-error binary sockets send only bytes
  const binaryOnly = await rejection(display.send("text"));
  assert(binaryOnly instanceof TypeError, "undeclared message types fail");

  const denied = await GreetingClient.connect({
    lazy: true,
    socketConnectionFactory: (url) =>
      new FakeMessageSocket(String(url)).deny() as never,
  });
  const rejected = await rejection(denied.browser.cdp());
  assert(rejected instanceof WebSocketConnectError, "opening refused");
  assert(rejected.closeCode === 1008 && rejected.permanent, "refusal policy");
  assert(rejected.code === "browser_not_found", "handshake reason");

  const custom = GreetingClient.withTransports({
    request: async () => undefined,
    streamMessages: async function* () {},
    close: async () => undefined,
  });
  const unavailable = await rejection(custom.browser.cdp());
  assert(
    unavailable instanceof WebSocketOpenerError,
    "clients without an opener cannot open raw sockets",
  );
}

void main();
"""


@pytest.fixture
def deployed(document: dict[str, Any]) -> dict[str, Any]:
    deployed = deepcopy(document)
    deployed["servers"] = [
        {
            "name": "primary",
            "url": "wss://api/ws",
            "x-canon-transport": {"type": "websocket", "messageEncoding": "json"},
        }
    ]
    deployed["x-canon-sockets"] = [
        {
            "name": "browser.cdp",
            "url": "wss://api/browser/cdp",
            "messageTypes": ["text", "binary"],
            "summary": "Proxy the Chrome DevTools Protocol.",
            "x-canon-protocol": {
                "name": "cdp",
                "version": "1.3",
                "encoding": "json",
                "schemas": [
                    "https://example.com/devtools-protocol/json/browser_protocol.json",
                    "https://example.com/devtools-protocol/json/js_protocol.json",
                ],
            },
            "closes": [
                {"code": 1008, "x-canon-code": "browser_not_found", "reason": "x"}
            ],
        },
        {
            "name": "browser.tabs.cdp",
            "url": "wss://api/tabs/{tab_id}/cdp",
            "messageTypes": ["text"],
            "variables": {"tab_id": {"default": "{tab_id}"}},
            "x-canon-protocol": {"name": "cdp", "schemas": ["./cdp.json"]},
        },
        {
            "name": "display.rfb",
            "url": "wss://api/display/rfb",
            "messageTypes": ["binary"],
        },
    ]
    return deployed


def _tools() -> tuple[str, str]:
    pnpm = shutil.which("pnpm.cmd") or shutil.which("pnpm")
    node = shutil.which("node.exe") or shutil.which("node")
    if pnpm is None or node is None:
        pytest.skip("Node.js and pnpm are required")
    return pnpm, node


def _sockets_only(document: dict[str, Any]) -> dict[str, Any]:
    return {"x-canon-sockets": document["x-canon-sockets"]}


@pytest.mark.parametrize("select", [dict, _sockets_only])
def test_generated_typescript_sockets_pass_messages_through(
    deployed: dict[str, Any],
    tmp_path: Path,
    select: Callable[[dict[str, Any]], dict[str, Any]],
) -> None:
    pnpm, node = _tools()
    write_typescript_runtime(
        select(deployed),
        tmp_path / "generated",
        TypeScriptClientOptions(
            client_name="GreetingClient",
            source="greeting.openrpc.json",
        ),
    )
    runner = tmp_path / "raw.test.ts"
    runner.write_text(dedent(_RUNNER), encoding="utf-8", newline="\n")

    compiled = tmp_path / "compiled"
    type_check = subprocess.run(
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
    assert type_check.returncode == 0, type_check.stdout + type_check.stderr

    behavior = subprocess.run(
        [node, str(compiled / "raw.test.js")],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert behavior.returncode == 0, behavior.stdout + behavior.stderr


def test_generated_typescript_sockets_are_prettier_formatted(
    deployed: dict[str, Any], tmp_path: Path
) -> None:
    pnpm, _ = _tools()
    output = tmp_path / "generated"
    write_typescript_runtime(deployed, output, TypeScriptClientOptions())

    formatting = subprocess.run(
        [pnpm, "exec", "prettier", "--check", str(output)],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )

    assert formatting.returncode == 0, formatting.stdout + formatting.stderr


def test_socket_url_parameters_cannot_share_a_typescript_name(
    deployed: dict[str, Any],
) -> None:
    socket = deployed["x-canon-sockets"][1]
    socket["url"] += "/{tabId}"
    socket["variables"]["tabId"] = {"default": "{tabId}"}
    with pytest.raises(UnsupportedSchemaError, match=r"tab_id.*tabId"):
        render_typescript_runtime(deployed, TypeScriptClientOptions())


def test_sockets_are_exported_without_binary_streams(
    deployed: dict[str, Any],
) -> None:
    files = render_typescript_runtime(deployed, TypeScriptClientOptions())

    assert "streams.ts" not in files
    assert "export class WebSocketClosedError" in files["core.ts"]
    assert 'from "./sockets.ts"' in files["index.ts"]
    assert "socketConnectionFactory?: SocketConnectionFactory" in files["client.ts"]
