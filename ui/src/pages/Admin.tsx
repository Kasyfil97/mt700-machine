import { useEffect, useState } from "react";
import { api, type KbVersions } from "../api";
import { fmtDate } from "../components";

type Kind = "bundle" | "source" | "master_data";

export default function Admin() {
  const [versions, setVersions] = useState<KbVersions | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [rulesOf, setRulesOf] = useState<string | null>(null);
  const [rules, setRules] = useState<any[]>([]);
  const [diff, setDiff] = useState<any | null>(null);
  const [audit, setAudit] = useState<any[]>([]);

  const load = () => {
    api.kbVersions().then(setVersions).catch((e) => setError(e.message));
    api.audit().then(setAudit).catch(() => undefined);
  };
  useEffect(load, []);

  const act = async (fn: () => Promise<unknown>, ok: string) => {
    setError(null);
    setNotice(null);
    try {
      await fn();
      setNotice(ok);
      load();
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const showRules = async (v: string) => {
    setRulesOf(v);
    setRules(await api.kbRules(v));
  };

  if (!versions) return <div className="page"><p className="muted">Memuat…</p>{error && <div className="alert">{error}</div>}</div>;

  const actions = (kind: Kind, row: any) => (
    <span className="row-actions">
      {row.status === "draft" && (
        <>
          <button onClick={() => act(() => api.kbApprove(kind, row.version, row.source_code), `${row.version} disetujui`)}>Setujui</button>
          <button className="link danger" onClick={() => act(() => api.kbDelete(kind, row.version, row.source_code), `Draft ${row.version} dihapus`)}>Hapus</button>
        </>
      )}
      {row.status === "approved" && !row.is_active && (
        <button className="primary" onClick={() => act(() => api.kbActivate(kind, row.version, row.source_code), `${row.version} aktif`)}>Aktifkan</button>
      )}
    </span>
  );

  const versionCell = (row: any) => (
    <>
      <span className="mono">{row.version}</span>
      {row.is_active && <span className="pill pill-done">aktif</span>}
      <span className={`pill pill-${row.status}`}>{row.status}</span>
    </>
  );

  const activeBundle = versions.active.bundle;

  return (
    <div className="page">
      <h1>Knowledge base</h1>
      <p className="lead">
        Rule set, teks UCP 600 / ISBP 745, dan master data disimpan berversi. Perubahan selalu menjadi versi
        <em> draft</em> baru, lalu disetujui dan diaktifkan. Versi yang sudah disetujui tidak bisa diubah; setiap
        pemeriksaan mencatat versi yang dipakainya.
      </p>
      {error && <div className="alert">{error}</div>}
      {notice && <div className="notice">{notice}</div>}

      <section className="card">
        <h2>Rule set (bundle)</h2>
        <table className="table">
          <thead><tr><th>Versi</th><th>Keterangan</th><th>Rule</th><th>Dibuat</th><th>Disetujui</th><th /></tr></thead>
          <tbody>
            {versions.bundles.map((b) => (
              <tr key={b.version}>
                <td>{versionCell(b)}</td>
                <td>{b.description}</td>
                <td>{b.rules}</td>
                <td className="small">{fmtDate(b.created_at)}<br /><span className="muted">{b.created_by}</span></td>
                <td className="small">{b.approved_at ? <>{fmtDate(b.approved_at)}<br /><span className="muted">{b.approved_by}</span></> : "—"}</td>
                <td>
                  <span className="row-actions">
                    <button className="link" onClick={() => showRules(b.version)}>Lihat rule</button>
                    {activeBundle && b.version !== activeBundle && (
                      <button className="link" onClick={() => api.kbDiff(activeBundle, b.version).then(setDiff)}>Diff vs aktif</button>
                    )}
                  </span>
                  {actions("bundle", b)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <BundleUpload base={activeBundle} onDone={(msg) => { setNotice(msg); load(); }} onError={setError} />
      </section>

      {diff && (
        <section className="card">
          <div className="doc-head"><h3>Diff {diff.from} → {diff.to}</h3><button className="link" onClick={() => setDiff(null)}>Tutup</button></div>
          <DiffView diff={diff} />
        </section>
      )}

      {rulesOf && (
        <section className="card">
          <div className="doc-head"><h3>Rule di versi {rulesOf} ({rules.length})</h3><button className="link" onClick={() => setRulesOf(null)}>Tutup</button></div>
          <table className="table compact">
            <thead><tr><th>Dokumen</th><th>Kode</th><th>Item</th><th>Jenis cek</th><th>Wajib</th><th>Sitasi</th></tr></thead>
            <tbody>
              {rules.map((r) => (
                <tr key={`${r.document_type}-${r.rule_code}`}>
                  <td>{r.document_type}</td><td className="mono small">{r.rule_code}</td><td>{r.item}</td>
                  <td className="small">{r.check_type}</td><td>{r.mandatory ? "ya" : "—"}</td><td className="small">{r.citation}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}

      <section className="card">
        <h2>Sumber aturan (UCP / ISBP)</h2>
        <table className="table">
          <thead><tr><th>Sumber</th><th>Versi</th><th>Judul</th><th>Chunk</th><th>Model embedding</th><th /></tr></thead>
          <tbody>
            {versions.sources.map((s) => (
              <tr key={`${s.source_code}-${s.version}`}>
                <td className="mono">{s.source_code}</td><td>{versionCell(s)}</td><td>{s.title}</td>
                <td>{s.chunks}{s.embedded != null && s.embedded !== s.chunks ? ` (${s.embedded} ter-embed)` : ""}</td><td className="small mono">{s.embed_model ?? "—"}</td>
                <td>{actions("source", s)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <SourceUpload onDone={(m) => { setNotice(m); load(); }} onError={setError} />
      </section>

      <section className="card">
        <h2>Master data</h2>
        <table className="table">
          <thead><tr><th>Versi</th><th>Keterangan</th><th>Entri</th><th>Dibuat</th><th /></tr></thead>
          <tbody>
            {versions.master_data.map((m) => (
              <tr key={m.version}>
                <td>{versionCell(m)}</td><td>{m.description}</td><td>{m.entries}</td>
                <td className="small">{fmtDate(m.created_at)}</td><td>{actions("master_data", m)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <FileForm label="Unggah master data (YAML: version, description, data)" accept=".yaml,.yml"
          submit={(f) => { const fd = new FormData(); fd.append("file", f); return api.kbCreateMasterData(fd); }}
          onDone={(r) => { setNotice(`Master data ${r.version} dibuat sebagai draft`); load(); }} onError={setError} />
      </section>

      <section className="card">
        <h2>Audit</h2>
        <table className="table compact">
          <thead><tr><th>Waktu</th><th>Pelaku</th><th>Aksi</th><th>Objek</th><th>Detail</th></tr></thead>
          <tbody>
            {audit.slice(0, 30).map((a) => (
              <tr key={a.id}>
                <td className="small">{fmtDate(a.at)}</td><td>{a.actor}</td><td className="mono small">{a.action}</td>
                <td className="small">{a.subject}</td>
                <td className="small muted">{JSON.stringify(a.detail)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </div>
  );
}

function DiffView({ diff }: { diff: any }) {
  const sections: [string, string[]][] = [
    ["File ditambah", diff.files?.added ?? []],
    ["File dihapus", diff.files?.removed ?? []],
    ["File berubah", diff.files?.changed ?? []],
    ["Rule ditambah", (diff.rules?.added ?? []).map((r: any) => `${r.document_type} ${r.rule_code} — ${r.item}`)],
    ["Rule dihapus", (diff.rules?.removed ?? []).map((r: any) => `${r.document_type} ${r.rule_code} — ${r.item}`)],
    ["Rule berubah", (diff.rules?.changed ?? []).map((r: any) => `${r.document_type} ${r.rule_code}: ${(r.fields ?? []).join(", ")}`)],
  ];
  const nonEmpty = sections.filter(([, items]) => items.length);
  if (!nonEmpty.length) return <p className="muted">Tidak ada perbedaan.</p>;
  return (
    <div className="grid2">
      {nonEmpty.map(([title, items]) => (
        <div key={title}><h4>{title} ({items.length})</h4><ul className="small">{items.map((i) => <li key={i}>{i}</li>)}</ul></div>
      ))}
    </div>
  );
}

function BundleUpload({ base, onDone, onError }: { base: string | null; onDone: (m: string) => void; onError: (m: string) => void }) {
  const [version, setVersion] = useState("");
  const [description, setDescription] = useState("");
  const [files, setFiles] = useState<{ file: File; path: string }[]>([]);
  const [busy, setBusy] = useState(false);

  const submit = async () => {
    const fd = new FormData();
    fd.append("version", version);
    if (description) fd.append("description", description);
    const isZip = files.length === 1 && files[0].file.name.toLowerCase().endsWith(".zip");
    if (base && !isZip) fd.append("base_version", base);
    files.forEach((f) => fd.append("files", f.file));
    if (!isZip) fd.append("paths", JSON.stringify(files.map((f) => f.path)));
    setBusy(true);
    try {
      const r = await api.kbCreateBundle(fd);
      const d = r.diff?.rules;
      onDone(`Versi ${r.version} dibuat sebagai draft${d ? ` (rule +${d.added.length} / −${d.removed.length} / ~${d.changed.length})` : ""}. Setujui lalu aktifkan.`);
      setFiles([]);
      setVersion("");
    } catch (e) {
      onError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <details className="upload-box">
      <summary>Buat versi rule set baru</summary>
      <p className="small muted">
        Unggah file YAML yang diubah beserta path tujuannya (mis. <span className="mono">rulesets/2026.1/invoice.yaml</span>);
        file lain diambil dari versi aktif {base && <span className="mono">({base})</span>}. Atau unggah satu ZIP berisi folder
        <span className="mono"> rulesets/</span> dan <span className="mono">extraction/</span> lengkap. Isi divalidasi sebelum disimpan.
      </p>
      <div className="grid2">
        <label>Versi baru<input value={version} placeholder="mis. 2027.01.1" onChange={(e) => setVersion(e.target.value)} /></label>
        <label>Keterangan<input value={description} onChange={(e) => setDescription(e.target.value)} /></label>
      </div>
      <input type="file" multiple accept=".yaml,.yml,.zip" onChange={(e) =>
        setFiles(Array.from(e.target.files ?? []).map((file) => ({ file, path: guessPath(file.name) })))} />
      {files.map((f, i) => (
        <div className="file-row" key={i}>
          <span className="file-name">{f.file.name}</span>
          {!f.file.name.endsWith(".zip") && (
            <input className="mono" value={f.path} onChange={(e) => setFiles(files.map((x, j) => (j === i ? { ...x, path: e.target.value } : x)))} />
          )}
        </div>
      ))}
      <div className="actions"><button className="primary" disabled={!version || !files.length || busy} onClick={submit}>{busy ? "Memvalidasi…" : "Buat draft"}</button></div>
    </details>
  );
}

function guessPath(name: string) {
  const n = name.toLowerCase();
  if (["documents", "synonyms", "patterns", "normalization", "prompts", "manifest"].some((k) => n.startsWith(k))) return `extraction/${name}`;
  return `rulesets/2026.1/${name}`;
}

function SourceUpload({ onDone, onError }: { onDone: (m: string) => void; onError: (m: string) => void }) {
  const [code, setCode] = useState("UCP600");
  const [version, setVersion] = useState("");
  const [title, setTitle] = useState("");
  return (
    <details className="upload-box">
      <summary>Unggah versi sumber baru (PDF)</summary>
      <p className="small muted">PDF dipotong per pasal/paragraf lalu di-embed. Chunk yang isinya sama memakai ulang embedding lama.</p>
      <div className="grid3">
        <label>Kode<select value={code} onChange={(e) => setCode(e.target.value)}><option>UCP600</option><option>ISBP745</option></select></label>
        <label>Versi<input value={version} onChange={(e) => setVersion(e.target.value)} /></label>
        <label>Judul<input value={title} onChange={(e) => setTitle(e.target.value)} /></label>
      </div>
      <FileForm label="PDF sumber" accept=".pdf" disabled={!version || !title}
        submit={(f) => { const fd = new FormData(); fd.append("source_code", code); fd.append("version", version); fd.append("title", title); fd.append("file", f); return api.kbCreateSource(fd); }}
        onDone={(r) => onDone(`Sumber ${r.source_code} ${r.version} dibuat (${r.chunks ?? "?"} chunk)`)} onError={onError} />
    </details>
  );
}

function FileForm({ label, accept, submit, onDone, onError, disabled }: {
  label: string; accept: string; disabled?: boolean;
  submit: (f: File) => Promise<any>; onDone: (r: any) => void; onError: (m: string) => void;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  return (
    <div className="file-form">
      <label className="small">{label}<input type="file" accept={accept} onChange={(e) => setFile(e.target.files?.[0] ?? null)} /></label>
      <button disabled={!file || busy || disabled} onClick={async () => {
        if (!file) return;
        setBusy(true);
        try { onDone(await submit(file)); setFile(null); } catch (e) { onError((e as Error).message); } finally { setBusy(false); }
      }}>{busy ? "Memproses…" : "Unggah"}</button>
    </div>
  );
}
