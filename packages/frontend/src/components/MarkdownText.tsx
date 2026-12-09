/**
 * components/MarkdownText.tsx — small markdown renderer: paragraphs, headings,
 * lists, tables, code spans and fenced blocks; element ids become chips that
 * select the element; AS-IS/TO-BE blocks become two labelled panels. No
 * markdown syntax stays visible as literal characters.
 *
 * @implements CON-092
 */
import type { ReactNode } from "react";

const ID_PATTERN = /\b[A-Z]{2,5}-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*\b/;
const INLINE = new RegExp(`(\`[^\`]+\`|\\*\\*[^*]+\\*\\*|${ID_PATTERN.source})`, "g");

function inline(text: string, onSelect?: (id: string) => void): ReactNode[] {
  return text.split(INLINE).map((part, i) => {
    if (part.startsWith("`") && part.length > 1) return <code key={i}>{part.slice(1, -1)}</code>;
    if (part.startsWith("**") && part.length > 3) return <strong key={i}>{part.slice(2, -2)}</strong>;
    if (new RegExp(`^${ID_PATTERN.source}$`).test(part)) {
      return (
        <button key={i} type="button" className="element-id-chip" data-element-id={part} onClick={() => onSelect?.(part)}>
          {part}
        </button>
      );
    }
    return part;
  });
}

const cells = (row: string) => row.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
const TABLE_RULE = /^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$/;
/** A line that opens an AS-IS or TO-BE block: the label alone, bold or as a heading. */
const BLOCK_LABEL = /^\s*(?:#{1,6}\s*)?(?:\*\*)?(AS-IS|TO-BE)(?:[.:]?\*\*\s*[.:]?|[.:]|\s*$)\s*(.*)$/;

function blocks(lines: string[], onSelect?: (id: string) => void): ReactNode[] {
  const out: ReactNode[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (line.includes("|") && TABLE_RULE.test(lines[i + 1] ?? "")) {
      const head = cells(line);
      const rows: string[][] = [];
      for (i += 2; i < lines.length && lines[i].includes("|") && lines[i].trim(); i++) rows.push(cells(lines[i]));
      out.push(
        <table key={out.length}>
          <thead><tr>{head.map((c, k) => <th key={k}>{inline(c, onSelect)}</th>)}</tr></thead>
          <tbody>{rows.map((r, k) => <tr key={k}>{r.map((c, j) => <td key={j}>{inline(c, onSelect)}</td>)}</tr>)}</tbody>
        </table>,
      );
      continue;
    }
    if (line.trim().startsWith("```")) {
      const code: string[] = [];
      for (i++; i < lines.length && !lines[i].trim().startsWith("```"); i++) code.push(lines[i]);
      i++;
      out.push(<pre key={out.length}><code>{code.join("\n")}</code></pre>);
      continue;
    }
    const heading = /^(#{1,6})\s+(.*)$/.exec(line);
    if (heading) {
      const H = `h${Math.min(heading[1].length + 3, 6)}` as "h4";
      out.push(<H key={out.length}>{inline(heading[2], onSelect)}</H>);
      i++;
      continue;
    }
    const item = /^\s*(?:[-*]|\d+\.)\s+/;
    if (item.test(line)) {
      const ordered = /^\s*\d+\./.test(line);
      const items: string[] = [];
      for (; i < lines.length && item.test(lines[i]); i++) items.push(lines[i].replace(item, ""));
      const L = ordered ? "ol" : "ul";
      out.push(<L key={out.length}>{items.map((t, k) => <li key={k}>{inline(t, onSelect)}</li>)}</L>);
      continue;
    }
    if (!line.trim()) {
      i++;
      continue;
    }
    const para: string[] = [];
    const table = (k: number) => lines[k].includes("|") && TABLE_RULE.test(lines[k + 1] ?? "");
    for (; i < lines.length && lines[i].trim() && !/^(#{1,6}\s|```)/.test(lines[i].trim()) && !item.test(lines[i]) && !table(i); i++) {
      para.push(lines[i].trim());
    }
    out.push(<p key={out.length}>{inline(para.join(" "), onSelect)}</p>);
  }
  return out;
}

export function MarkdownText({ text, onSelect }: { text: string; onSelect?: (id: string) => void }) {
  const lines = text.split("\n");
  const labels = lines.flatMap((l, i) => (BLOCK_LABEL.test(l) ? [i] : []));
  const names = new Set(labels.map((i) => BLOCK_LABEL.exec(lines[i])![1]));
  if (names.size < 2) return <div className="markdown-text">{blocks(lines, onSelect)}</div>;
  return (
    <div className="markdown-text">
      {blocks(lines.slice(0, labels[0]), onSelect)}
      <div className="markdown-text-panels">
        {labels.map((start, k) => {
          const [, label, rest] = BLOCK_LABEL.exec(lines[start])!;
          return (
            <section key={start} className="markdown-text-panel" data-panel={label.toLowerCase()}>
              <h5>{label}</h5>
              {blocks([rest, ...lines.slice(start + 1, labels[k + 1] ?? lines.length)], onSelect)}
            </section>
          );
        })}
      </div>
    </div>
  );
}
