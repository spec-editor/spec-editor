import { DEFAULT_REDACT_PATTERN } from "./redact.ts";

/**
 * Redacts sensitive query parameter VALUES in a route string
 * (`location.pathname + location.search`), by parameter NAME, using the
 * same pattern applied to `state`. The pathname and non-matching
 * parameters are passed through unchanged; a matching parameter's value
 * becomes the literal `[redacted]` marker. Parameters without a value
 * (no `=`) are left as-is — there is no value to redact. Repeated
 * parameters are each redacted independently.
 *
 * `/orders?status=paid&token=abc` -> `/orders?status=paid&token=[redacted]`
 */
export function redactRouteQuery(route: string, pattern: RegExp = DEFAULT_REDACT_PATTERN): string {
  const qIndex = route.indexOf("?");
  if (qIndex === -1) return route;

  const pathname = route.slice(0, qIndex);
  const query = route.slice(qIndex + 1);
  if (!query) return route;

  const redacted = query
    .split("&")
    .map((pair) => {
      const eqIndex = pair.indexOf("=");
      if (eqIndex === -1) return pair; // no value to redact
      const rawName = pair.slice(0, eqIndex);
      if (pattern.test(decodeParam(rawName))) {
        return `${rawName}=[redacted]`;
      }
      return pair;
    })
    .join("&");

  return `${pathname}?${redacted}`;
}

function decodeParam(value: string): string {
  try {
    return decodeURIComponent(value.replace(/\+/g, " "));
  } catch {
    return value;
  }
}
