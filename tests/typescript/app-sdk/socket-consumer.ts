import { createClient } from "./dist/index.js";

const api = createClient({ baseUrl: "/" });
void api.sessions.chat({ room: "lobby" });
void api.sessions.chat({ room: "lobby" }, { signal: AbortSignal.abort() });
void api.sessions.chat({ room: "lobby", loud: true });
// @ts-expect-error A query input keeps its declared type.
void api.sessions.chat({ room: "lobby", loud: "yes" });
// @ts-expect-error A socket needs its path variables.
void api.sessions.chat();
// @ts-expect-error Only the client configures its base URL.
void api.sessions.chat({ room: "a", baseUrl: "/other" });
