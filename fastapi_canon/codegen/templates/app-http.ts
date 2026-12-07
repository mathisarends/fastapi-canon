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
  key: string;
  location: "path" | "query" | "header";
  style: string;
  explode: boolean;
  required: boolean;
  json: boolean;
}

interface Operation {
  method: string;
  path: string;
  parameters: readonly Parameter[];
  media: Record<string, string>;
  bodyRequired: boolean;
  accept: string;
  responses: Record<string, Record<string, string>>;
}

export class HttpError extends Error {
  override readonly name = "HttpError";
  constructor(
    readonly response: Response,
    readonly details: unknown,
  ) {
    super(`HTTP ${response.status} ${response.statusText}`.trim());
  }
  get status(): number {
    return this.response.status;
  }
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
    if (op.accept && !headers.has("Accept")) headers.set("Accept", op.accept);
    const query: string[] = [];
    let path = op.path;
    for (const p of op.parameters) {
      const values =
        p.location === "path"
          ? data
          : data[p.location === "header" ? "headers" : "query"];
      const raw =
        isObject(values) && Object.hasOwn(values, p.key)
          ? values[p.key]
          : undefined;
      if (raw === undefined || (raw === null && !p.json)) {
        if (p.required)
          throw new TypeError(`Missing ${p.location} parameter ${p.name}`);
        continue;
      }
      const value = p.json ? JSON.stringify(raw) : raw;
      if (p.location === "header")
        headers.set(p.name, segment(p, value, scalar));
      else if (p.location === "query") query.push(...queryPairs(p, value));
      else path = path.split(`{${p.name}}`).join(segment(p, value, encoded));
    }
    if (path.split("/").some((part) => /^(?:\.|%2e){1,2}$/i.test(part)))
      throw new TypeError("Dot segments are invalid in HTTP paths");
    const url = new URL(base);
    url.pathname = base.pathname.replace(/\/+$/, "") + path;
    url.search = query.join("&");
    const body = requestBody(op, data.body, headers);
    const redirect = Object.keys(op.responses).some(
      (status) => status.startsWith("3") && status !== "304",
    );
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
    if (
      redirect &&
      (response.type === "opaqueredirect" ||
        (response.status !== 304 &&
          response.status >= 300 &&
          response.status < 400 &&
          (Object.hasOwn(op.responses, String(response.status)) ||
            Object.hasOwn(op.responses, "3XX"))))
    )
      return response as T;
    if (
      !response.ok &&
      !(
        response.status === 304 &&
        (Object.hasOwn(op.responses, "304") ||
          Object.hasOwn(op.responses, "3XX"))
      )
    ) {
      const text = await response.text();
      let details: unknown = text;
      if (text && isJson(mediaType(response))) {
        try {
          details = JSON.parse(text);
        } catch {
          /* Preserve non-JSON error text. */
        }
      }
      const error = new HttpError(response, details);
      const problem = problemFrom(error);
      if (problem) throw new ProblemError(problem);
      throw error;
    }
    const content =
      op.responses[String(response.status)] ??
      op.responses[response.status === 304 ? "3XX" : "2XX"] ??
      op.responses.default;
    if (!content)
      throw new ProtocolError(`Undeclared HTTP status ${response.status}`);
    if (
      op.method === "HEAD" ||
      [204, 205, 304].includes(response.status) ||
      !Object.keys(content).length
    )
      return undefined as T;
    const media = mediaType(response);
    const match = [media, media.split("/")[0] + "/*", "*/*"].find((key) =>
      Object.hasOwn(content, key),
    );
    const kind = match && content[match];
    if (!kind)
      throw new ProtocolError(
        `Undeclared response media type ${media || "(missing)"}`,
      );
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
  if (input === undefined) {
    if (op.bodyRequired) throw new TypeError("Missing request body");
    return undefined;
  }
  const names = Object.keys(op.media);
  let name: string | undefined = names[0];
  let value: unknown = input;
  if (names.length > 1) {
    if (
      !isObject(input) ||
      typeof input.contentType !== "string" ||
      !Object.hasOwn(op.media, input.contentType)
    )
      throw new TypeError("Select a declared request contentType");
    name = input.contentType;
    value = input.value;
  }
  if (!name) throw new TypeError("Unexpected request body");
  const kind = op.media[name];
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

function queryPairs(p: Parameter, value: unknown): string[] {
  const name = encoded(p.name);
  const pair = (key: string, val: unknown) => encoded(key) + "=" + encoded(val);
  if (p.style === "deepObject") {
    if (!isObject(value)) throw new TypeError(`Expected object for ${p.name}`);
    return Object.entries(value).map(([k, v]) =>
      pair(p.name + "[" + k + "]", v),
    );
  }
  const delimiter =
    p.style === "pipeDelimited"
      ? "%7C"
      : p.style === "spaceDelimited"
        ? "%20"
        : ",";
  if (Array.isArray(value)) {
    if (p.explode) return value.map((v) => pair(p.name, v));
    return [name + "=" + value.map(encoded).join(delimiter)];
  }
  if (isObject(value)) {
    const entries = Object.entries(value);
    return p.explode
      ? entries.map(([k, v]) => pair(k, v))
      : [
          name +
            "=" +
            entries
              .flatMap(([k, v]) => [encoded(k), encoded(v)])
              .join(delimiter),
        ];
  }
  return [pair(p.name, value)];
}

function segment(
  p: Parameter,
  value: unknown,
  encode: (v: unknown) => string,
): string {
  const matrix = p.style === "matrix",
    label = p.style === "label";
  const name = encode(p.name);
  const prefix = matrix ? ";" + name + "=" : label ? "." : "";
  const sep = p.explode && label ? "." : ",";
  if (Array.isArray(value))
    return prefix + value.map(encode).join(matrix && p.explode ? prefix : sep);
  if (isObject(value)) {
    const entries = Object.entries(value);
    if (p.explode)
      return (
        (matrix ? ";" : prefix) +
        entries
          .map(([k, v]) => encode(k) + "=" + encode(v))
          .join(matrix ? ";" : sep)
      );
    return (
      prefix + entries.flatMap(([k, v]) => [encode(k), encode(v)]).join(",")
    );
  }
  return prefix + encode(value);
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
