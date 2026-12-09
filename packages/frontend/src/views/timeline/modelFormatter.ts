/** @implements WID-140 — one registry-backed display name for a model id, raw name or alias. */
/** @implements REQ-507 */
import { useMemo } from "react";
import { REGISTRY_JOURNAL_KINDS, useTool } from "@/components/AppBar/pipelineData";

export type ModelFormatter = (model: string | null | undefined) => string;

export interface RegistryModel {
  id: string;
  display_name?: string;
  aliases?: readonly string[];
  provider?: string;
  model?: string;
}

/** Canonical ids win over raw names and aliases; unknown models keep their raw id; a missing model formats as "". */
export function createModelFormatter(models: readonly RegistryModel[] | undefined): ModelFormatter {
  const names = new Map<string, string>();
  const add = (key: string | undefined, name: string) => {
    if (key && !names.has(key)) names.set(key, name);
  };
  const named = (models ?? []).filter((m) => m && typeof m.id === "string");
  for (const m of named) add(m.id, m.display_name || m.id);
  for (const m of named) {
    const name = m.display_name || m.id;
    add(m.model, name);
    if (m.provider && m.model) add(`${m.provider}/${m.model}`, name);
    for (const alias of m.aliases ?? []) add(alias, name);
  }
  return (model) => (model ? names.get(model) ?? model : "");
}

/** @implements CON-213 — the formatter keeps its identity while the model list is unchanged in content. */
export function useModelFormatter(): ModelFormatter {
  const registry = useTool("registry_get", { fields: "timeline" }, true, 0, REGISTRY_JOURNAL_KINDS);
  const models = registry.state === "ok" ? (registry.data?.models as RegistryModel[] | undefined) : undefined;
  const content = useMemo(() => JSON.stringify(models), [models]);
  // eslint-disable-next-line react-hooks/exhaustive-deps -- a reload yields a new array; only its content matters.
  return useMemo(() => createModelFormatter(models), [content]);
}
