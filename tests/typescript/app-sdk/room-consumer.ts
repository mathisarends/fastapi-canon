import { createClient } from "./dist/index.js";

const api = createClient({ baseUrl: "/" });

async function join(signal: AbortSignal) {
  const room = await api.rooms.join(
    { room: "kitchen" },
    { signal, onGreeting: (name) => name.toUpperCase() },
  );
  await room.send({ answer: "hello" });
  // @ts-expect-error Only the server can send a greeting.
  await room.send({ room: "oops" });
  // @ts-expect-error Session options belong to the second argument.
  await api.rooms.join({ room: "kitchen", signal });
  // @ts-expect-error Bindings own the callback type.
  await api.rooms.join({ room: "kitchen" }, { onGreeting: 42 });
  const result: string = (await room.receive()).room;
  return result;
}
