/**
 * @implements WID-111
 *
 * Time-zone aware date parts for the Agents timeline. Every displayed time is
 * read in the browser's local zone unless `utc` is set; copyable ISO
 * timestamps stay UTC (`toISOString`).
 */

export interface DateParts {
  year: number;
  month: number;
  date: number;
  hours: number;
  minutes: number;
  seconds: number;
}

export function dateParts(time: number, utc: boolean): DateParts {
  const d = new Date(time);
  return utc
    ? { year: d.getUTCFullYear(), month: d.getUTCMonth(), date: d.getUTCDate(), hours: d.getUTCHours(), minutes: d.getUTCMinutes(), seconds: d.getUTCSeconds() }
    : { year: d.getFullYear(), month: d.getMonth(), date: d.getDate(), hours: d.getHours(), minutes: d.getMinutes(), seconds: d.getSeconds() };
}

/** Epoch ms of local (or UTC) midnight-style boundary for the given calendar fields. */
export function makeTime(utc: boolean, year: number, month: number, date = 1): number {
  return utc ? Date.UTC(year, month, date) : new Date(year, month, date).getTime();
}

export function formatClock(time: number, utc: boolean): string {
  const p = dateParts(time, utc);
  const pad = (n: number) => (n < 10 ? `0${n}` : `${n}`);
  return `${pad(p.hours)}:${pad(p.minutes)}:${pad(p.seconds)}`;
}

/** Zone label shown once at the axis end, e.g. «MSK, UTC+3». */
export function zoneLabel(time: number, utc: boolean): string {
  if (utc) return "UTC";
  const abbr = new Intl.DateTimeFormat("en-US", { timeZoneName: "short" })
    .formatToParts(new Date(time))
    .find((x) => x.type === "timeZoneName")?.value;
  const off = -new Date(time).getTimezoneOffset();
  const sign = off < 0 ? "-" : "+";
  const abs = Math.abs(off);
  const h = Math.floor(abs / 60);
  const m = abs % 60;
  const offset = `UTC${sign}${h}${m ? `:${m < 10 ? `0${m}` : m}` : ""}`;
  return abbr && !abbr.startsWith("GMT") ? `${abbr}, ${offset}` : offset;
}
