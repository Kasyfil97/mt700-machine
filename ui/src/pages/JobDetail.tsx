import { useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  api, DOC_LABEL, STATUS_LABEL, STEP_LABEL,
  type Finding, type FindingStatus, type JobDetail as Job, type JobResult,
} from "../api";
import { Counts, fmtDate, show, StatusBadge } from "../components";
import PageViewer, { bestPage, useDocumentPages } from "../PageViewer";

type Tab = "findings" | "documents" | "lc";
const STATUS_ORDER: Record<FindingStatus, number> = { DISCREPANT: 0, NEEDS_REVIEW: 1, NOT_CHECKED: 2, COMPLIANT: 3 };
const CATEGORY_LABEL: Record<string, string> = {
  completeness: "Kelengkapan",
  vertical: "Vertikal",
  horizontal: "Horizontal",
};

export default function JobDetail() {
  const { id = "" } = useParams();
  const [job, setJob] = useState<Job | null>(null);
  const [result, setResult] = useState<JobResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("findings");

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout>;
    let alive = true;
    const load = async () => {
      try {
        const j = await api.getJob(id);
        if (!alive) return;
        setJob(j);
        setResult(await api.getResult(id));
        if (j.status === "QUEUED" || j.status === "RUNNING") timer = setTimeout(load, 3000);
      } catch (e) {
        setError((e as Error).message);
      }
    };
    load();
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, [id]);

  if (error) return <div className="page"><div className="alert">{error}</div></div>;
  if (!job) return <div className="page"><p className="muted">Memuat…</p></div>;

  const report = result?.report;
  const running = job.status === "QUEUED" || job.status === "RUNNING";

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <Link to="/jobs" className="muted">← Riwayat</Link>
          <h1>{job.reference || `Pemeriksaan ${job.id.slice(0, 8)}`}</h1>
          <div className="muted small">
            {fmtDate(job.created_at)} · oleh {job.created_by} · presentasi {job.presentation_date ?? "—"} · versi aturan{" "}
            <span className="mono">{job.bundle_version}</span> · data referensi <span className="mono">{job.master_data_version}</span>
          </div>
        </div>
        <button disabled={running} onClick={() => api.rerun(id).then(() => window.location.reload())}>
          Jalankan ulang
        </button>
      </div>

      <section className="steps">
        {job.steps.map((s) => (
          <div key={s.step} className={`step step-${s.status.toLowerCase()}`} title={s.error ?? ""}>
            <span className="dot" />
            <span>{STEP_LABEL[s.step] ?? s.step}</span>
            {s.error && <span className="step-error">{s.error.slice(0, 120)}</span>}
          </div>
        ))}
      </section>

      {report && (
        <section className={`card summary summary-${report.overall_status.toLowerCase()}`}>
          <div className="summary-head">
            <StatusBadge status={report.overall_status} />
            <h2>{report.summary.headline}</h2>
            <Counts counts={report.counts} />
          </div>
          <p className="narrative">{report.summary.narrative}</p>
          <div className="grid2">
            {report.summary.key_discrepancies?.length > 0 && (
              <div>
                <h3>Discrepancy utama</h3>
                <ul>{report.summary.key_discrepancies.map((d, i) => <li key={i}>{d}</li>)}</ul>
              </div>
            )}
            {report.summary.review_items?.length > 0 && (
              <div>
                <h3>Perlu review analis</h3>
                <ul>{report.summary.review_items.map((d, i) => <li key={i}>{d}</li>)}</ul>
              </div>
            )}
          </div>
          <div className="muted small">
            Rekomendasi: <strong>{report.summary.recommendation}</strong> · disusun oleh {report.summary.generated_by}.
            Keputusan akhir tetap pada examiner.
          </div>
        </section>
      )}

      <div className="tabs">
        <button className={tab === "findings" ? "active" : ""} onClick={() => setTab("findings")}>
          Temuan ({result?.findings.length ?? 0})
        </button>
        <button className={tab === "documents" ? "active" : ""} onClick={() => setTab("documents")}>
          Dokumen ({result?.documents.length ?? 0})
        </button>
        <button className={tab === "lc" ? "active" : ""} onClick={() => setTab("lc")}>Data LC</button>
      </div>

      {tab === "findings" && <Findings job={job} result={result} />}
      {tab === "documents" && <Documents job={job} result={result} />}
      {tab === "lc" && <LcFacts job={job} result={result} />}
    </div>
  );
}

