import subprocess
from textwrap import dedent


def test_reopen_callback_runs_only_for_a_live_reopened_stream(compiled_typescript_sdk):
    root, node = compiled_typescript_sdk
    runner = root / "reopen.js"
    runner.write_text(
        dedent("""
        const assert = require("node:assert/strict");
        const {
          WebSocketClientCore,
          WebSocketConnectionLostError,
          WebSocketTransportPool,
          defineNotification,
        } = require("./compiled/generated/core");
        class Transport {
          queue = [];
          closed = new Promise((resolve) => (this.disconnect = resolve));
          constructor(opened) {
            this.opened = opened;
          }
          push(values) {
            const message = { method: "updates", params: { streamId: "1", ...values } };
            if (this.wake) this.wake(message);
            else this.queue.push(message);
          }
          async request(method) {
            if (method === "updates.open") this.opened(this);
            return { streamId: "1" };
          }
          async *notifications() {
            void this.closed.then((error) => this.fail?.(error));
            while (true)
              yield this.queue.shift() ??
                (await new Promise((resolve, reject) => {
                  this.fail = reject;
                  this.wake = (message) => {
                    this.wake = undefined;
                    resolve(message);
                  };
                }));
          }
          async close() {
            this.disconnect();
          }
        }
        async function open(opened, options) {
          const transports = [];
          const pool = new WebSocketTransportPool({
            endpoints: [{ connection: "a", url: "ws://test" }],
            reconnect: true,
            requestTimeoutMs: null,
            open: async () => {
              const transport = new Transport(() => opened(transports.length));
              transports.push(transport);
              return transport;
            },
          });
          const core = new WebSocketClientCore(pool);
          const route = defineNotification({ method: "updates" });
          const stream = await core.openMessageStream(route, undefined, options);
          return { core, stream, transports };
        }
        async function main() {
          let calls = 0;
          const onReopen = () => void calls++;
          const ended = await open(() => {}, { onReopen });
          ended.transports[0].push({ payload: 1 });
          ended.transports[0].push({ complete: true });
          assert.equal((await ended.stream.next()).value, 1);
          assert.equal((await ended.stream.next()).done, true);
          assert.equal(calls, 0);
          await ended.core.close();

          for (const stop of ["abort", "return"]) {
            for (let offset = 0; offset < 16; offset++) {
              const controller = new AbortController();
              let run;
              let stopped = false;
              let late = false;
              const reopened = async (generation) => {
                if (generation !== 2) return;
                for (let tick = 0; tick < offset; tick++) await undefined;
                stopped = true;
                if (stop === "abort") controller.abort();
                else void run.stream.return();
              };
              run = await open(reopened, {
                signal: controller.signal,
                onReopen: () => {
                  late ||= stopped;
                },
              });
              const pending = run.stream.next();
              const lost = new WebSocketConnectionLostError(false, 1006);
              run.transports[0].disconnect(lost);
              assert.equal((await pending).done, true);
              assert.equal(late, false, `${stop} at microtask ${offset}`);
              await run.core.close();
            }
          }
          console.log("reopen complete");
        }
        main().catch((e) => {
          console.error(e);
          process.exitCode = 1;
        });
    """),
        encoding="utf-8",
    )
    result = subprocess.run(
        [node, str(runner)], capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "reopen complete" in result.stdout
