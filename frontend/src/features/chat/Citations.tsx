import { ChevronLeft, ChevronRight, Info, X } from "lucide-react";
import { useContext, useEffect, useRef, type ComponentProps, type ReactNode } from "react";
import type { Citation } from "../../api/types";
import { Button } from "../../components/ui/button";
import { cn } from "../../lib/utils";
import {
  CitationsContext,
  STATUS_LABEL,
  STATUS_NOTE,
  citationNumber,
  kindText,
  pagesText,
} from "./citationsData";

const describe = (c: Citation) =>
  [`Source ${citationNumber(c.label)}`, c.title, pagesText(c)?.replace("p. ", "page ").replace("pp. ", "pages ")]
    .filter(Boolean)
    .join(", ");

/** `[S1]` in the reply text: a small numbered chip; pending (dimmed) until the checked citations arrive (§12.3). */
export function CitationChip({ label }: { label: string }) {
  const { citations, open, highlighted, setHighlighted } = useContext(CitationsContext);
  const c = citations?.find((x) => x.label === label);
  const n = citationNumber(label);
  if (!c) {
    return (
      <sup className="cite-chip cite-chip-pending" aria-label={`Source ${n}`} data-testid="citation-chip-pending">
        {n}
      </sup>
    );
  }
  return (
    <sup>
      <button
        type="button"
        className={cn("cite-chip", highlighted === label && "cite-chip-active")}
        aria-label={describe(c)}
        data-testid="citation-chip"
        onClick={(e) => open(label, e.currentTarget)}
        onMouseEnter={() => setHighlighted(label)}
        onMouseLeave={() => setHighlighted(null)}
        onFocus={() => setHighlighted(label)}
        onBlur={() => setHighlighted(null)}
      >
        {n}
      </button>
    </sup>
  );
}

/** "1 · Refund Policy · p. 2 · Company document" under the reply. */
export function SourcesList({ citations }: { citations: Citation[] }) {
  const { open, highlighted, setHighlighted } = useContext(CitationsContext);
  if (!citations.length) return null;
  return (
    <div className="mt-2 px-1">
      <h3 className="mb-1 text-xs font-medium text-muted-foreground">Sources</h3>
      <ol className="space-y-0.5" data-testid="sources-list">
        {citations.map((c) => (
          <li key={c.label}>
            <button
              type="button"
              onClick={(e) => open(c.label, e.currentTarget)}
              onMouseEnter={() => setHighlighted(c.label)}
              onMouseLeave={() => setHighlighted(null)}
              className={cn(
                "flex w-full cursor-pointer flex-wrap items-baseline gap-x-1.5 rounded px-1.5 py-0.5 text-left text-xs hover:bg-accent",
                highlighted === c.label && "bg-accent",
              )}
            >
              <span className="font-semibold tabular-nums">{citationNumber(c.label)}</span>
              <span aria-hidden>·</span>
              <span className="font-medium">{c.title}</span>
              {pagesText(c) && (
                <>
                  <span aria-hidden>·</span>
                  <span>{pagesText(c)}</span>
                </>
              )}
              <span aria-hidden>·</span>
              <span className="text-muted-foreground">{kindText(c)}</span>
              {STATUS_LABEL[c.status] && (
                <span className="rounded bg-muted px-1 text-[11px] text-muted-foreground">{STATUS_LABEL[c.status]}</span>
              )}
            </button>
          </li>
        ))}
      </ol>
    </div>
  );
}

const FOCUSABLE = 'button:not([disabled]), [href], [tabindex]:not([tabindex="-1"])';

/**
 * The excerpt an answer used (§12.3): a right-hand drawer on desktop, a bottom sheet on mobile.
 * Esc closes, focus is trapped and returns to the chip, ← and → move between sources.
 * No download and no "open document": customers never see the full company file (D2).
 */
