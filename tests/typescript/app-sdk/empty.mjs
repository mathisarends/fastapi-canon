import { createClient } from "./dist/index.js";

const api = createClient({ baseUrl: process.argv[2] });
await api.jobs.start();
await api.jobs.upload({ body: new Blob(["bytes"]) });
await api.jobs.resume();
await api.jobs.cancel();
await api.jobs.stop();
await api.close();
