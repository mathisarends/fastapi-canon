import { createClient } from "./dist/index.js";

const api = createClient({ baseUrl: "/" });
void api.sessions.chat({ room: "lobby" });
void api.sessions.chat({ room: "lobby" }, { signal: AbortSignal.abort() });
void api.sessions.chat({ room: "lobby", loud: true });
// @ts-expect-error A query input keeps its declared type.
void api.sessions.chat({ room: "lobby", loud: "yes" });
const url: string = api.sessions.chatUrl({ room: "lobby" });
void url;
void api.sessions.chatUrl({ room: "lobby", loud: true });
// @ts-expect-error A socket URL checks its query inputs.
void api.sessions.chatUrl({ room: "lobby", loud: "yes" });
// @ts-expect-error A socket URL needs its path variables.
void api.sessions.chatUrl({});
// @ts-expect-error A socket needs its path variables.
void api.sessions.chat();
// @ts-expect-error Only the client configures its base URL.
void api.sessions.chat({ room: "a", baseUrl: "/other" });
