import assert from "node:assert/strict";
import { createClient } from "./dist/index.js";

const api = createClient({ baseUrl: process.argv[2] });
const results = [
  await api.jobs.start(),
  await api.jobs.upload({ body: new Blob(["bytes"]) }),
  await api.jobs.resume(),
  await api.jobs.cancel(),
  await api.jobs.stop(),
];
assert.equal(await api.jobs.current(), null);
await api.close();
assert.deepEqual(results, Array(5).fill(undefined));