function docForEvidence(result: JobResult | null, fileId: string | null, page: number | null) {
  const docs = (result?.documents ?? []).filter((d) => d.file_id === fileId);
  return docs.find((d) => page != null && d.page_numbers.includes(page)) ?? docs[0] ?? null;
}

function Findings({ job, result }: { job: Job; result: JobResult | null }) {
  const findings = result?.findings ?? [];
  const [status, setStatus] = useState<string>("ALL");
  const [category, setCategory] = useState<string>("ALL");
  const [review, setReview] = useState<string>("ALL");
  const [selected, setSelected] = useState<string | null>(null);
  const [overrides, setOverrides] = useState<Record<string, Finding["review"]>>({});

  const withReview = useMemo(() => findings.map((f) => (f.id in overrides ? { ...f, review: overrides[f.id] } : f)),
    [findings, overrides]);
  const rows = useMemo(() => withReview
    .filter((f) => status === "ALL" || (status === "ISSUES" ? f.status !== "COMPLIANT" : f.status === status))
    .filter((f) => category === "ALL" || f.category === category)
    .filter((f) => review === "ALL" || (review === "TODO" ? !f.review : review === "DISAGREE" ? f.review?.verdict === "disagree" : !!f.review))
    .sort((a, b) => STATUS_ORDER[a.status] - STATUS_ORDER[b.status]
      || a.category.localeCompare(b.category) || (a.document_type ?? "").localeCompare(b.document_type ?? "")),
  [withReview, status, category, review]);

  const current = rows.find((f) => f.id === selected) ?? rows[0] ?? null;
  const idx = current ? rows.indexOf(current) : -1;
  const reviewed = withReview.filter((f) => f.review).length;

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement).tagName.match(/INPUT|TEXTAREA|SELECT/)) return;
      if (e.key === "ArrowDown" || e.key === "j") { e.preventDefault(); rows[idx + 1] && setSelected(rows[idx + 1].id); }
      if (e.key === "ArrowUp" || e.key === "k") { e.preventDefault(); rows[idx - 1] && setSelected(rows[idx - 1].id); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [rows, idx]);

  if (!findings.length) return <p className="muted">Belum ada temuan.</p>;

  return (
    <section>
      <div className="filters">
        <select value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="ALL">Semua status</option>
          <option value="ISSUES">Selain yang sesuai</option>
          {Object.entries(STATUS_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
        <select value={category} onChange={(e) => setCategory(e.target.value)}>
          <option value="ALL">Semua kategori</option>
          {Object.entries(CATEGORY_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
        <select value={review} onChange={(e) => setReview(e.target.value)}>
          <option value="ALL">Semua review</option>
          <option value="TODO">Belum direview</option>
          <option value="DONE">Sudah direview</option>
          <option value="DISAGREE">Analis tidak setuju</option>
        </select>
        <span className="muted small">{rows.length} temuan · {reviewed}/{findings.length} direview · ↑/↓ untuk pindah</span>
      </div>
      <div className="review-layout">
        <div className="review-list">
          <table className="table findings">
            <tbody>
              {rows.map((f) => (
                <tr key={f.id} className={`clickable ${current?.id === f.id ? "open" : ""}`} onClick={() => setSelected(f.id)}>
                  <td><StatusBadge status={f.status} /></td>
                  <td>
                    <div>{f.item}</div>
                    <div className="muted small">{CATEGORY_LABEL[f.category]} · {docLabel(f.document_type)}</div>
                  </td>
                  <td className="review-mark">
                    {f.review ? (
                      <span className={`rv rv-${f.review.verdict}${f.review.stale ? " rv-stale" : ""}`}
                        title={`${f.review.by}${f.review.note ? `: ${f.review.note}` : ""}`}>
                        {f.review.verdict === "agree" ? "✓" : "✗"}
                      </span>
                    ) : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {current && (
          <FindingPanel key={current.id} job={job} result={result} f={current}
            onReviewed={(r) => {
              setOverrides({ ...overrides, [current.id]: r });
              if (r && rows[idx + 1]) setSelected(rows[idx + 1].id);
            }} />
        )}
      </div>
    </section>
  );
}

const docLabel = (t: string | null) => (t ?? "—").split("~").map((d) => DOC_LABEL[d] ?? d).join(" ↔ ");

function FindingPanel({ job, result, f, onReviewed }: {
  job: Job; result: JobResult | null; f: Finding; onReviewed: (r: Finding["review"]) => void;
}) {
  const evidence = f.evidence.filter((e) => e.file_id);
  const [ev, setEv] = useState(0);
  const e = evidence[ev] ?? null;
  const doc = e ? docForEvidence(result, e.file_id, e.page) : null;
  const pages = useDocumentPages(job.id, doc?.id ?? null);
  const initial = e ? (e.page ?? bestPage(pages, e.quote, doc?.page_numbers[0] ?? 1)) : 1;
  const [page, setPage] = useState<number | null>(null);
  useEffect(() => setPage(null), [ev]);
  const shownPage = page ?? initial;
  const [note, setNote] = useState(f.review?.note ?? "");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const submit = async (verdict: "agree" | "disagree" | null) => {
    if (verdict === "disagree" && !note.trim()) {
      setErr("Isi catatan alasan tidak setuju.");
      return;
    }
    setBusy(true);
    setErr(null);
    try {
      const r = await api.reviewFinding(job.id, f.id, verdict, note);
      onReviewed(r.review);
    } catch (x) {
      setErr((x as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const fileName = (fid: string | null) => job.files.find((x) => x.id === fid)?.file_name ?? "";

  return (
    <div className="review-panel card">
      <div className="panel-head">
        <StatusBadge status={f.status} />
        <h3>{f.item}</h3>
      </div>
      <div className="muted small">
        {CATEGORY_LABEL[f.category]} · {docLabel(f.document_type)} · <span className="mono">{f.rule_code}</span> ·
        evaluator {f.evaluator}{f.confidence != null ? ` (${Math.round(f.confidence * 100)}%)` : ""}
        {f.citation ? <> · {f.citation}</> : null}
      </div>
      <p className="panel-msg">{f.message}</p>
      <div className="grid2">
        <div><h4>{f.category === "horizontal" ? "Dokumen A" : "Nilai LC"}</h4><pre>{show(f.lc_value)}</pre></div>
        <div><h4>{f.category === "horizontal" ? "Dokumen B" : "Nilai dokumen"}</h4><pre>{show(f.document_value)}</pre></div>
      </div>

      {evidence.length > 0 ? (
        <>
          <div className="ev-tabs">
            {evidence.map((x, i) => (
              <button key={i} className={i === ev ? "active" : ""} onClick={() => setEv(i)}>
                {DOC_LABEL[x.document_type ?? ""] ?? fileName(x.file_id)}{x.page ? ` · hal. ${x.page}` : ""}
              </button>
            ))}
          </div>
          {e?.quote && <div className="quote">Kutipan bukti: <q>{e.quote}</q></div>}
          {e && (
            <PageViewer jobId={job.id} fileId={e.file_id!} page={shownPage} pages={pages} quote={e.quote}
              pageNumbers={doc?.page_numbers} onPage={setPage} />
          )}
        </>
      ) : (
        <p className="muted small">Temuan ini tidak merujuk halaman dokumen (mis. dokumen tidak dipresentasikan). Periksa LC di tab Data LC.</p>
      )}

      <div className="review-box">
        <h4>Review analis</h4>
        {f.review && (
          <div className={`small ${f.review.stale ? "warn" : "muted"}`}>
            {f.review.verdict === "agree" ? "Setuju" : "Tidak setuju"} oleh {f.review.by}, {fmtDate(f.review.at)}
            {f.review.stale && ` — status sistem berubah sejak direview (sebelumnya ${STATUS_LABEL[f.review.reviewed_status!] ?? f.review.reviewed_status}); mohon review ulang.`}
          </div>
        )}
        <textarea value={note} placeholder="Catatan (wajib bila tidak setuju)" onChange={(x) => setNote(x.target.value)} />
        {err && <div className="alert small">{err}</div>}
        <div className="actions">
          {f.review && <button className="link" disabled={busy} onClick={() => submit(null)}>Hapus review</button>}
          <button disabled={busy} onClick={() => submit("disagree")}>✗ Tidak setuju</button>
          <button className="primary" disabled={busy} onClick={() => submit("agree")}>✓ Setuju dengan sistem</button>
        </div>
      </div>
    </div>
  );
}

function Documents({ job, result }: { job: Job; result: JobResult | null }) {
  const docs = result?.documents ?? [];
  const [docId, setDocId] = useState<string | null>(null);
  const doc = docs.find((d) => d.id === docId) ?? docs[0] ?? null;
  const [field, setField] = useState<string | null>(null);
  const [page, setPage] = useState<number | null>(null);
  const pages = useDocumentPages(job.id, doc?.id ?? null);
  if (!doc) return <p className="muted">Dokumen belum diekstrak.</p>;
  const fv = field ? doc.fields[field] : null;
  const quote = fv ? (fv.quote ?? show(fv.value)) : null;
  const shownPage = page ?? fv?.page ?? doc.page_numbers[0];

  return (
    <section>
      <div className="ev-tabs">
        {docs.map((d) => (
          <button key={d.id} className={d.id === doc.id ? "active" : ""}
            onClick={() => { setDocId(d.id); setField(null); setPage(null); }}>
            {DOC_LABEL[d.document_type] ?? d.document_type} <span className="muted small">({d.file_name})</span>
          </button>
        ))}
      </div>
      <div className="review-layout">
        <div className="card review-list">
          <div className="muted small">
            hal. {doc.page_numbers.join(", ")} · teks: {doc.text_source} · klasifikasi: {doc.classification.method}
            {doc.marks.some((m) => m.marks.length) && <> · penanda: {doc.marks.map((m) => `${m.page}:${m.marks.join("/") || "-"}`).join(" ")}</>}
          </div>
          <p className="small muted">Klik field untuk menyorot lokasinya di halaman.</p>
          <table className="table compact">
            <tbody>
              {Object.entries(doc.fields).filter(([, v]) => v.value !== null).map(([k, v]) => (
                <tr key={k} className={`clickable ${field === k ? "open" : ""}`} onClick={() => { setField(k); setPage(null); }}>
                  <td className="mono small">{k}</td>
                  <td>{show(v.value)}</td>
                  <td className="small muted">{v.page ? `hal. ${v.page}` : ""}</td>
                  <td>{v.grounded ? <span className="ok">✓</span> : <span className="warn" title="nilai tidak ditemukan di teks OCR">?</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="review-panel card">
          <PageViewer jobId={job.id} fileId={doc.file_id} page={shownPage} pages={pages} quote={quote}
            pageNumbers={doc.page_numbers} onPage={setPage} />
        </div>
      </div>
    </section>
  );
}

function LcFacts({ job, result }: { job: Job; result: JobResult | null }) {
  const lc = result?.lc;
  if (!lc) return <p className="muted">Data LC belum tersedia.</p>;
  const f = lc.facts;
  const rows: [string, unknown][] = [
    ["Nomor LC (20)", f.lc_number], ["Tanggal terbit (31C)", f.issue_date],
    ["Expiry (31D)", `${show(f.expiry_date)} ${f.expiry_place ?? ""}`],
    ["Nilai (32B)", `${f.currency ?? ""} ${show(f.amount)}`], ["Toleransi (39A)", f.tolerance_39a],
    ["Applicant (50)", f.applicant?.name], ["Beneficiary (59)", f.beneficiary?.name],
    ["Partial shipment (43P)", f.partial_shipments], ["Transhipment (43T)", f.transhipment],
    ["Pelabuhan muat (44E)", f.port_of_loading], ["Pelabuhan tujuan (44F)", f.port_of_discharge],
    ["Batas pengapalan (44C)", f.latest_shipment_date], ["Periode presentasi (48)", f.presentation_days ?? f.presentation_narrative],
  ];
  const lcFile = job.files.find((x) => x.role === "LC");
  return (
    <section className="grid2 top">
      <div className="card">
        <h3>Ringkasan LC {lcFile && <a className="small" href={api.fileUrl(job.id, lcFile.id)} target="_blank" rel="noreferrer">(PDF)</a>}</h3>
        <table className="table compact">
          <tbody>{rows.map(([k, v]) => <tr key={k}><td className="muted">{k}</td><td>{show(v)}</td></tr>)}</tbody>
        </table>
        <h4>Deskripsi barang (45A)</h4>
        <pre>{f.goods_45a || "—"}</pre>
      </div>
      <div className="card">
        <h3>Dokumen yang diminta (46A)</h3>
        <p className="small muted">Status requirement: {lc.requirements_status}</p>
        <table className="table compact">
          <thead><tr><th>Dokumen</th><th>Jumlah</th></tr></thead>
          <tbody>
            {lc.required_documents.map((d) => (
              <tr key={d.key}>
                <td>{d.document_name ?? DOC_LABEL[d.document_type] ?? d.document_type}</td>
                <td className="small">{d.jumlah_dokumen ? Object.entries(d.jumlah_dokumen).filter(([, v]) => v != null && v !== false)
                  .map(([k, v]) => `${k}: ${v}`).join(", ") : "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <h4>Syarat tambahan (47A)</h4>
        <ol className="small">{(f.conditions_47a ?? []).map((c: any) => <li key={c.id}>{c.body}</li>)}</ol>
      </div>
    </section>
  );
}
