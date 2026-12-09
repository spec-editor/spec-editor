/**
 * validationStore — the last validation result the panel's own "Validate"
 * button produced, shared read-only with other views.
 *
 * @implements CON-032 — the dashboard's validation counts come from here, so
 * the dashboard never starts a validation run itself (WID-058): only the
 * panel's button runs it and publishes the result.
 */
import { useSyncExternalStore } from "react";
import type { ValidationResult } from "@/components/ValidationPanel";

let last: ValidationResult | null = null;
let lastAt: number | null = null;
const listeners = new Set<() => void>();

export function publishValidation(result: ValidationResult | null, at: number | null = result ? Date.now() : null): void {
  last = result;
  lastAt = result ? at : null;
  listeners.forEach((l) => l());
}

export function useLastValidation(): ValidationResult | null {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => last,
    () => null,
  );
}

/** @implements REQ-391 — when the shared last validation finished (ms), null while there is none. */
export function useLastValidationAt(): number | null {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => lastAt,
    () => null,
  );
}
