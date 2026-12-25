import { createClient } from "@example/api";

const api = createClient({ baseUrl: "https://example.com" });
await api.maße.höheÄndern({ höheInCm: "24" });
await api.close();
