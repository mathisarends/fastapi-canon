import { HttpError } from "./http-errors.js";
export { HttpError } from "./http-errors.js";
import { ProblemError, ProtocolError, problemFrom } from "./problem.js";

export type HttpOptions = { headers?: HeadersInit; signal?: AbortSignal };
export interface HttpConfig {
  baseUrl: string;
  headers?: HeadersInit;
  credentials?: RequestCredentials;
  fetch?: typeof globalThis.fetch;
}

interface Parameter {
  name: string;
  location: "path" | "query" | "header";
  required: boolean;
}

interface Operation {
  method: string;
  path: string;
  parameters?: readonly Parameter[];
  /** Request media types and how to encode each. */
  media?: Record<string, string>;
  bodyRequired?: boolean;
  /** Success statuses with their response media types and how to decode each. */
  responses: Record<string, Record<string, string>>;
}

const REDIRECTS = ["301", "302", "303", "307", "308"];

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
  return async function http<T>(
    op: Operation,
    input: object,
    options: HttpOptions,
  ): Promise<T> {
    const signal = options.signal
      ? AbortSignal.any([lifetime, options.signal])
      : lifetime;
    signal.throwIfAborted();
    const data = input as Record<string, unknown>;
    const headers = new Headers(config.headers);
    new Headers(options.headers).forEach((value, key) =>
      headers.set(key, value),
    );
    const accept = [
      ...new Set(Object.values(op.responses).flatMap((media) => Object.keys(media))),
    ].join(", ");
    if (accept && !headers.has("Accept")) headers.set("Accept", accept);
    const query: string[] = [];
    let path = op.path;
    for (const p of op.parameters ?? []) {
      const raw = Object.hasOwn(data, p.name) ? data[p.name] : undefined;
      if (raw == null) {
        if (p.required)
          throw new TypeError(`Missing ${p.location} parameter ${p.name}`);
        continue;
      }
      if (p.location === "path")
        path = path.split(`{${p.name}}`).join(encoded(raw));
      else if (p.location === "header") headers.set(p.name, scalar(raw));
      else
        for (const value of Array.isArray(raw) ? raw : [raw])
          query.push(encoded(p.name) + "=" + encoded(value));
    }
    if (path.split("/").some((part) => /^(?:\.|%2e){1,2}$/i.test(part)))
      throw new TypeError("Dot segments are invalid in HTTP paths");
    const url = new URL(base);
    url.pathname = base.pathname.replace(/\/+$/, "") + path;
    url.search = query.join("&");
    const body = requestBody(op, data.body, headers);
    const response = await (config.fetch ?? globalThis.fetch)(url, {
      method: op.method,
      headers,
      signal,
      redirect: "manual",
      ...(body === undefined ? {} : { body }),
      ...(config.credentials === undefined
        ? {}
        : { credentials: config.credentials }),
    });
    const redirects = REDIRECTS.filter((status) =>
      Object.hasOwn(op.responses, status),
    );
    if (
      redirects.length &&
      (response.type === "opaqueredirect" ||
        redirects.includes(String(response.status)))
    )
      return response as T;
    if (
      !response.ok &&
      !(response.status === 304 && Object.hasOwn(op.responses, "304"))
    ) {
      const media = mediaType(response);
      const text = await response.text();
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
    const content = op.responses[String(response.status)];
    if (!content) {
      await response.body?.cancel();
      throw new ProtocolError(`Undeclared HTTP status ${response.status}`);
    }
    if (
      op.method === "HEAD" ||
      [204, 205, 304].includes(response.status) ||
      !Object.keys(content).length
    ) {
      await response.body?.cancel();
      return undefined as T;
    }
    const media = mediaType(response);
    const match = [media, media.split("/")[0] + "/*", "*/*"].find((key) =>
      Object.hasOwn(content, key),
    );
    const kind = match && content[match];
    if (!kind) {
      await response.body?.cancel();
      throw new ProtocolError(
        `Undeclared response media type ${media || "(missing)"}`,
      );
    }
    if (kind === "json") {
      const text = await response.text();
      try {
        return JSON.parse(text) as T;
      } catch (cause) {
        throw new ProtocolError("Invalid JSON success response", { cause });
      }
    }
    return (
      kind === "text" ? await response.text() : await response.blob()
    ) as T;
  };
}

function requestBody(
  op: Operation,
  input: unknown,
  headers: Headers,
): BodyInit | undefined {
  const media = op.media ?? {};
  const names = Object.keys(media);
  if (!names.length) return undefined;
  if (input === undefined) {
    if (op.bodyRequired) throw new TypeError("Missing request body");
    return undefined;
  }
  let name = names[0]!;
  let value: unknown = input;
  if (names.length > 1) {
    if (
      !isObject(input) ||
      typeof input.contentType !== "string" ||
      !Object.hasOwn(media, input.contentType)
    )
      throw new TypeError("Select a declared request contentType");
    name = input.contentType;
    value = input.value;
  }
  const kind = media[name];
  if (kind === "multipart") {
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
  if (kind === "json") {
    const json = JSON.stringify(value);
    if (json === undefined) throw new TypeError("Expected a JSON request body");
    return json;
  }
  if (kind === "form") {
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
  if (kind === "text") return scalar(value);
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
