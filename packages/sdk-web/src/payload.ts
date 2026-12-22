import type { ElementLike } from "./dom-types.ts";
import { buildCssPath } from "./css-path.ts";
import { resolveElementSpecId, resolveScreenSpecId } from "./spec-id.ts";
import { getBounds, getRole, getText } from "./element-info.ts";
import { redact as redactValue, DEFAULT_REDACT_PATTERN } from "./redact.ts";
import { redactRouteQuery } from "./route.ts";
import type { BreakpointPayload, StateData } from "./types.ts";

export interface BuildPayloadInput {
  app: string;
  version?: string;
  commit?: string;
  environment?: string;
  reporter?: string;
  sessionId: string;
  /** ISO-8601 timestamp; defaults to `new Date().toISOString()`. */
  capturedAt?: string;
  route: string;
  title: string;
  element: ElementLike;
  specIdFn?: (el: ElementLike) => string | null;
  state?: StateData | null;
  screenshot?: string | null;
  note?: string;
  redactPattern?: RegExp;
}

/**
 * Pure payload assembly: given an (possibly fake) element and the already
 * resolved page context, builds the exact `BreakpointCapture v1` body. No
 * DOM globals (`document`, `location`, `window`) are touched here — the
 * caller resolves those and passes plain values in, which is what makes
 * this testable with a fake DOM object.
 */
// @implements COM-2999
export function buildPayload(input: BuildPayloadInput): BreakpointPayload {
  const screenSpecId = resolveScreenSpecId(input.element);
  const elementSpecId = resolveElementSpecId(input.element, input.specIdFn);
  const redactPattern = input.redactPattern ?? DEFAULT_REDACT_PATTERN;

  const payload: BreakpointPayload = {
    schema: "spec-editor/breakpoint-capture/v1",
    app: input.app,
    session_id: input.sessionId,
    captured_at: input.capturedAt ?? new Date().toISOString(),
    screen: {
      route: redactRouteQuery(input.route, redactPattern),
      title: input.title,
      spec_id: screenSpecId ?? undefined,
    },
    element: {
      spec_id: elementSpecId ?? undefined,
      path: buildCssPath(input.element),
      role: getRole(input.element),
      text: getText(input.element),
      bounds: getBounds(input.element),
    },
  };

  if (input.version) payload.version = input.version;
  if (input.commit) payload.commit = input.commit;
  if (input.environment) payload.environment = input.environment;
  if (input.reporter) payload.reporter = input.reporter;

  if (input.state) {
    payload.state = redactValue(input.state, redactPattern);
  }
  if (input.screenshot) {
    payload.screenshot = input.screenshot;
  }
  if (input.note !== undefined && input.note !== "") {
    payload.note = input.note;
  }

  return payload;
}