export function SourcePanel({
  citations,
  index,
  onIndex,
  onClose,
  returnFocus,
}: {
  citations: Citation[];
  index: number;
  onIndex: (i: number) => void;
  onClose: () => void;
  returnFocus: HTMLElement | null;
}) {
  const panel = useRef<HTMLDivElement>(null);
  const c = citations[index];

  useEffect(() => {
    panel.current?.querySelector<HTMLElement>("[data-autofocus]")?.focus();
    return () => returnFocus?.focus();
  }, [returnFocus]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
      } else if (e.key === "ArrowRight" && index < citations.length - 1) {
        onIndex(index + 1);
      } else if (e.key === "ArrowLeft" && index > 0) {
        onIndex(index - 1);
      } else if (e.key === "Tab" && panel.current) {
        const items = Array.from(panel.current.querySelectorAll<HTMLElement>(FOCUSABLE));
        if (!items.length) return;
        const first = items[0];
        const last = items[items.length - 1];
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [index, citations.length, onClose, onIndex]);

  if (!c) return null;
  const note = STATUS_NOTE[c.status];
  return (
    <div className="fixed inset-0 z-50">
      <div className="absolute inset-0 bg-black/30" onClick={onClose} aria-hidden />
      <div
        ref={panel}
        role="dialog"
        aria-modal="true"
        aria-labelledby="source-title"
        data-testid="source-panel"
        className="absolute inset-x-0 bottom-0 flex max-h-[80vh] flex-col rounded-t-2xl border-t bg-background shadow-xl md:inset-y-0 md:right-0 md:left-auto md:max-h-none md:w-[440px] md:rounded-none md:border-l md:border-t-0"
      >
        <div className="mx-auto mt-2 h-1 w-10 rounded-full bg-muted-foreground/30 md:hidden" aria-hidden />
        <header className="flex items-start gap-2 border-b px-4 py-3">
          <div className="min-w-0 flex-1">
            <p className="text-xs text-muted-foreground">
              Source {citationNumber(c.label)} of {citations.length}
            </p>
            <h2 id="source-title" className="break-words font-medium">
              {c.title}
            </h2>
            <div className="mt-1 flex flex-wrap items-center gap-1.5 text-xs">
              <span
                className={cn(
                  "rounded px-1.5 py-0.5 font-medium",
                  c.kind === "attachment" ? "bg-accent text-foreground" : "bg-primary text-primary-foreground",
                )}
              >
                {kindText(c)}
              </span>
              {pagesText(c) && <span className="text-muted-foreground">{pagesText(c)}</span>}
            </div>
            {c.heading && <p className="mt-1 text-xs text-muted-foreground">{c.heading}</p>}
          </div>
          <Button variant="ghost" size="icon-sm" aria-label="Close source" onClick={onClose} data-autofocus>
            <X className="size-4" />
          </Button>
        </header>
        <div className="min-h-0 flex-1 overflow-y-auto px-4 py-3">
          {note && (
            <p className="mb-3 flex gap-2 rounded-md bg-muted px-3 py-2 text-xs text-muted-foreground" role="note">
              <Info className="mt-0.5 size-3.5 shrink-0" /> {note}
            </p>
          )}
          <h3 className="mb-1 text-xs font-medium text-muted-foreground">Excerpt used in the answer</h3>
          {c.excerpt ? (
            <p className="whitespace-pre-wrap break-words text-sm leading-relaxed" data-testid="source-excerpt">
              {c.excerpt}
            </p>
          ) : (
            <p className="text-sm text-muted-foreground">The excerpt is no longer available.</p>
          )}
        </div>
        {citations.length > 1 && (
          <footer className="flex items-center justify-between border-t px-4 py-2">
            <Button size="sm" variant="ghost" disabled={index === 0} onClick={() => onIndex(index - 1)}>
              <ChevronLeft className="size-4" /> Previous
            </Button>
            <Button size="sm" variant="ghost" disabled={index === citations.length - 1} onClick={() => onIndex(index + 1)}>
              Next <ChevronRight className="size-4" />
            </Button>
          </footer>
        )}
      </div>
    </div>
  );
}

// ----------------------------------------------------------------------------- hardened markdown

const SAFE_URL = /^(https?:|mailto:)/i;

const textOf = (children: ReactNode): string | null =>
  typeof children === "string" ? children : Array.isArray(children) && children.every((c) => typeof c === "string") ? children.join("") : null;

/** Links: citation chips for `#cite-S1`; otherwise only http(s)/mailto, new tab, with the real address visible. */
export function SafeLink({ href, children }: ComponentProps<"a">) {
  if (href?.startsWith("#cite-")) return <CitationChip label={href.slice("#cite-".length)} />;
  if (!href || !SAFE_URL.test(href)) return <span>{children}</span>;
  const address = href.replace(/^mailto:/i, "");
  const text = textOf(children);
  const showAddress = text !== href && text !== address;
  return (
    <>
      <a href={href} target="_blank" rel="noopener noreferrer nofollow">
        {children}
      </a>
      {showAddress && <span className="text-xs text-muted-foreground"> ({address})</span>}
    </>
  );
}

/** Images are never loaded (no tracking pixels, no remote content): the alt text is shown instead. */
export function NoImage({ alt }: ComponentProps<"img">) {
  return <span className="text-muted-foreground">[image{alt ? `: ${alt}` : ""}]</span>;
}

/** Paragraphs; the first block of a general answer gets the callout label (D1). */
export function Paragraph({
  children,
  node: _node, // react-markdown's AST node: not a DOM attribute
  ...props
}: ComponentProps<"p"> & { "data-general"?: string; node?: unknown }) {
  if (props["data-general"] === "start") {
    return (
      <p data-general="start" data-testid="general-answer">
        <span className="general-label">General information, not from our documents</span>
        {children}
      </p>
    );
  }
  return <p {...props}>{children}</p>;
}
