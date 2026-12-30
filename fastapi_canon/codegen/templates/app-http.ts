import type { ClientConfig, sessionAuth } from "./auth.ts";
import { queryString, scalar, type HttpPath } from "./url.ts";
import { decodeFields, encodeFields } from "./fields.ts";
import { expireAfter, httpFailure } from "./http-errors.ts";
export { HttpError } from "./http-errors.ts";
import { ProtocolError, TransportError } from "./problem.ts";

export type HttpOptions = {
  headers?: HeadersInit;
  signal?: AbortSignal;
  /**
   * Limit for the whole call, or for opening a download with `.stream()`. It
   * replaces the client's; `null` disables it.
   */
  timeoutMs?: number | null;
  /** Let the request outlive the page, for example on unload. */
  keepalive?: boolean;
  cache?: RequestCache;
};
/** The caller's options with what a generated method adds to them. */
export interface HttpRequest extends HttpOptions {
  operation?: string;
  responses?: Readonly<Record<number, readonly string[]>>;
  /** Query parameters by wire name; an array repeats its name. */
  query?: Record<string, unknown>;
  /** Header parameters by wire name; they replace the caller's headers. */
  header?: Record<string, unknown>;
  body?: unknown;
  /** The body's media type, or those a `{ contentType, value }` body selects. */
  contentType?: string | readonly string[];
  /** Accepted response media types, which also select the decoding. */
  accept?: string;
  /** Return redirect responses instead of rejecting them. */
  redirect?: "manual";
  /** Return the accepted response with its body unread. */
  stream?: boolean;
}

export interface Download<Args extends unknown[]> {
  (...args: Args): Promise<Blob>;
  /**
   * Resolves once the response is accepted, before its body arrives. Read or
   * cancel the body. `timeoutMs` no longer applies to it, `signal` still does.
   */
  stream(...args: Args): Promise<Response>;
}

export function download<Args extends unknown[]>(
  call: (stream: boolean, ...args: Args) => Promise<unknown>,
): Download<Args> {
  return Object.assign(
    (...args: Args) => call(false, ...args) as Promise<Blob>,
    { stream: (...args: Args) => call(true, ...args) as Promise<Response> },
  );
}

export type Http = ReturnType<typeof createHttp>;

const JSON_MEDIA = "application/json";
const REDIRECTS = [301, 302, 303, 307, 308];

