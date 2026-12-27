import subprocess
from textwrap import dedent

BROWSER_SOCKET = """
const assert = require("node:assert/strict");
const {
  GreetingClient,
  WebSocketConnectError,
  WebSocketRequestTimeoutError,
} = require("./compiled/generated");
class Socket {
  listeners = new Map();
  constructor(refused, status) {
    this.readyState = refused ? 0 : 1;
    if (refused)
      queueMicrotask(() => {
        this.readyState = 3;
        this.emit("error", { type: "error", status });
        this.emit("close", { code: 1006, reason: "" });
      });
  }
  addEventListener(type, callback) {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), callback]);
  }
  emit(type, event) {
    for (const callback of this.listeners.get(type) ?? []) callback(event);
  }
  send(frame) {
    const { id } = JSON.parse(frame);
    const data = JSON.stringify({ jsonrpc: "2.0", id, result: { text: "ok" } });
    if (id !== undefined) this.emit("message", { data });
  }
  close() {
    this.readyState = 3;
  }
}
const renewing = Symbol("renewing");
const failure = (client) => client.greeting.say({ name: "a" }).catch((e) => e);
async function connect(refusals, extra = {}) {
  const run = { sockets: 0, renewals: 0, states: [] };
  const renew = async ({ endpoint, signal }) => {
    assert(endpoint.url);
    assert(signal instanceof AbortSignal);
    run.renewals++;
  };
  run.client = await GreetingClient.connect({
    requestTimeoutMs: null,
    heartbeatIntervalMs: null,
    reconnectRandom: () => 0,
    onStateChange: (_, state) => run.states.push(state),
    socketFactory: () => new Socket(run.sockets++ < refusals),
    ...(extra === renewing ? { onCredentialsExpired: renew } : extra),
  }).catch((error) => {
    run.error = error;
  });
  return run;
}
"""


