/** Each consumer owns one cancellable subscription to the shared WebSocket connection. */
export function observe<T>(
  open: () => Promise<AsyncIterable<T>>,
  signal: AbortSignal,
): AsyncIterable<T> {
  return {
    [Symbol.asyncIterator]() {
      let pending: Promise<AsyncIterator<T>> | undefined;
      let done = false;
      const abort = () => {
        void finish().catch(() => {});
      };
      async function finish(): Promise<IteratorResult<T>> {
        if (!done) {
          done = true;
          signal.removeEventListener("abort", abort);
          await (await pending)?.return?.();
        }
        return { done: true, value: undefined };
      }
      return {
        async next() {
          signal.throwIfAborted();
          if (done) return { done: true, value: undefined };
          if (!pending) {
            signal.addEventListener("abort", abort, { once: true });
            pending = open().then((stream) => stream[Symbol.asyncIterator]());
          }
          try {
            const iterator = await pending;
            signal.throwIfAborted();
            if (done) return { done: true, value: undefined };
            const value = await iterator.next();
            signal.throwIfAborted();
            if (value.done) await finish();
            return value;
          } catch (error) {
            await finish().catch(() => {});
            signal.throwIfAborted();
            throw error;
          }
        },
        return: finish,
      };
    },
  };
}