export function createHttp(
  config: ClientConfig,
  callSignal: (signal?: AbortSignal) => AbortSignal,
  fetchFor: ReturnType<typeof sessionAuth>["fetchFor"],
) {
  const { retryAttempts = 0 } = config;
  if (!Number.isSafeInteger(retryAttempts) || retryAttempts < 0)
    throw new RangeError("retryAttempts must be a nonnegative integer");
  const fetch = config.fetch ?? globalThis.fetch;
  const sendOnce = fetchFor("http", fetch);
  const base = new URL(config.baseUrl);
  if (
    !["http:", "https:"].includes(base.protocol) ||
    base.search ||
    base.hash ||
    base.username ||
    base.password
  ) {
    throw new TypeError(
      "baseUrl must be an HTTP(S) URL with an optional path prefix",
    );
  }
  async function send<T>(
    method: string,
    target: HttpPath,
    request: HttpRequest = {},
    idempotent = false,
  ): Promise<T> {
    const signal = callSignal(request.signal);
    const deadline = new AbortController();
    const stop = expireAfter(
      request.timeoutMs === undefined ? config.timeoutMs : request.timeoutMs,
      (error) => deadline.abort(error),
    );
    try {
      return await exchange<T>(method, target, request, {
        idempotent,
        signal: AbortSignal.any([signal, deadline.signal]),
      });
    } finally {
      stop();
    }
  }
  async function exchange<T>(
    method: string,
    target: HttpPath,
    request: HttpRequest,
    { idempotent, signal }: { idempotent: boolean; signal: AbortSignal },
  ): Promise<T> {
    signal.throwIfAborted();
    const headers = new Headers(config.headers);
    new Headers(request.headers).forEach((value, key) =>
      headers.set(key, value),
    );
    for (const [name, value] of Object.entries(request.header ?? {}))
      if (value != null) headers.set(name, scalar(value));
    const accept = request.accept ?? JSON_MEDIA;
    if (!headers.has("Accept")) headers.set("Accept", accept);
    const path = typeof target === "string" ? target : target();
    if (path.split("/").some((part) => /^(?:\.|%2e){1,2}$/i.test(part)))
      throw new TypeError("Dot segments are invalid in HTTP paths");
    const url = new URL(base);
    url.pathname = base.pathname.replace(/\/+$/, "") + path;
    url.search = queryString(request.query ?? {});
    const body = requestBody(request, headers);
    const sendRequest =
      idempotent && retryAttempts && replayable(body)
        ? fetchFor("http", retryFetch(fetch, retryAttempts))
        : sendOnce;
    const response = await sendRequest(url, {
      method,
      headers,
      signal,
      redirect: "manual",
      ...(body === undefined ? {} : { body }),
      ...(request.keepalive === undefined
        ? {}
        : { keepalive: request.keepalive }),
      ...(request.cache === undefined ? {} : { cache: request.cache }),
      ...(config.credentials === undefined
        ? {}
        : { credentials: config.credentials }),
    });
    if (request.redirect === "manual" && response.type === "opaqueredirect")
      return response as T;
    const declared = request.responses?.[response.status];
    if (request.responses && !declared && response.status < 400) {
      await response.body?.cancel();
      throw new ProtocolError(`Undeclared HTTP status ${response.status}`, {
        status: response.status,
      });
    }
    if (request.redirect === "manual" && REDIRECTS.includes(response.status))
      return response as T;
    if (!response.ok && response.status !== 304) {
      const media = mediaType(response);
      let text: string;
      try {
        text = await response.text();
      } catch (cause) {
        signal.throwIfAborted();
        throw httpFailure(response, undefined, { cause });
      }
      let details: unknown = text;
      if (text && isJson(media)) {
        try {
          details = JSON.parse(text);
        } catch {
          /* Preserve non-JSON error text. */
        }
      }
      throw httpFailure(response, details);
    }
    const value = await decoded(method, response, {
      accepted:
        declared ??
        accept
          .split(",")
          .map((entry) => entry.split(";")[0]!.trim().toLowerCase()),
      signal,
      stream: request.stream,
    });
    return decodeFields(
      "response",
      request.operation ?? "",
      value,
      `${response.status}:${mediaType(response)}`,
    ) as T;
  }
  const verb =
    (method: string) =>
    <T>(path: HttpPath, request?: HttpRequest, idempotent = false) =>
      send<T>(method, path, request, idempotent);
  return {
    get: verb("GET"),
    head: verb("HEAD"),
    post: verb("POST"),
    put: verb("PUT"),
    patch: verb("PATCH"),
    delete: verb("DELETE"),
    options: verb("OPTIONS"),
  };
}

function replayable(body: BodyInit | undefined): boolean {
  return (
    body === undefined ||
    typeof body === "string" ||
    body instanceof Blob ||
    body instanceof ArrayBuffer ||
    ArrayBuffer.isView(body) ||
    body instanceof URLSearchParams
  );
}

function retryFetch(
  fetch: typeof globalThis.fetch,
  remaining: number,
): typeof globalThis.fetch {
  return async (input, init) => {
    for (;;) {
      init?.signal?.throwIfAborted();
      try {
        return await fetch(input, init);
      } catch (error) {
        init?.signal?.throwIfAborted();
        if (!remaining || !networkFailure(error)) throw error;
        remaining--;
      }
    }
  };
}

function networkFailure(error: unknown): boolean {
  if (!(error instanceof TypeError) || error.name !== "TypeError") return false;
  // Browsers report network failures as TypeError without a cause.
  const cause = error.cause;
  if (cause === undefined) return true;
  return (
    isObject(cause) &&
    typeof cause.code === "string" &&
    [
      "ECONNRESET",
      "ECONNREFUSED",
      "EPIPE",
      "ETIMEDOUT",
      "EAI_AGAIN",
      "UND_ERR_SOCKET",
      "UND_ERR_CONNECT_TIMEOUT",
      "UND_ERR_HEADERS_TIMEOUT",
    ].includes(cause.code)
  );
}

