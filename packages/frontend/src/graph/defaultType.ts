/**
 * Default diagram type rule.
 *
 * @implements COM-1222 — select_default_type
 * @implements COM-1221 — select_default_type: a pinned type survives the aspect
 * switch; else the aspect's default_diagram, then the methodology visual
 * hint, then the remembered last choice.
 */
import type { MethodologyAspect } from "@/edit/types";

export function selectDefaultType(
  aspect: MethodologyAspect | undefined,
  known: string[],
  opts: { pinned?: string | null; last?: string | null } = {},
): string {
  const ok = (id?: string | null): id is string => !!id && known.includes(id);
  if (ok(opts.pinned)) return opts.pinned;
  if (ok(aspect?.default_diagram)) return aspect!.default_diagram!;
  if (aspect?.visual?.graph) return "graph";
  if (ok(opts.last)) return opts.last;
  return known[0] ?? "graph";
}
