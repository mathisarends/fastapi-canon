import { decodeFields, encodeFields } from "./fields.js";
import { HttpError } from "./http-errors.js";
export { HttpError } from "./http-errors.js";
import {
  ProblemError,
  ProtocolError,
  TransportError,
  problemFrom,
} from "./problem.js";

export type HttpOptions = {
  headers?: HeadersInit;
  signal?: AbortSignal;
  /** Let the request outlive the page, for example on unload. */
  keepalive?: boolean;
  cache?: RequestCache;
};
export interface HttpConfig {
  baseUrl: string;
  headers?: HeadersInit;
  credentials?: RequestCredentials;
  fetch?: typeof globalThis.fetch;
}

/** The caller's options with what a generated method adds to them. */
export interface HttpRequest extends HttpOptions {
  operation?: string;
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
}

/** A request path, or a template from `path` that encodes it when sent. */
export type HttpPath = string | (() => string);

export type Http = ReturnType<typeof createHttp>;

const JSON_MEDIA = "application/json";
const REDIRECTS = [301, 302, 303, 307, 308];

/** Encode each template value as one path segment. */
export function path(
  strings: TemplateStringsArray,
  ...values: unknown[]
): HttpPath {
  return () =>
    strings.reduce((result, part, index) => {
      const value = values[index - 1];
      if (value == null) throw new TypeError("Missing path parameter");
      return result + encoded(value) + part;
    });
}

export function createHttp(config: HttpConfig, lifetime: AbortSignal) {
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
  ): Promise<T> {
    const signal = request.signal
      ? AbortSignal.any([lifetime, request.signal])
      : lifetime;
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
    const response = await (config.fetch ?? globalThis.fetch)(url, {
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
    if (
      request.redirect === "manual" &&
      (response.type === "opaqueredirect" ||
        REDIRECTS.includes(response.status))
    )
      return response as T;
    if (!response.ok && response.status !== 304) {
      const media = mediaType(response);
      let text: string;
      try {
        text = await response.text();
      } catch (cause) {
        signal.throwIfAborted();
        throw new HttpError(response.status, undefined, response, { cause });
      }
      let details: unknown = text;
      if (text && isJson(media)) {
        try {
          details = JSON.parse(text);
        } catch {
          /* Preserve non-JSON error text. */
        }
      }
      const error = new HttpError(response, details);
      if (media === "application/problem+json") {
        const problem = problemFrom(error);
        if (problem) throw new ProblemError(problem);
      }
      throw error;
    }
    const value = await decoded(method, response, { accept, signal });
    return decodeFields(
      "response",
      request.operation ?? "",
      value,
      `${response.status}:${mediaType(response)}`,
    ) as T;
  }
  const verb =
    (method: string) =>
    <T>(path: HttpPath, request?: HttpRequest) =>
      send<T>(method, path, request);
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

async function decoded(
  method: string,
  response: Response,
  { accept, signal }: { accept: string; signal: AbortSignal },
): Promise<unknown> {
  const media = mediaType(response);
  // A success without a media type has no body to decode.
  if (
    method === "HEAD" ||
    [204, 205, 304].includes(response.status) ||
    !media
  ) {
    await response.body?.cancel();
    return undefined;
  }
  const accepted = accept
    .split(",")
    .map((entry) => entry.split(";")[0]!.trim().toLowerCase());
  const match = [media, media.split("/")[0] + "/*", "*/*"].find((key) =>
    accepted.includes(key),
  );
  if (!match) {
    await response.body?.cancel();
    throw new ProtocolError(`Undeclared response media type ${media}`);
  }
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

export function queryString(query: Record<string, unknown>): string {
  const pairs: string[] = [];
  for (const [name, value] of Object.entries(query)) {
    if (value == null) continue;
    for (const item of Array.isArray(value) ? value : [value])
      pairs.push(encoded(name) + "=" + encoded(item));
  }
  return pairs.join("&");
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

function scalar(value: unknown): string {
  if (
    typeof value === "string" ||
    typeof value === "boolean" ||
    (typeof value === "number" && Number.isFinite(value))
  )
    return String(value);
  throw new TypeError("Expected a finite number, boolean or string");
}
function encoded(value: unknown): string {
  return encodeURIComponent(scalar(value)).replace(
    /[!'()*]/g,
    (char) => "%" + char.charCodeAt(0).toString(16).toUpperCase(),
  );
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
