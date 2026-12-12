import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { api, DOC_TYPES } from "../api";

interface Pending {
  file: File;
  type: string;
}

function DropZone({ label, hint, multiple, onFiles }: {
  label: string;
  hint: string;
  multiple?: boolean;
  onFiles: (files: File[]) => void;
}) {
  const [over, setOver] = useState(false);
  return (
    <label
      className={`dropzone ${over ? "over" : ""}`}
      onDragOver={(e) => {
        e.preventDefault();
        setOver(true);
      }}
      onDragLeave={() => setOver(false)}
      onDrop={(e) => {
        e.preventDefault();
        setOver(false);
        onFiles(Array.from(e.dataTransfer.files).filter((f) => f.name.toLowerCase().endsWith(".pdf")));
      }}
    >
      <input
        type="file"
        accept="application/pdf"
        multiple={multiple}
        onChange={(e) => {
          onFiles(Array.from(e.target.files ?? []));
          e.target.value = "";
        }}
      />
      <strong>{label}</strong>
      <span className="muted">{hint}</span>
    </label>
  );
}

const kb = (n: number) => `${(n / 1024).toFixed(0)} KB`;

export default function Upload() {
  const navigate = useNavigate();
  const [lc, setLc] = useState<File | null>(null);
  const [docs, setDocs] = useState<Pending[]>([]);
  const [reference, setReference] = useState("");
  const [presentationDate, setPresentationDate] = useState(new Date().toISOString().slice(0, 10));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async () => {
    if (!lc || !docs.length) return;
    setBusy(true);
    setError(null);
    const form = new FormData();
    form.append("lc_file", lc);
    docs.forEach((d) => form.append("documents", d.file));
    form.append("doc_types", JSON.stringify(docs.map((d) => d.type)));
    if (reference) form.append("reference", reference);
    if (presentationDate) form.append("presentation_date", presentationDate);
    try {
      const job = await api.createJob(form);
      navigate(`/jobs/${job.id}`);
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  };

  return (
    <div className="page narrow">
      <h1>Pemeriksaan dokumen baru</h1>
      <p className="lead">
        Unggah SWIFT LC (MT700, beserta MT707 jika ada) dan dokumen yang dipresentasikan. Sistem akan membaca
        persyaratan LC, memeriksa kelengkapan, memvalidasi setiap dokumen terhadap LC dan UCP 600 / ISBP 745,
        lalu membandingkan data antar dokumen.
      </p>

      <section className="card">
        <h2>1. Letter of Credit</h2>
        {lc ? (
          <div className="file-row">
            <span className="file-name">{lc.name}</span>
            <span className="muted">{kb(lc.size)}</span>
            <button className="link" onClick={() => setLc(null)}>Hapus</button>
          </div>
        ) : (
          <DropZone label="Pilih atau tarik PDF SWIFT LC" hint="PDF dengan text layer (copy SWIFT incoming)"
            onFiles={(f) => f[0] && setLc(f[0])} />
        )}
      </section>

      <section className="card">
        <h2>2. Dokumen yang dipresentasikan</h2>
        {docs.length > 0 && (
          <table className="table compact">
            <thead>
              <tr><th>File</th><th>Ukuran</th><th>Jenis dokumen</th><th /></tr>
            </thead>
            <tbody>
              {docs.map((d, i) => (
                <tr key={`${d.file.name}-${i}`}>
                  <td className="file-name">{d.file.name}</td>
                  <td className="muted">{kb(d.file.size)}</td>
                  <td>
                    <select value={d.type} onChange={(e) =>
                      setDocs(docs.map((x, j) => (j === i ? { ...x, type: e.target.value } : x)))}>
                      {DOC_TYPES.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
                    </select>
                  </td>
                  <td><button className="link" onClick={() => setDocs(docs.filter((_, j) => j !== i))}>Hapus</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <DropZone label="Tambah Invoice, Bill of Lading, Certificate of Origin" multiple
          hint="PDF hasil scan didukung (OCR). Satu PDF boleh berisi beberapa dokumen; pilih 'Otomatis' agar dipisah."
          onFiles={(f) => setDocs([...docs, ...f.map((file) => ({ file, type: guessType(file.name) }))])} />
      </section>

      <section className="card grid2">
        <label>Referensi (opsional)
          <input value={reference} placeholder="mis. nomor berkas / ELC" onChange={(e) => setReference(e.target.value)} />
        </label>
        <label>Tanggal presentasi
          <input type="date" value={presentationDate} onChange={(e) => setPresentationDate(e.target.value)} />
        </label>
      </section>

      {error && <div className="alert">{error}</div>}
      <div className="actions">
        <button className="primary" disabled={!lc || !docs.length || busy} onClick={submit}>
          {busy ? "Mengunggah…" : "Mulai pemeriksaan"}
        </button>
      </div>
    </div>
  );
}

function guessType(name: string): string {
  const n = name.toLowerCase();
  if (n.includes("invoice")) return "INVOICE";
  if (n.includes("lading") || n.startsWith("bl") || n.includes("b_l")) return "BILL_OF_LADING";
  if (n.includes("origin") || n.includes("coo")) return "CERTIFICATE_OF_ORIGIN";
  return "AUTO";
}