async function decoded(
  method: string,
  response: Response,
  {
    accepted,
    signal,
    stream,
  }: {
    accepted: readonly string[];
    signal: AbortSignal;
    stream: boolean | undefined;
  },
): Promise<unknown> {
  const media = mediaType(response);
  if (
    method === "HEAD" ||
    [204, 205, 304].includes(response.status) ||
    !accepted.length
  ) {
    await response.body?.cancel();
    return undefined;
  }
  const match = [media, media.split("/")[0] + "/*", "*/*"].find((key) =>
    accepted.includes(key),
  );
  if (!media || !match) {
    await response.body?.cancel();
    throw new ProtocolError(
      media
        ? `Undeclared response media type ${media}`
        : "Missing response Content-Type",
      { status: response.status },
    );
  }
  if (stream) return response;
  const kind = mediaKind(match);
  if (kind === "json") {
    const text = await received(response.text(), signal);
    try {
      return JSON.parse(text);
    } catch (cause) {
      throw new ProtocolError("Invalid JSON success response", { cause });
    }
  }
  return kind === "text"
    ? await received(response.text(), signal)
    : await received(response.blob(), signal);
}

async function received<T>(body: Promise<T>, signal: AbortSignal): Promise<T> {
  try {
    return await body;
  } catch (cause) {
    signal.throwIfAborted();
    throw new TransportError("HTTP response read failed", { cause });
  }
}

function requestBody(
  request: HttpRequest,
  headers: Headers,
): BodyInit | undefined {
  if (request.body === undefined) return undefined;
  const declared = request.contentType ?? JSON_MEDIA;
  let name: string;
  let value: unknown = request.body;
  if (typeof declared === "string") {
    name = declared;
  } else {
    if (
      !isObject(value) ||
      typeof value.contentType !== "string" ||
      !declared.includes(value.contentType)
    )
      throw new TypeError("Select a declared request contentType");
    name = value.contentType;
    value = value.value;
  }
  const media = name.split(";")[0]!.trim().toLowerCase();
  value = encodeFields("body", request.operation ?? "", value, media);
  if (media === "multipart/form-data") {
    const form = new FormData();
    for (const [k, v] of formFields(value)) {
      if (v instanceof Blob) form.append(k, v);
      else if (isObject(v) || Array.isArray(v))
        form.append(
          k,
          new Blob([JSON.stringify(v)], { type: "application/json" }),
        );
      else form.append(k, scalar(v));
    }
    headers.delete("Content-Type");
    return form;
  }
  headers.set("Content-Type", name);
  if (isJson(media)) {
    const json = JSON.stringify(value);
    if (json === undefined) throw new TypeError("Expected a JSON request body");
    return json;
  }
  if (media === "application/x-www-form-urlencoded") {
    const form = new URLSearchParams();
    for (const [key, field] of formFields(value)) {
      if (isObject(field) && !(field instanceof Blob)) {
        for (const [name, entry] of Object.entries(field))
          form.append(name, scalar(entry));
      } else {
        form.append(key, scalar(field));
      }
    }
    return form;
  }
  if (mediaKind(media) === "text") return scalar(value);
  return value as BodyInit;
}

function* formFields(value: unknown): Generator<[string, unknown]> {
  if (!isObject(value)) throw new TypeError("Expected form fields");
  for (const [key, field] of Object.entries(value)) {
    if (field == null) continue;
    for (const item of Array.isArray(field) ? field : [field])
      yield [key, item];
  }
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
function mediaType(response: Response): string {
  return (response.headers.get("content-type") ?? "")
    .split(";")[0]!
    .trim()
    .toLowerCase();
}
function isJson(media: string): boolean {
  return media === "application/json" || media.endsWith("+json");
}
// Mirrors the generator's media kinds, which also choose the TypeScript type.
function mediaKind(media: string): "json" | "text" | "binary" {
  if (isJson(media)) return "json";
  return media.startsWith("text/") ||
    media === "application/xml" ||
    media === "application/javascript" ||
    media.endsWith("+xml")
    ? "text"
    : "binary";
}
