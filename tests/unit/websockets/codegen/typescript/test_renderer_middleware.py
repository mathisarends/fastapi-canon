import shutil
import subprocess
from textwrap import dedent


def test_middleware_public_types_are_strictly_checked(compiled_typescript_sdk):
    root, _ = compiled_typescript_sdk
    pnpm = shutil.which("pnpm.cmd") or shutil.which("pnpm")
    consumer = root / "middleware_types.ts"
    consumer.write_text(
        dedent("""
        import {GreetingClient, type WebSocketClientMiddleware,
          type WebSocketClientCall, type WebSocketClientCallOutcome,
          WebSocketResponseValidationError} from "./generated";
        // @ts-expect-error obsolete hook types are not exported
        import type { WebSocketClientHook } from "./generated";
        // @ts-expect-error connection loss has one current error type
        import { WebSocketConnectionClosed } from "./generated";
        const middleware: WebSocketClientMiddleware = {
          async request(call: WebSocketClientCall, next: () => Promise<unknown>) {
            const id: string = call.callId;
            const attempt: number = call.attempt;
            call.metadata.traceparent = id;
            // @ts-expect-error metadata values must be strings
            call.metadata.baggage = 42;
            call.params = {name: id + attempt};
            try {await next();} finally {
              const outcome: WebSocketClientCallOutcome | undefined = call.outcome;
              const duration: number | undefined = call.durationMs;
              if (outcome && "error" in outcome) void outcome.error;
              void duration;
            }
          },
        };
        void GreetingClient.connect({middleware: [middleware]});
        // @ts-expect-error obsolete client hooks are removed
        void GreetingClient.connect({hooks: []});
        // @ts-expect-error lifecycle state replaces onDisconnect
        void GreetingClient.connect({onDisconnect: () => {}});
        void new WebSocketResponseValidationError("work");
    """),
        encoding="utf-8",
    )
    checked = subprocess.run(
        [
            pnpm,
            "exec",
            "tsc",
            "--strict",
            "--target",
            "ES2021",
            "--rewriteRelativeImportExtensions",
            "--module",
            "Node16",
            "--moduleResolution",
            "Node16",
            "--lib",
            "ES2021,DOM,ESNext.Disposable",
            "--skipLibCheck",
            "--noEmit",
            str(consumer),
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr


def test_client_middleware_outcomes_retry_abort_and_cleanup(compiled_typescript_sdk):
    root, node = compiled_typescript_sdk
    runner = root / "middleware.js"
    runner.write_text(
        dedent("""
        const assert = require("node:assert/strict");
        const {WebSocketClientCore, defineRoute, defineStream,
          WebSocketRemoteError, WebSocketConnectionLostError, WebSocketConnectError,
          WebSocketResponseValidationError, WebSocketTransportError}
          = require("./compiled/generated/core");
        const timers = new Map(); let serial = 0;
        globalThis.setTimeout = (callback, delay) => {
          const id = ++serial; timers.set(id, {callback, delay}); return id;
        };
        globalThis.clearTimeout = id => timers.delete(id);
        async function settle() {
          for (let i = 0; i < 60; i++) await Promise.resolve();
        }
        function record(name, events, calls, cleanup) {
          return {async request(call, next) {
            const local = {}; events.push(`${name}:enter`); calls.push(call);
            try { await next(); }
            finally {
              assert(local); assert(call.outcome); events.push(`${name}:exit`);
              if (cleanup !== undefined) throw cleanup;
            }
          }};
        }
        function source(request, acquireError) {
          const transport = {request, async *streamMessages() {}, async close() {}};
          return {get: async () => {
            if (acquireError !== undefined) throw acquireError;
            return transport;
          }, async close() {}, retryDelayMs: () => 0};
        }
        async function main() {
          let elapsed = 0;
          Object.defineProperty(globalThis, "performance", {
            value: { now: () => elapsed }, configurable: true,
          });
          for (const mode of ["success", "remote", "transport", "validation",
            "acquisition", "serialization"]) {
            const calls = [], events = [];
            const failure = mode === "remote"
              ? new WebSocketRemoteError(-32000, "domain", "Domain failure")
              : mode === "acquisition" ? new WebSocketConnectError("Denied", true)
              : new WebSocketConnectionLostError(true);
            const core = new WebSocketClientCore(source(async () => {
              elapsed += 125;
              if (mode === "remote" || mode === "transport") throw failure;
              return "ok";
            }, mode === "acquisition" ? failure : undefined), {
              middleware: [record("outer", events, calls),
                record("inner", events, calls)],
            });
            const route = defineRoute({method: "work", connection: "primary",
              validateResult: value => {
                if (mode === "validation") throw new Error("invalid");
                return value;
              }});
            const params = {}; if (mode === "serialization") params.big = 1n;
            const result = await core.request(route, params).catch(e => e);
            assert.deepEqual(events, ["outer:enter", "inner:enter",
              "inner:exit", "outer:exit"]);
            assert.equal(calls[0], calls[1]);
            assert.equal(calls[0].attempt, 1); assert(calls[0].callId);
            assert.equal(calls[0].connection, "primary");
            assert(calls[0].durationMs >= 0);
            assert.equal(calls[0].durationMs, calls[0].outcome.durationMs);
            if (mode === "success") assert.equal(calls[0].durationMs, 125);
            if (mode === "success") assert.equal(calls[0].outcome.result, "ok");
            else {
              assert.equal(calls[0].outcome.error, result);
              if (mode === "validation")
                assert(result instanceof WebSocketResponseValidationError);
              else if (mode === "serialization")
                assert(result instanceof WebSocketTransportError);
              else assert.equal(result, failure);
            }
            await core.close(); assert.equal(timers.size, 0);
          }
          {
            const calls = [], events = [];
            const core = new WebSocketClientCore(source(async () => "wire"), {
              middleware: [record("results", events, calls)]
            });
            const result = await core.request(defineRoute({method: "converted",
              validateResult: raw => ({validated: raw})}));
            assert.equal(calls[0].outcome.result, result);
            assert.deepEqual(result, {validated: "wire"});
            await core.close();
          }
          let sent = 0; const calls = [], events = [];
          const core = new WebSocketClientCore(source(async () => {
            if (++sent === 1) throw new WebSocketConnectionLostError(false);
            return "ok";
          }), {retryAttempts: 1, middleware: [record("metrics", events, calls)],
          });
          const task = core.request(defineRoute({method: "work"}));
          await settle(); const timer = [...timers][0];
          assert.equal(timer[1].delay, 0);
          timers.delete(timer[0]); timer[1].callback();
          assert.equal(await task, "ok");
          assert.deepEqual(calls.map(c => c.attempt), [1, 2]);
          assert.equal(calls[0].callId, calls[1].callId);
          await core.close(); assert.equal(timers.size, 0);

          for (const failed of [true, false]) {
            const calls = [], events = [];
            const original = new WebSocketConnectionLostError(true);
            const cleanup = new WebSocketConnectionLostError(false);
            let sends = 0;
            const core = new WebSocketClientCore(source(async () => {
              sends++; if (failed) throw original; return "ok";
            }), {retryAttempts: 3, middleware: [record("outer", events, calls),
              record("inner", events, calls, cleanup)]});
            const result = await core.request(defineRoute({method: "work"}))
              .catch(e => e);
            assert.equal(result, failed ? original : cleanup);
            assert.equal(calls[0].outcome.error, result); assert.equal(sends, 1);
            await core.close(); assert.equal(timers.size, 0);
          }
          const cancelCalls = [], cancelEvents = [], controller = new AbortController();
          const reason = new Error("caller abort");
          const cancelled = new WebSocketClientCore({get: () => new Promise(() => {}),
            async close() {}}, {
              middleware: [record("metrics", cancelEvents, cancelCalls)]});
          const pending = cancelled.request(defineRoute({method: "work"}),
            undefined, {signal: controller.signal}).catch(e => e);
          await settle(); controller.abort(reason);
          assert.equal(await pending, reason); await settle();
          assert.equal(cancelCalls[0].outcome.error, reason);
          assert.equal(cancelCalls[0].transport, undefined);
          await cancelled.close(); assert.equal(timers.size, 0);

          const controls = [], controlEvents = [], queue = [];
          let waiting;
          const transport = {async request(method, params) {
            if (method.endsWith(".open")) {
              const value = {jsonrpc: "2.0", method: "updates",
                params: {streamId: "s", payload: {value: 1}}};
              if (waiting) {const resolve = waiting; waiting = undefined;
                resolve({value, done: false});} else queue.push(value);
              return {streamId: "s"};
            }
          }, streamMessages(signal) {return {[Symbol.asyncIterator]() {return {
            next() {if (queue.length) return Promise.resolve({value: queue.shift(),
              done: false}); return new Promise(resolve => {waiting = resolve;
              signal?.addEventListener("abort", () => resolve({done: true}),
                {once: true});});}, return: async () => ({done: true}),
          };}};}, async close() {}};
          const subscribed = new WebSocketClientCore(transport, {
            middleware: [record("metrics", controlEvents, controls)]});
          const stream = await subscribed.openMessageStream(
            defineStream({method: "updates"}));
          assert.deepEqual((await stream.next()).value, {value: 1});
          await stream.return();
          assert.deepEqual(controls.map(c => c.route.method),
            ["updates.open", "updates.cancel"]);
          assert(controls.every(c => "result" in c.outcome));
          await subscribed.close(); assert.equal(timers.size, 0);
          console.log("middleware complete");
        }
        main().catch(e => {console.error(e); process.exitCode = 1;});
    """),
        encoding="utf-8",
    )
    result = subprocess.run(
        [node, str(runner)], capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "middleware complete" in result.stdout