def _run(compiled_typescript_sdk, name: str, body: str) -> None:
    root, node = compiled_typescript_sdk
    runner = root / f"{name}.js"
    script = dedent(body).replace("// SOCKET", BROWSER_SOCKET)
    runner.write_text(script, encoding="utf-8")
    result = subprocess.run(
        [node, str(runner)], capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"{name} complete" in result.stdout


def test_refused_handshake_without_status_renews_and_retries_once(
    compiled_typescript_sdk,
):
    _run(
        compiled_typescript_sdk,
        "refused",
        """
        // SOCKET
        async function main() {
          const renewed = await connect(1, renewing);
          assert.equal((await renewed.client.greeting.say({ name: "a" })).text, "ok");
          assert.deepEqual([renewed.sockets, renewed.renewals], [2, 1]);
          await renewed.client.close();

          const refused = await connect(2, renewing);
          assert(refused.error instanceof WebSocketConnectError);
          assert.equal(refused.error.status, undefined);
          assert.deepEqual([refused.sockets, refused.renewals], [2, 1]);

          const unconfigured = await connect(1);
          assert(unconfigured.error instanceof WebSocketConnectError);
          assert.equal(unconfigured.error.renewal, undefined);
          assert.equal(unconfigured.sockets, 1);

          const failing = await connect(1, {
            onCredentialsExpired: async () => {
              throw new Error("renewal failed");
            },
          });
          assert(failing.error instanceof WebSocketConnectError);
          assert.equal(failing.error.renewal, "failed");
          assert.equal(failing.error.code, "credentials_renewal_failed");
          assert.equal(failing.error.cause.message, "renewal failed");
          assert.equal(failing.sockets, 1);

          for (const [status, expected] of [
            [401, [true]],
            [403, []],
            [undefined, [false]],
          ]) {
            const renewals = [];
            const visible = await connect(0, {
              onCredentialsExpired: ({ confirmed }) => void renewals.push(confirmed),
              socketFactory: () => new Socket(true, status),
            });
            assert.equal(visible.error.status, status);
            assert.deepEqual(renewals, expected);
          }

          const unsent = () => {
            throw new Error("no handshake was sent");
          };
          for (const option of ["credentials", "socketFactory"]) {
            let renewals = 0;
            const { error } = await connect(0, {
              onCredentialsExpired: () => void renewals++,
              [option]: unsent,
            });
            assert(error instanceof WebSocketConnectError);
            assert.equal(renewals, 0);
          }
          console.log("refused complete");
        }
        main().catch((e) => {
          console.error(e);
          process.exitCode = 1;
        });
        """,
    )


def test_flapping_server_renews_at_most_once_a_minute(compiled_typescript_sdk):
    _run(
        compiled_typescript_sdk,
        "flapping",
        """
        // SOCKET
        const now = performance.now.bind(performance);
        let elapsed = 0;
        performance.now = () => now() + elapsed;
        async function main() {
          let sockets = 0;
          let renewals = 0;
          const cycles = async (count) => {
            const target = sockets + 2 * count;
            while (sockets < target) await new Promise((next) => setTimeout(next, 1));
          };
          const { client } = await connect(0, {
            reconnect: true,
            onCredentialsExpired: () => void renewals++,
            socketFactory: () => {
              const socket = new Socket(++sockets % 2 === 0);
              if (socket.readyState === 1)
                setTimeout(() => socket.emit("close", { code: 1006 }), 0);
              return socket;
            },
          });
          await cycles(10);
          assert.equal(renewals, 1);
          elapsed = 60_000;
          await cycles(10);
          assert.equal(renewals, 2);
          await client.close();
          console.log("flapping complete");
        }
        main().catch((e) => {
          console.error(e);
          process.exitCode = 1;
        });
        """,
    )


def test_repeated_expiry_stops_unless_a_connection_stayed_open(
    compiled_typescript_sdk,
):
    _run(
        compiled_typescript_sdk,
        "expiry",
        """
        // SOCKET
        async function expiring(openMs, extra = {}) {
          const renewals = [];
          const run = await connect(0, {
            reconnect: true,
            onCredentialsExpired: ({ confirmed }) => void renewals.push(confirmed),
            socketFactory: () => {
              const socket = new Socket(false);
              sockets.push(socket);
              const reason = "credentials_expired";
              setTimeout(() => socket.emit("close", { code: 1008, reason }), openMs);
              return socket;
            },
            ...extra,
          });
          return { ...run, renewals };
        }
        const sockets = [];
        async function main() {
          const useless = await expiring(0);
          const error = await useless.client.closed;
          assert.equal(error.reason, "credentials_expired");
          assert.equal(sockets.length, 2);
          assert.deepEqual(useless.renewals, [true]);

          const working = await expiring(20, {
            reconnectInitialDelayMs: 1,
            reconnectMaxDelayMs: 5,
          });
          while (working.renewals.length < 3)
            await new Promise((next) => setTimeout(next, 1));
          assert.notEqual(working.client.state, "closed");
          await working.client.close();
          console.log("expiry complete");
        }
        main().catch((e) => {
          console.error(e);
          process.exitCode = 1;
        });
        """,
    )


def test_lazy_reconnect_retries_a_transient_first_connection(
    compiled_typescript_sdk,
):
    _run(
        compiled_typescript_sdk,
        "lazy",
        """
        // SOCKET
        async function main() {
          const lazy = { lazy: true, reconnect: true };
          const waiting = await connect(2, lazy);
          assert.equal((await waiting.client.greeting.say({ name: "a" })).text, "ok");
          assert.equal(waiting.sockets, 3);
          assert.deepEqual(waiting.states, ["connecting", "reconnecting", "connected"]);
          await waiting.client.close();

          const bounded = await connect(9, { ...lazy, reconnectMaxAttempts: 2 });
          const exhausted = await failure(bounded.client);
          assert(exhausted instanceof WebSocketConnectError);
          assert.equal(await bounded.client.closed, exhausted);
          assert.equal(bounded.sockets, 2);
          await bounded.client.close();

          const down = await connect(Infinity, { ...lazy, requestTimeoutMs: 20 });
          const late = await failure(down.client);
          assert(late instanceof WebSocketRequestTimeoutError);
          assert.equal(down.client.state, "reconnecting");
          await down.client.close();

          let attempts = 0;
          const denied = await connect(0, {
            ...lazy,
            socketFactory: () => {
              attempts++;
              return new Socket(true, 403);
            },
          });
          const permanent = await failure(denied.client);
          assert(permanent.permanent);
          assert.equal(attempts, 1);
          await denied.client.close();

          const eager = await connect(1, { reconnect: true });
          assert(eager.error instanceof WebSocketConnectError);
          assert.equal(eager.sockets, 1);
          console.log("lazy complete");
        }
        main().catch((e) => {
          console.error(e);
          process.exitCode = 1;
        });
        """,
    )
