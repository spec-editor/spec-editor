/**
 * @implements CON-072
 * Local op-event log for AxisMatrix strokes (localStorage only; nothing is
 * sent over the network). One `ui/axis-stroke` event per committed or
 * cancelled stroke.
 */
export const OP_EVENT_LOG_KEY = "opEvents";
export const OP_EVENT_LOG_MAX = 500;

export interface OpEvent {
  type: string;
  ts: number;
  payload: Record<string, unknown>;
}

export function readOpEvents(): OpEvent[] {
  try {
    const raw = typeof localStorage === "undefined" ? null : localStorage.getItem(OP_EVENT_LOG_KEY);
    const parsed = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

export function writeOpEvent(type: string, payload: Record<string, unknown>): void {
  try {
    if (typeof localStorage === "undefined") return;
    const log = readOpEvents();
    log.push({ type, ts: Date.now(), payload });
    localStorage.setItem(OP_EVENT_LOG_KEY, JSON.stringify(log.slice(-OP_EVENT_LOG_MAX)));
  } catch {
    /* storage unavailable: the event is simply not kept */
  }
}

export function logAxisStroke(path: string, durationMs: number, cancelled: boolean): void {
  writeOpEvent("ui/axis-stroke", { path, duration_ms: Math.round(durationMs), cancelled });
}
