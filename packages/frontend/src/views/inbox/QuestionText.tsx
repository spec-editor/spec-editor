/**
 * @implements COM-580
 *
 * `render_question_text`: renders a question's text with every known model
 * identifier as a link carrying `data-element-id`. An id the
 * caller's `resolve` cannot open (returns null) stays plain text.
 */
import type { ReactNode } from "react";
import { ElementTicker } from "@/components/ElementTicker";

export const QUESTION_ID_PATTERN = /\b[A-Z][A-Z0-9]*-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*/g;

export function extractQuestionIds(text: string): string[] {
  return [...new Set(text.match(QUESTION_ID_PATTERN) ?? [])];
}

export interface QuestionTextProps {
  text: string;
  /** Returns the open handler for a known id, or null when no object exists. */
  resolve?: (id: string) => (() => void) | null;
  className?: string;
}

export function QuestionText({ text, resolve, className }: QuestionTextProps) {
  const parts: ReactNode[] = [];
  let last = 0;
  for (const match of text.matchAll(QUESTION_ID_PATTERN)) {
    const id = match[0];
    const start = match.index ?? 0;
    const open = resolve?.(id) ?? null;
    if (!open) continue;
    if (start > last) parts.push(text.slice(last, start));
    parts.push(
      <ElementTicker key={`${start}-${id}`} id={id} className="inbox-question-id-link" onSelect={() => open()} />,
    );
    last = start + id.length;
  }
  if (last < text.length) parts.push(text.slice(last));
  return (
    <p className={className}>
      {parts}
    </p>
  );
}
