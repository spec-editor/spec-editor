"use client";

/**
 * AutoValidationPanel — the dashboard's panel for the last automatic
 * (hourly) validation: its time, error and warning counts and the open
 * findings, each opening its element; a failed run shows the failure.
 *
 * @implements WID-137
 *
 * Reads the newest `validation/continuous` journal record only (open findings =
 * its errors and warnings) — it never starts a validation run itself.
 */
import { useEffect, useState } from "react";
import { ElementTicker } from "../../components/ElementTicker";
import { useMcp } from "@/mcp/McpContext";

type Finding = unknown;
interface AutoRecord {
  run_at?: string;
  errors?: Finding[];
  warnings?: Finding[];
  failed?: string;
  error_count?: number;
  warning_count?: number;
  report?: string;
}

const ELEMENT_ID = /\b[A-Z][A-Z0-9]*(?:-[A-Z]+)*-\d+\b/g;

function findingText(f: Finding): string {
  if (typeof f === "string") return f;
  const m = (f as { message?: unknown } | null)?.message;
  return typeof m === "string" ? m : JSON.stringify(f);
}

export function AutoValidationPanel({ onSelectElement }: { onSelectElement: (id: string) => void }) {
  const mcp = useMcp();
  const [record, setRecord] = useState<AutoRecord | null | undefined>(undefined);

  useEffect(() => {
    let live = true;
    mcp
      .callToolJson<{ events?: { payload?: AutoRecord }[] }>("journal_query", {
        kinds: ["validation/continuous"],
        order: "desc",
        limit: 1,
      })
      .then((r) => live && setRecord(r.events?.[0]?.payload ?? null))
      .catch(() => live && setRecord(null));
    return () => {
      live = false;
    };
  }, [mcp]);

  const errors = record?.errors ?? [];
  const warnings = record?.warnings ?? [];
  const open = [...errors, ...warnings].map(findingText);

  return (
    <div data-spec-id="WID-137" data-testid="auto-validation-panel">
      <h4>Last automatic validation</h4>
      {record === undefined && <p>…</p>}
      {record === null && <p>No automatic validation has run yet.</p>}
      {record?.failed && (
        <p data-testid="auto-validation-failed">
          {record.run_at}: validation failed — {record.failed}
        </p>
      )}
      {record && !record.failed && (
        <>
          <p data-testid="auto-validation-summary">
            <time dateTime={record.run_at}>{record.run_at}</time> — errors: {record.error_count ?? errors.length}, warnings:{" "}
            {record.warning_count ?? warnings.length}
          </p>
          <ul data-testid="auto-validation-findings">
            {open.map((text, i) => {
              const id = text.match(ELEMENT_ID)?.[0];
              return (
                <li key={i} data-testid="auto-validation-finding">
                  {id && <ElementTicker id={id} onSelect={onSelectElement} />} {text}
                </li>
              );
            })}
          </ul>
        </>
      )}
    </div>
  );
}
