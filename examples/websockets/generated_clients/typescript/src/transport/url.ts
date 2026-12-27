/** A request path, or a template from `path` that encodes it when sent. */
export type HttpPath = string | (() => string);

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

export function queryString(query: Record<string, unknown>): string {
  const pairs: string[] = [];
  for (const [name, value] of Object.entries(query)) {
    if (value == null) continue;
    for (const item of Array.isArray(value) ? value : [value])
      pairs.push(encoded(name) + "=" + encoded(item));
  }
  return pairs.join("&");
}

export function scalar(value: unknown): string {
  if (
    typeof value === "string" ||
    typeof value === "boolean" ||
    (typeof value === "number" && Number.isFinite(value))
  )
    return String(value);
  throw new TypeError("Expected a finite number, boolean or string");
}

export function encoded(value: unknown): string {
  return encodeURIComponent(scalar(value)).replace(
    /[!'()*]/g,
    (char) => "%" + char.charCodeAt(0).toString(16).toUpperCase(),
  );
}
