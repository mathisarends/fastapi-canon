import { createClient } from "./dist/index.js";

type Exact<A, B> =
  (<T>() => T extends A ? 1 : 2) extends <T>() => T extends B ? 1 : 2
    ? true
    : false;
type Result<F extends (...args: never[]) => unknown> = Awaited<ReturnType<F>>;

const api = createClient({ baseUrl: "/" });
const { cancel, resume, start, stop, upload } = api.jobs;
const results: [
  Exact<Result<typeof start>, void>,
  Exact<Result<typeof upload>, void>,
  Exact<Result<typeof resume>, void>,
  Exact<Result<typeof cancel>, void>,
  Exact<Result<typeof stop>, void>,
] = [true, true, true, true, true];
void results;
