/**
 * @implements WID-038
 *
 * Where an incident's segment on the delivery-source lane starts and ends.
 * An incident is a span from the moment it was opened to the moment it was
 * closed; a *still open* incident has no close time, so it has no natural
 * right edge. Instead of drawing it as a point at its open time (which reads
 * as "already over") it runs on to the current moment, and never past the
 * visible window's right edge — the segment ends exactly at the boundary, so
 * "still running" is what the eye sees.
 *
 * An open incident is one whose `end` is absent: the absence of a close time
 * *is* the open state, so there is no second way to spell it and no
 * `end === start` convention to keep in sync between the widget, the screen's
 * range/idle-gap arithmetic and the legend.
 */

/** The shape both the widget and the screen need to place an incident: opened
 * at `start`, closed at `end` — or still open, with no `end` at all. */
export interface IncidentSpan {
  start: number;
  /** Closed time, ms epoch. Absent while the incident is still open. */
  end?: number;
}

export function isIncidentOpen(incident: IncidentSpan): boolean {
  return incident.end === undefined;
}

/** The incident's end in data space (no window involved): its close time, or
 * `now` while it is still open. Used for the Timeline's full data range and
 * idle-gap spans, so an open incident occupies the axis up to now instead of
 * ending the moment it started. */
export function incidentDataEnd(incident: IncidentSpan, now: number): number {
  return incident.end ?? Math.max(incident.start, now);
}

/** The right edge of the drawn segment: a closed incident ends when it was
 * closed; an open one stretches to the current moment, clipped to the visible
 * window's right edge (`domainEnd`) so it reaches the boundary whenever now is
 * at or past it. Never before `start`, so an incident opened after the window
 * still degenerates to a visible minimum-width mark rather than a negative
 * width. */
export function incidentSegmentEnd(
  incident: IncidentSpan,
  now: number,
  domainEnd: number,
): number {
  if (incident.end !== undefined) return incident.end;
  return Math.max(incident.start, Math.min(now, domainEnd));
}
