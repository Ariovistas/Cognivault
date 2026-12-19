import { useEffect, useRef, useState } from "react";
import { api, type Page } from "./api";
import { Badge, ErrorNote, Spinner, useLoad } from "./ui";

export interface SourceRef { revision_id: number; page: number; start: number; end: number; document: string; label?: string; quote?: string }

/** Narrows the cited span to the claim's own sentence when it appears in the page text. */
export function locate(text: string, src: SourceRef): [number, number] {
  const q = src.quote?.trim().replace(/[.!?]+$/, "");
  if (q) {
    const words = q.split(/\s+/).filter(Boolean).map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
    if (words.length >= 3) {
      const m = new RegExp(words.join("\\s+"), "i").exec(text);
      if (m) return [m.index, m.index + m[0].length];
    }
  }
  return [src.start, src.end];
}

/** Shows the cited page. PDFs render as an image with the cited span boxed; text shows the span highlighted. */
export default function SourceViewer({ ws, source, onClose }: { ws: number; source: SourceRef; onClose?: () => void }) {
  const [page, setPage] = useState(source.page);
  useEffect(() => setPage(source.page), [source]);
  const here = page === source.page;
  const { data, error, loading } = useLoad(() => api<Page>(`/workspaces/${ws}/revisions/${source.revision_id}/pages/${page}`), [ws, source.revision_id, page]);
  const [view, setView] = useState<"image" | "text">("image");
  const pdf = data?.has_image;
  const mark = useRef<HTMLElement>(null);
  const [start, end] = data ? locate(data.text, source) : [source.start, source.end];
  useEffect(() => mark.current?.scrollIntoView({ block: "center", behavior: "smooth" }), [data, view]);

  return (
    <div className="viewer">
      <header className="viewer-head">
        <div>
          <strong>{source.document}</strong>
          <small>{data?.label ?? source.label} {data && `· ${data.method}${data.confidence != null ? ` ${Math.round(data.confidence * 100)}%` : ""}`}</small>
        </div>
        <div className="row">
          {data?.superseded && <Badge tone="warn">newer revision exists</Badge>}
          {pdf && (
            <div className="seg">
              <button className={view === "image" ? "on" : ""} onClick={() => setView("image")}>Page</button>
              <button className={view === "text" ? "on" : ""} onClick={() => setView("text")}>Text</button>
            </div>
          )}
          <button className="ghost" disabled={page <= 1} onClick={() => setPage(page - 1)} aria-label="Previous page">‹</button>
          <span className="small">{page}/{data?.page_count ?? "?"}</span>
          <button className="ghost" disabled={!data || page >= data.page_count} onClick={() => setPage(page + 1)} aria-label="Next page">›</button>
          {onClose && <button className="ghost" onClick={onClose} aria-label="Close source">✕</button>}
        </div>
      </header>
      <ErrorNote error={error} />
      {loading && !data ? <div className="center pad"><Spinner /></div> : data && (
        pdf && view === "image" ? <PdfPage ws={ws} source={source} page={page} highlight={here} start={start} end={end} />
          : <pre className="page-text">
              {here ? (
                <>
                  {data.text.slice(0, start)}
                  <mark ref={mark}>{data.text.slice(start, end)}</mark>
                  {data.text.slice(end)}
                </>
              ) : data.text}
            </pre>
      )}
    </div>
  );
}

function PdfPage({ ws, source, page, highlight, start, end }: { ws: number; source: SourceRef; page: number; highlight: boolean; start: number; end: number }) {
  const base = `/api/v1/workspaces/${ws}/revisions/${source.revision_id}/pages/${page}`;
  const boxes = useLoad(
    () => (highlight ? api<{ status: string; boxes: number[][] }>(`/workspaces/${ws}/revisions/${source.revision_id}/pages/${page}/boxes?start=${start}&end=${end}`) : Promise.resolve({ status: "none", boxes: [] })),
    [ws, source, page, highlight, start, end],
  );
  return (
    <div className="pdf-wrap">
      <div className="pdf-page">
        <img src={`${base}/image.png?scale=1.5`} alt={`Page ${page} of ${source.document}`} />
        {boxes.data?.boxes.map(([x0, y0, x1, y1], i) => (
          <div key={i} className="hl" style={{ left: `${x0 * 100}%`, top: `${y0 * 100}%`, width: `${(x1 - x0) * 100}%`, height: `${(y1 - y0) * 100}%` }} />
        ))}
      </div>
      {highlight && boxes.data && boxes.data.status !== "ok" && <p className="muted small">Could not box the exact words on this page ({boxes.data.status.replace(/_/g, " ")}). The text view shows the cited span.</p>}
    </div>
  );
}
