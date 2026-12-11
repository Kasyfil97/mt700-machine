import { useEffect, useMemo, useState } from "react";
import { api } from "./api";

export interface OcrLine {
  text: string;
  bbox: number[] | null;
  score: number | null;
  spans?: { text: string; bbox: number[] }[] | null;
}

export interface OcrPage {
  page: number;
  width: number;
  height: number;
  source: string;
  lines: OcrLine[];
}

const pageCache = new Map<string, Promise<OcrPage[]>>();

/** Teks OCR + bbox per halaman satu dokumen (di-cache per dokumen). */
export function useDocumentPages(jobId: string, docId: string | null) {
  const [pages, setPages] = useState<OcrPage[] | null>(null);
  useEffect(() => {
    if (!docId) {
      setPages(null);
      return;
    }
    const key = `${jobId}/${docId}`;
    if (!pageCache.has(key)) {
      pageCache.set(key, api.documentPages(jobId, docId).then((d) => d.pages as OcrPage[]).catch(() => []));
    }
    let alive = true;
    pageCache.get(key)!.then((p) => alive && setPages(p));
    return () => {
      alive = false;
    };
  }, [jobId, docId]);
  return pages;
}

const norm = (s: string) => s.toUpperCase().replace(/[^A-Z0-9]+/g, " ").trim();
const tokens = (s: string) => norm(s).split(" ").filter((t) => t.length > 1);

/** Baris OCR yang cocok dengan kutipan bukti (substring atau tumpang-tindih token). */
export function matchLines(lines: OcrLine[], quote: string | null | undefined): number[] {
  if (!quote) return [];
  const q = norm(quote);
  const qTokens = new Set(tokens(quote));
  if (!q || !qTokens.size) return [];
  const hits: number[] = [];
  lines.forEach((line, i) => {
    const l = norm(line.text);
    if (l.length < 3) return;
    if (q.includes(l) || l.includes(q)) {
      hits.push(i);
      return;
    }
    const lt = tokens(line.text);
    if (lt.length < 2) return;
    const overlap = lt.filter((t) => qTokens.has(t)).length;
    if (overlap / lt.length >= 0.7 && overlap >= 2) hits.push(i);
  });
  return hits;
}

/** Kotak yang disorot untuk satu baris: hanya token yang ada di kutipan bila baris punya span. */
export function highlightBoxes(line: OcrLine, quote: string): number[][] {
  const q = norm(quote);
  const qTokens = new Set(tokens(quote));
  if (line.spans?.length) {
    const boxes = line.spans
      .filter((s) => {
        const n = norm(s.text);
        return n.length > 0 && (q.includes(n) || tokens(s.text).some((t) => qTokens.has(t)));
      })
      .map((s) => s.bbox);
    if (boxes.length) return boxes;
  }
  return line.bbox ? [line.bbox] : [];
}

/** Halaman dengan kecocokan kutipan terbanyak (dipakai bila model tidak menyebut halaman). */
export function bestPage(pages: OcrPage[] | null, quote: string | null | undefined, fallback: number): number {
  if (!pages || !quote) return fallback;
  let best = fallback;
  let bestHits = 0;
  for (const p of pages) {
    const hits = matchLines(p.lines, quote).length;
    if (hits > bestHits) {
      best = p.page;
      bestHits = hits;
    }
  }
  return best;
}

export default function PageViewer({ jobId, fileId, page, pages, quote, pageNumbers, onPage }: {
  jobId: string;
  fileId: string;
  page: number;
  pages: OcrPage[] | null;
  quote?: string | null;
  pageNumbers?: number[];
  onPage?: (page: number) => void;
}) {
  const [zoom, setZoom] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [failed, setFailed] = useState(false);
  const ocr = pages?.find((p) => p.page === page) ?? null;
  const hits = useMemo(() => (ocr ? matchLines(ocr.lines, quote) : []), [ocr, quote]);
  const src = `/api/jobs/${jobId}/files/${fileId}/pages/${page}.png`;
  const approx = ocr?.source === "paddle";

  useEffect(() => {
    setLoaded(false);
    setFailed(false);
  }, [src]);

  useEffect(() => {
    if (loaded && hits.length) {
      document.getElementById(`hl-${fileId}-${page}-${hits[0]}`)?.scrollIntoView({ block: "center", behavior: "smooth" });
    }
  }, [loaded, hits, fileId, page]);

  const nav = pageNumbers && pageNumbers.length > 1 ? pageNumbers : null;
  const idx = nav ? nav.indexOf(page) : -1;

  return (
    <div className="viewer">
      <div className="viewer-bar">
        {nav ? (
          <span className="pager">
            <button disabled={idx <= 0} onClick={() => onPage?.(nav[idx - 1])}>‹</button>
            <span>hal. {page} <span className="muted">({idx + 1}/{nav.length})</span></span>
            <button disabled={idx >= nav.length - 1} onClick={() => onPage?.(nav[idx + 1])}>›</button>
          </span>
        ) : <span>hal. {page}</span>}
        <span className="muted small">
          {quote ? (hits.length ? `${hits.length} baris bukti disorot${approx ? " (perkiraan posisi, hasil scan)" : ""}` : "kutipan tidak ditemukan di teks OCR halaman ini") : "tanpa kutipan"}
        </span>
        <span className="viewer-tools">
          <button className="link" onClick={() => setZoom(!zoom)}>{zoom ? "Muat lebar" : "Perbesar"}</button>
          <a href={`${api.fileUrl(jobId, fileId)}#page=${page}`} target="_blank" rel="noreferrer">Buka PDF</a>
        </span>
      </div>
      <div className={`viewer-canvas ${zoom ? "zoom" : ""}`}>
        <div className="page-wrap">
          {failed ? <div className="alert">Gagal memuat gambar halaman.</div> : (
            <img src={src} alt={`Halaman ${page}`} onLoad={() => setLoaded(true)} onError={() => setFailed(true)} />
          )}
          {loaded && ocr && quote && hits.flatMap((i) => highlightBoxes(ocr.lines[i], quote).map((b, j) => {
            if (!ocr.width || !ocr.height) return null;
            // Koordinat PaddleOCR mengacu ke gambar hasil prapemrosesan server (doc unwarping), bukan
            // halaman asli; perlebar kotak agar teks yang dimaksud tetap tercakup.
            const padX = approx ? 0.03 : 0;
            const padY = approx ? 0.012 : 0;
            const x0 = Math.max(0, b[0] / ocr.width - padX);
            const y0 = Math.max(0, b[1] / ocr.height - padY);
            const x1 = Math.min(1, b[2] / ocr.width + padX);
            const y1 = Math.min(1, b[3] / ocr.height + padY * 2);
            return (
              <div key={`${i}-${j}`} id={j === 0 ? `hl-${fileId}-${page}-${i}` : undefined}
                className={`hl ${approx ? "approx" : ""}`} title={ocr.lines[i].text} style={{
                  left: `${x0 * 100}%`, top: `${y0 * 100}%`, width: `${(x1 - x0) * 100}%`, height: `${(y1 - y0) * 100}%`,
                }} />
            );
          }))}
          {!loaded && !failed && <div className="viewer-loading muted">Merender halaman…</div>}
        </div>
      </div>
    </div>
  );
}
