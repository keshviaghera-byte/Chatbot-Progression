import { createContext } from "react";
import type { Citation } from "../../api/types";

/**
 * Citations of the assistant message being rendered. `citations` is undefined while the reply is
 * still streaming (the checked list arrives in the `citations` event after the text, D11), so chips
 * render as pending until then.
 */
export type CitationsCtx = {
  citations: Citation[] | undefined;
  open: (label: string, from: HTMLElement) => void;
  highlighted: string | null;
  setHighlighted: (label: string | null) => void;
};
export const CitationsContext = createContext<CitationsCtx>({
  citations: [],
  open: () => {},
  highlighted: null,
  setHighlighted: () => {},
});

export const citationNumber = (label: string) => label.replace(/^S/, "");

export function pagesText(c: Pick<Citation, "page_start" | "page_end">): string | null {
  if (!c.page_start) return null; // TXT and MD have no pages
  return c.page_end && c.page_end !== c.page_start ? `pp. ${c.page_start}–${c.page_end}` : `p. ${c.page_start}`;
}

export const kindText = (c: Citation) => (c.kind === "attachment" ? "Your file" : "Company document");

export const STATUS_LABEL: Record<Citation["status"], string | null> = {
  available: null,
  document_updated: "Updated since",
  document_removed: "Removed",
  file_deleted: "File deleted",
};

export const STATUS_NOTE: Record<Citation["status"], string | null> = {
  available: null,
  document_updated: "This document has since been updated. This is the text the answer was based on.",
  document_removed: "This document has since been removed. This is the text the answer was based on.",
  file_deleted: "You deleted this file after this answer was written.",
};

export const sortCitations = (cs: Citation[]) =>
  [...cs].sort((a, b) => Number(citationNumber(a.label)) - Number(citationNumber(b.label)));

// ----------------------------------------------------------------------------- remark plugin

type MdNode = {
  type: string;
  value?: string;
  url?: string;
  children?: MdNode[];
  data?: { hProperties?: Record<string, string> };
};

const MARKER = /\[(S\d{1,3})\]/g;
const GENERAL = /(^|\n)\s*Not from our documents:\s*/;
const GENERAL_ALONE = /^\s*Not from our documents:?\s*$/;

const plain = (n: MdNode): string => n.value ?? (n.children ?? []).map(plain).join("");

/** Merge adjacent text nodes so a marker split across nodes is still found. */
function mergeText(children: MdNode[]): MdNode[] {
  const out: MdNode[] = [];
  for (const c of children) {
    const last = out[out.length - 1];
    if (c.type === "text" && last?.type === "text") last.value = (last.value ?? "") + (c.value ?? "");
    else out.push({ ...c });
  }
  return out;
}

/** `[S1]` in text (never in code: code nodes have no text children) becomes a link to `#cite-S1`, rendered as a chip. */
function markCitations(node: MdNode): void {
  if (!node.children || node.type === "link" || node.type === "linkReference") return;
  const out: MdNode[] = [];
  for (const child of mergeText(node.children)) {
    if (child.type !== "text" || !child.value || !child.value.match(MARKER)) {
      markCitations(child);
      out.push(child);
      continue;
    }
    let last = 0;
    for (const m of child.value.matchAll(MARKER)) {
      const idx = m.index ?? 0;
      if (idx > last) out.push({ type: "text", value: child.value.slice(last, idx) });
      out.push({ type: "link", url: `#cite-${m[1]}`, children: [{ type: "text", value: m[1] }] });
      last = idx + m[0].length;
    }
    if (last < child.value.length) out.push({ type: "text", value: child.value.slice(last) });
  }
  node.children = out;
}

const mark = (n: MdNode, value: string) => {
  n.data = { ...n.data, hProperties: { ...n.data?.hProperties, "data-general": value } };
};

/**
 * The general-answer part (D1): from the line starting "Not from our documents:" to the end,
 * blocks are marked `data-general` ("start" on the first) and render as a distinct callout.
 */
function markGeneral(root: MdNode): void {
  const blocks = root.children ?? [];
  for (let i = 0; i < blocks.length; i++) {
    const p = blocks[i];
    if (p.type !== "paragraph" || !p.children) continue;
    const kids = mergeText(p.children);
    for (let j = 0; j < kids.length; j++) {
      const k = kids[j];
      let before: MdNode[] | null = null;
      let after: MdNode[] | null = null;
      if (k.type === "text" && k.value && GENERAL.test(k.value)) {
        const m = k.value.match(GENERAL)!;
        const at = m.index ?? 0;
        const head = k.value.slice(0, at).replace(/\s+$/, "");
        const tail = k.value.slice(at + m[0].length);
        before = [...kids.slice(0, j), ...(head ? [{ type: "text", value: head }] : [])];
        after = [...(tail ? [{ type: "text", value: tail }] : []), ...kids.slice(j + 1)];
      } else if ((k.type === "strong" || k.type === "emphasis") && GENERAL_ALONE.test(plain(k))) {
        before = kids.slice(0, j);
        after = kids.slice(j + 1);
        if (after[0]?.type === "text") after[0] = { type: "text", value: (after[0].value ?? "").replace(/^[:\s]+/, "") };
        // Drop a trailing line break before the marker.
        while (before.length && before[before.length - 1].type === "break") before.pop();
      }
      if (!after) continue;
      const general: MdNode = { type: "paragraph", children: after };
      mark(general, "start");
      const replacement = before && before.some((n) => plain(n).trim()) ? [{ type: "paragraph", children: before }, general] : [general];
      blocks.splice(i, 1, ...replacement);
      for (let r = i + replacement.length; r < blocks.length; r++) mark(blocks[r], "cont");
      return;
    }
  }
}

export function remarkAssistant() {
  return (tree: MdNode) => {
    markGeneral(tree);
    markCitations(tree);
  };
}
