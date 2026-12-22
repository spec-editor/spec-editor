/** Default field-name mask applied before any state leaves the browser. */
export const DEFAULT_REDACT_PATTERN = /(password|passwd|token|secret|cvv|card|iban|ssn)/i;

/**
 * Deep-clones `value`, dropping any object key that matches `pattern`
 * (checked against the key itself, case-insensitively when the pattern
 * says so). Arrays are walked without checking indices as "keys". Non
 * plain-object leaves (numbers, strings, booleans, null) pass through.
 */
export function redact<T>(value: T, pattern: RegExp = DEFAULT_REDACT_PATTERN): T {
  return redactInner(value, pattern) as T;
}

function redactInner(value: unknown, pattern: RegExp): unknown {
  if (Array.isArray(value)) {
    return value.map((item) => redactInner(item, pattern));
  }
  if (value && typeof value === "object") {
    const out: Record<string, unknown> = {};
    for (const [key, v] of Object.entries(value as Record<string, unknown>)) {
      if (pattern.test(key)) continue; // drop the field entirely
      out[key] = redactInner(v, pattern);
    }
    return out;
  }
  return value;
}
