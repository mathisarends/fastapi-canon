import subprocess
from textwrap import dedent


def test_stream_recovery_overflow_and_iterator_cleanup_in_node(
    compiled_typescript_sdk,
):
    root, node = compiled_typescript_sdk
    runner = root / "streams.js"
    runner.write_text(
        dedent("""
        const assert = require("node:assert/strict");
        const {
          WebSocketClientCore,
          WebSocketTransportPool,
          WebSocketConnectionLostError,
          defineStream,
        } = require("./compiled/generated/core");
        const { WebSocketTransport } = require("./compiled/generated");
        async function until(condition) {
          for (let i = 0; i < 150; i++) {
            if (condition()) return;
            await Promise.resolve();
          }
          throw new Error("Streams did not progress");
        }
        class Transport {
          values = [];
          waiters = [];
          active = 0;
          opened = 0;
          finished = false;
          closed = new Promise((resolve) => {
            this.resolveClosed = resolve;
          });
          streamMessages(signal) {
            this.active++;
            let returned = false;
            const transport = this;
            return {
              [Symbol.asyncIterator]() {
                return {
                  next: () => transport.next(signal),
                  async return() {
                    if (!returned) {
                      transport.active--;
                      returned = true;
                    }
                    return { done: true };
                  },
                };
              },
            };
          }
          next(signal) {
            if (signal?.aborted) return Promise.resolve({ done: true });
            if (this.values.length)
              return Promise.resolve({ done: false, value: this.values.shift() });
            if (this.error) return Promise.reject(this.error);
            return new Promise((resolve, reject) => {
              const abort = () => {
                this.waiters = this.waiters.filter((item) => item !== waiter);
                waiter.clean();
                resolve({ done: true });
              };
              const waiter = {
                resolve,
                reject,
                clean: () => signal?.removeEventListener("abort", abort),
              };
              this.waiters.push(waiter);
              signal?.addEventListener("abort", abort, { once: true });
            });
          }
          emit(value, streamId = "1") {
            const message = {
              method: "update",
              params: { streamId, payload: { value } },
            };
            const waiter = this.waiters.shift();
            if (waiter) {
              waiter.clean();
              waiter.resolve({ done: false, value: message });
            } else this.values.push(message);
          }
          drop() {
            this.error = new WebSocketConnectionLostError(false, 1012);
            this.resolveClosed(this.error);
            for (const waiter of this.waiters.splice(0)) {
              waiter.clean();
              waiter.reject(this.error);
            }
          }
          async request(method) {
            if (method === "update.open") return { streamId: String(++this.opened) };
            assert.equal(method, "update.cancel");
          }
          async close() {
            this.finished = true;
            this.resolveClosed();
          }
        }
        const route = defineStream({ method: "update", connection: "a" });
        function pool(factory, options = {}) {
          return new WebSocketTransportPool({
            endpoints: [{ connection: "a", url: "ws://test" }],
            open: factory,
            requestTimeoutMs: null,
            ...options,
          });
        }
        async function main() {
          const transports = [],
            states = [];
          const source = pool(
            async () => {
              const transport = new Transport();
              transports.push(transport);
              return transport;
            },
            { reconnect: true, onStateChange: (...event) => states.push(event) },
          );
          const core = new WebSocketClientCore(source);
          const one = await core.openMessageStream(route, undefined, { onReopen() {} });
          const two = await core.openMessageStream(route, undefined, { onReopen() {} });
          for (let generation = 0; generation < 11; generation++) {
            const a = one.next(),
              b = two.next();
            if (generation) transports.at(-1).drop();
            await until(
              () =>
                transports.length === generation + 1 &&
                transports.at(-1).waiters.length === 1 &&
                transports.at(-1).opened === 2,
            );
            transports.at(-1).emit(generation);
            transports.at(-1).emit(generation, "2");
            assert.deepEqual((await a).value, { value: generation });
            assert.deepEqual((await b).value, { value: generation });
            assert.equal(transports.at(-1).active, 1);
            assert.ok(
              transports.slice(0, -1).every((transport) => transport.active === 0),
            );
            assert.ok(
              transports
                .slice(0, -1)
                .every((transport) => transport.waiters.length === 0),
            );
          }
          assert.equal(
            states.filter((event) => event[1] === "reconnecting").length,
            10,
          );
          await one.return();
          await two.return();
          await core.close();
          assert.ok(transports.every((transport) => transport.active === 0));

          const strictTransport = new Transport();
          const strict = new WebSocketClientCore(strictTransport, {streamQueueSize: 1});
          const slow = await strict.openMessageStream(route);
          const fast = await strict.openMessageStream(route);
          strictTransport.emit(1);
          strictTransport.emit(2);
          strictTransport.emit(3, "2");
          assert.deepEqual((await fast.next()).value, {value: 3});
          await assert.rejects(slow.next(), {code: "stream_overflow"});
          assert.equal(strict.droppedStreamMessages, 1);
          await strict.close();
          assert.throws(() => new WebSocketClientCore(new Transport(), {
            streamOverflow: "bad",
          }), /streamOverflow/);

          const overflowTransport = new Transport(),
            reported = [];
          const overflowCore = new WebSocketClientCore(overflowTransport, {
            streamQueueSize: 1,
            streamOverflow: "drop_oldest",
            onStreamOverflow: (...event) => reported.push(event),
          });
          const stream = await overflowCore.openMessageStream(route);
          const first = stream.next();
          await until(() => overflowTransport.waiters.length === 1);
          overflowTransport.emit(1);
          assert.deepEqual((await first).value, { value: 1 });
          for (const value of [2, 3, 4]) overflowTransport.emit(value);
          await until(() => overflowCore.droppedStreamMessages === 2);
          assert.deepEqual(reported, [
            ["update", 1, "subscriber"],
            ["update", 2, "subscriber"],
          ]);
          assert.deepEqual((await stream.next()).value, { value: 4 });
          await stream.return();
          await overflowCore.close();

          for (const borrowed of [false, true]) {
            const transports = [];
            let openAgain;
            const source = pool(
              async () => {
                if (transports.length)
                  return new Promise((resolve) => {
                    openAgain = resolve;
                  });
                const transport = new Transport();
                transports.push(transport);
                return transport;
              },
              { reconnect: true },
            );
            const core = new WebSocketClientCore(source, { closeTransport: !borrowed });
            const left = await core.openMessageStream(route, undefined, { onReopen() {} });
            const right = await core.openMessageStream(route, undefined, { onReopen() {} });
            const a = left.next(),
              b = right.next();
            await until(
              () => transports.length === 1 && transports[0].waiters.length === 1,
            );
            transports[0].drop();
            await until(() => openAgain !== undefined);
            await left.return();
            assert.equal((await a).done, true);
            if (borrowed) {
              const next = new Transport();
              openAgain(next);
              await until(() => next.waiters.length === 1);
              next.emit("survivor");
              assert.deepEqual((await b).value, { value: "survivor" });
              const waiting = right.next();
              await core.close();
              assert.equal((await waiting).done, true);
              assert.equal(source.state, "connected");
            } else {
              await core.close();
              assert.equal((await b).done, true);
            }
            await right.return();
            await source.close();
          }

          class Socket {
            readyState = 1;
            listeners = new Map();
            addEventListener(type, fn) {
              const list = this.listeners.get(type) ?? [];
              list.push(fn);
              this.listeners.set(type, list);
            }
            send() {}
            close() {
              this.readyState = 3;
            }
            emit(value) {
              for (const fn of this.listeners.get("message") ?? [])
                fn({
                  data: JSON.stringify({
                    jsonrpc: "2.0",
                    method: "update",
                    params: { streamId: "1", payload: { value } },
                  }),
                });
            }
          }
          const socket = new Socket(),
            drops = [];
          const transport = await WebSocketTransport.open("ws://test", {
            socketFactory: () => socket,
            streamQueueSize: 1,
            streamOverflow: "drop_oldest",
            onStreamOverflow: (...event) => drops.push(event),
          });
          transport.startStreamMessages();
          for (const value of [1, 2, 3]) socket.emit(value);
          assert.equal(transport.droppedStreamMessages, 2);
          assert.deepEqual(drops, [
            [undefined, 1, "transport"],
            [undefined, 2, "transport"],
          ]);
          const messages = transport.streamMessages()[Symbol.asyncIterator]();
          assert.equal((await messages.next()).value.params.payload.value, 3);
          const signal = new AbortController();
          const waiting = transport
            .streamMessages(signal.signal)
            [Symbol.asyncIterator]()
            .next();
          signal.abort();
          assert.equal((await waiting).done, true);
          await transport.close();
          const crowded = new Socket();
          const overflowing = await WebSocketTransport.open("ws://test", {
            socketFactory: () => crowded,
            streamQueueSize: 1,
          });
          overflowing.startStreamMessages();
          crowded.emit(1);
          crowded.emit(2);
          assert.equal((await overflowing.closed).code, "stream_overflow");
          await overflowing.close();
          console.log("streams complete");
        }
        main().catch((error) => {
          console.error(error);
          process.exitCode = 1;
        });
    """),
        encoding="utf-8",
    )
    result = subprocess.run(
        [node, "--unhandled-rejections=strict", str(runner)],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "streams complete" in result.stdout, result.stdout + result.stderr
