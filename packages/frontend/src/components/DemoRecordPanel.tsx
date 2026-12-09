/**
 * «Record demo» on a detailed scenario, and its demo video with chapters.
 *
 * @implements WID-119
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { getMcpBaseUrl } from "@/mcp/McpClient";

interface Chapter {
  title: string;
  start: number;
  end: number;
}
interface DemoMedia {
  video: string;
  poster: string;
  chapters: Chapter[];
}
interface Host {
  id: string;
  title: string;
  kind?: string | null;
}
interface MissingStep {
  id: string;
  title: string;
}
interface RecordResult {
  status: "ok" | "needs_actions" | "error";
  steps?: MissingStep[];
  message?: string;
  output?: Array<{ step: string; title: string; ok: boolean; error?: string | null }>;
}

const mediaUrl = (base: string, rel: string) =>
  `${base}/files/stream?root=media&path=${encodeURIComponent(rel.replace(/^media\//, ""))}`;

const clock = (s: number) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;

export function DemoRecordPanel({ elementId }: { elementId: string }) {
  const mcp = useMcp();
  const videoRef = useRef<HTMLVideoElement>(null);
  const [media, setMedia] = useState<DemoMedia | null>(null);
  const [hosts, setHosts] = useState<Host[]>([]);
  const [host, setHost] = useState("HOST-local");
  const [lang, setLang] = useState("");
  const [confirmProd, setConfirmProd] = useState(false);
  const [missing, setMissing] = useState<MissingStep[]>([]);
  const [actions, setActions] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [output, setOutput] = useState<NonNullable<RecordResult["output"]>>([]);
  const base = getMcpBaseUrl();

  const load = useCallback(() => {
    mcp
      .callToolJson<{ attributes?: { media?: DemoMedia } }>("read_element", { element_id: elementId })
      .then((r) => setMedia(r.attributes?.media ?? null))
      .catch(() => setMedia(null));
  }, [mcp, elementId]);

  useEffect(load, [load]);

  // The stand is any HOST-* element, production included.
  useEffect(() => {
    mcp
      .callToolJson<{ hosts?: Record<string, Host[]> }>("list_hosts", {})
      .then((r) => {
        const all = Object.values(r.hosts ?? {}).flat();
        setHosts(all);
        if (all.length && !all.some((h) => h.id === "HOST-local")) setHost(all[0].id);
      })
      .catch(() => setHosts([]));
  }, [mcp]);

  const isProd = hosts.find((h) => h.id === host)?.kind === "prod";

  const record = () => {
    setBusy(true);
    setError(null);
    setOutput([]);
    mcp
      .callToolJson<RecordResult>("demo_record", {
        scenario_id: elementId,
        host,
        ...(lang ? { lang } : {}),
        ...(Object.keys(actions).length ? { actions } : {}),
        ...(isProd && confirmProd ? { confirm_production: true } : {}),
      })
      .then((r) => {
        if (r.status === "needs_actions") {
          setMissing(r.steps ?? []);
          return;
        }
        if (r.status === "error") {
          setError(r.message ?? "demo_record failed");
          return;
        }
        setMissing([]);
        setActions({});
        setOutput(r.output ?? []);
        load();
      })
      .catch((e: unknown) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setBusy(false));
  };

  return (
    <div className="demo-record-panel" data-spec-id="WID-119" data-testid="demo-record-panel">
      <div className="demo-record-controls">
        <label>
          Stand{" "}
          <select aria-label="Stand" value={host} onChange={(e) => setHost(e.target.value)} data-testid="demo-record-host">
            {!hosts.some((h) => h.id === host) && <option value={host}>{host}</option>}
            {hosts.map((h) => (
              <option key={h.id} value={h.id}>
                {h.id} {h.title}
                {h.kind === "prod" ? " (production)" : ""}
              </option>
            ))}
          </select>
        </label>
        <label>
          Language{" "}
          <input aria-label="Language" value={lang} placeholder="en" onChange={(e) => setLang(e.target.value)} data-testid="demo-record-lang" />
        </label>
        {isProd && (
          <label>
            <input type="checkbox" checked={confirmProd} onChange={(e) => setConfirmProd(e.target.checked)} data-testid="demo-record-confirm-prod" />{" "}
            Owner confirms steps that change data
          </label>
        )}
        <button type="button" onClick={record} disabled={busy} data-testid="demo-record-btn">
          {busy ? "Recording…" : "Record demo"}
        </button>
      </div>
      {missing.length > 0 && (
        <div className="demo-record-missing" data-testid="demo-record-missing">
          <div>UI action for each step without one (`goto /path`, `click selector`, `fill selector = text`):</div>
          {missing.map((s) => (
            <label key={s.id}>
              {s.id} {s.title}{" "}
              <input
                aria-label={`UI action for ${s.id}`}
                value={actions[s.id] ?? ""}
                onChange={(e) => setActions({ ...actions, [s.id]: e.target.value })}
                data-testid={`demo-record-action-${s.id}`}
              />
            </label>
          ))}
        </div>
      )}
      {error && <div role="alert">{error}</div>}
      {output.length > 0 && (
        <ul className="demo-record-output" data-testid="demo-record-output">
          {output.map((o) => (
            <li key={o.step}>
              {o.ok ? "✓" : "✗"} {o.step} {o.title}
              {o.error ? `: ${o.error}` : ""}
            </li>
          ))}
        </ul>
      )}
      {media && base && (
        <div className="demo-record-media" data-testid="demo-record-media">
          <img className="demo-record-poster" src={mediaUrl(base, media.poster)} alt="Demo poster" data-testid="demo-record-poster" />
          <video
            ref={videoRef}
            className="demo-record-video"
            src={mediaUrl(base, media.video)}
            poster={mediaUrl(base, media.poster)}
            controls
            data-testid="demo-record-video"
          />
          <ol className="demo-record-chapters" data-testid="demo-record-chapters">
            {media.chapters.map((c, i) => (
              <li key={i}>
                <button
                  type="button"
                  onClick={() => {
                    if (videoRef.current) videoRef.current.currentTime = c.start;
                  }}
                >
                  <span className="demo-record-time">{clock(c.start)}</span> {c.title}
                </button>
              </li>
            ))}
          </ol>
        </div>
      )}
    </div>
  );
}
