import { useEffect, useMemo, useState, type ReactNode } from "react";
import { kb, type KbKind, type KbVersions } from "../api";
import { fmtDate } from "../components";
import { Messages, nextVersion } from "../knowledge/common";
import ExtractionTab from "../knowledge/ExtractionTab";
import { DiffView, History } from "../knowledge/History";
import { STATUS_TEXT } from "../knowledge/labels";
import MasterTab from "../knowledge/MasterTab";
import RulesTab from "../knowledge/RulesTab";
import SourcesTab from "../knowledge/SourcesTab";
import TagsTab from "../knowledge/TagsTab";

type Tab = "rules" | "tags" | "extraction" | "master" | "sources" | "history" | "upload";

const TABS: [Tab, string][] = [
  ["rules", "Aturan pemeriksaan"], ["extraction", "Istilah & kata kunci"], ["tags", "Field SWIFT"],
  ["master", "Data referensi"], ["sources", "UCP / ISBP"], ["history", "Riwayat"], ["upload", "Edisi baru UCP / ISBP"],
];

/** Satu kelompok knowledge yang berversi: aturan, data referensi, atau satu sumber (UCP 600 / ISBP 745). */
interface Track { kind: KbKind; code?: string; title: string; rows: any[]; active: string | null }

/** Isi dan kegunaan setiap kelompok knowledge, dalam bahasa analis. */
const PURPOSE: Record<string, { title: string; what: string; use: string }> = {
  bundle: {
    title: "Aturan pemeriksaan",
    what: "Daftar hal yang dicek di setiap dokumen (Invoice, Bill of Lading, Certificate of Origin), istilah dan judul dokumen yang dikenali, serta nama field SWIFT pada LC.",
    use: "Menentukan apa yang diperiksa dan kapan dokumen dinyatakan discrepancy.",
  },
  master_data: {
    title: "Data referensi",
    what: "Daftar penulisan yang dianggap sama: nama pelabuhan, negara, bentuk badan usaha, dan satuan. Contoh: TG PRIOK = TANJUNG PRIOK, CO LTD = COMPANY LIMITED.",
    use: "Mencegah beda penulisan yang sebenarnya sama dianggap discrepancy.",
  },
  UCP600: {
    title: "UCP 600",
    what: "Teks UCP 600 per pasal.",
    use: "Dasar penilaian setiap temuan dan rujukan pasal di hasil pemeriksaan.",
  },
  ISBP745: {
    title: "ISBP 745",
    what: "Teks ISBP 745 per paragraf: praktik standar perbankan dalam memeriksa dokumen.",
    use: "Pelengkap UCP 600 saat menilai apakah isi dokumen dapat diterima.",
  },
};

const statusText = (r: any) => (r.is_active ? "Aktif" : STATUS_TEXT[r.status] ?? r.status);

export default function Admin() {
  const [versions, setVersions] = useState<KbVersions | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("rules");
  const [work, setWork] = useState<Record<string, string>>({});
  const [diff, setDiff] = useState<any | null>(null);
  const [sourceCode, setSourceCode] = useState("UCP600");

  const load = () => kb.versions().then((v) => { setVersions(v); setError(null); }).catch((e) => setError(e.message));
  useEffect(() => { load(); }, []);

  const tracks: Track[] = useMemo(() => {
    if (!versions) return [];
    const codes = Array.from(new Set(versions.sources.map((s) => s.source_code))).sort((a, b) => (a < b ? 1 : -1));
    return [
      { kind: "bundle", title: PURPOSE.bundle.title, rows: versions.bundles, active: versions.active.bundle },
      { kind: "master_data", title: PURPOSE.master_data.title, rows: versions.master_data, active: versions.active.master_data },
      ...codes.map((code) => ({
        kind: "source" as KbKind, code, title: PURPOSE[code]?.title ?? code,
        rows: versions.sources.filter((s) => s.source_code === code), active: versions.active.sources[code] ?? null,
      })),
    ];
  }, [versions]);

  // Versi yang sedang dilihat per kelompok: draft bila ada, selain itu versi aktif.
  const trackKey = (t: { kind: KbKind; code?: string }) => (t.code ? `source:${t.code}` : t.kind);
  const viewing = (t: Track) => work[trackKey(t)] ?? t.rows.find((r) => r.status === "draft")?.version ?? t.active ?? t.rows[0]?.version;
  const track = (kind: KbKind, code?: string) => tracks.find((t) => t.kind === kind && t.code === code);

  const act = async (fn: () => Promise<unknown>, ok: string) => {
    setError(null);
    setNotice(null);
    try { await fn(); setNotice(ok); await load(); } catch (e) { setError((e as Error).message); }
  };

  if (!versions) return <div className="page"><p className="muted">Memuat…</p><Messages error={error} /></div>;

  const bundleTrack = track("bundle")!;
  const masterTrack = track("master_data")!;
  const sourceTrack = track("source", sourceCode);
  const bundleV = viewing(bundleTrack);
  const masterV = viewing(masterTrack);
  const sourceV = sourceTrack ? viewing(sourceTrack) : undefined;
  const tabTrack = tab === "master" ? masterTrack : tab === "sources" ? sourceTrack : bundleTrack;

  return (
    <div className="page">
      <h1>Knowledge base</h1>
      <p className="lead">
        Acuan yang dipakai sistem saat memeriksa dokumen. Untuk mengubahnya, klik <b>Edit</b> pada kartu: perubahan disimpan sebagai
        draft dan belum dipakai. Setelah diperiksa, klik <b>Setujui &amp; aktifkan</b> agar dipakai untuk pemeriksaan berikutnya.
        Pemeriksaan yang sudah selalu tetap memakai acuan saat itu.
      </p>
      <Messages error={error} notice={notice} />

      <div className="track-grid">
        {tracks.map((t) => (
          <TrackCard key={trackKey(t)} track={t} viewing={viewing(t)}
            onView={(v) => setWork({ ...work, [trackKey(t)]: v })}
            onDiff={(from, to) => kb.diff(t.kind, from, to, t.code).then((d) => setDiff({ ...d, title: `${t.title}: versi ${from} → ${to}` })).catch((e) => setError(e.message))}
            act={act}
            openTab={() => { setTab(t.kind === "bundle" ? "rules" : t.kind === "master_data" ? "master" : "sources"); if (t.code) setSourceCode(t.code); }} />
        ))}
      </div>

      {diff && (
        <section className="card">
          <div className="doc-head"><h3>Perubahan {diff.title}</h3><button className="link" onClick={() => setDiff(null)}>Tutup</button></div>
          <DiffView diff={diff} />
        </section>
      )}

      <section className="card workspace">
        <div className="tabs">
          {TABS.map(([k, label]) => <button key={k} className={`tab ${tab === k ? "active" : ""}`} onClick={() => setTab(k)}>{label}</button>)}
        </div>
        {tabTrack && tab !== "upload" && tab !== "history" && (
          <WorkingOn track={tabTrack} version={tab === "master" ? masterV : tab === "sources" ? sourceV : bundleV}
            onPick={(v) => setWork({ ...work, [trackKey(tabTrack)]: v })}
            extra={tab === "sources" ? (
              <select value={sourceCode} onChange={(e) => setSourceCode(e.target.value)}>
                {tracks.filter((t) => t.kind === "source").map((t) => <option key={t.code} value={t.code}>{t.title}</option>)}
              </select>
            ) : null} />
        )}
        {tab === "rules" && bundleV && <RulesTab version={bundleV} onChanged={load} />}
        {tab === "tags" && bundleV && <TagsTab version={bundleV} onChanged={load} />}
        {tab === "extraction" && bundleV && <ExtractionTab version={bundleV} onChanged={load} />}
        {tab === "master" && masterV && <MasterTab version={masterV} onChanged={load} />}
        {tab === "sources" && sourceV && <SourcesTab code={sourceCode} version={sourceV} onChanged={load} />}
        {tab === "history" && (
          <div>
            {tracks.map((t) => (
              <details key={trackKey(t)} className="history-block" open={t.kind === "bundle"}>
                <summary><b>{t.title}</b> · versi {viewing(t)}</summary>
                <History kind={t.kind} version={viewing(t)} code={t.code} />
              </details>
            ))}
          </div>
        )}
        {tab === "upload" && <SourceUpload onDone={(m) => { setNotice(m); load(); }} onError={setError} />}
      </section>
    </div>
  );
}

function WorkingOn({ track, version, onPick, extra }: { track: Track; version?: string; onPick: (v: string) => void; extra?: ReactNode }) {
  const row = track.rows.find((r) => r.version === version);
  return (
    <div className={`working-on ${row?.status === "draft" ? "is-draft" : ""}`}>
      {extra}
      <span>Versi:</span>
      <select value={version} onChange={(e) => onPick(e.target.value)}>
        {track.rows.map((r) => <option key={r.version} value={r.version}>{r.version} · {statusText(r)}</option>)}
      </select>
      {row?.status === "draft"
        ? <span className="small">Draft dari versi <b>{row.base_version ?? "—"}</b> · {row.revision} perubahan tersimpan. Belum dipakai sampai disetujui.</span>
        : <span className="small muted">Hanya bisa dilihat. Klik <b>Edit</b> pada kartu {track.title} untuk mengubah.</span>}
    </div>
  );
}

function TrackCard({ track, viewing, onView, onDiff, act, openTab }: {
  track: Track; viewing?: string; onView: (v: string) => void; onDiff: (from: string, to: string) => void;
  act: (fn: () => Promise<unknown>, ok: string) => Promise<void>; openTab: () => void;
}) {
  const draft = track.rows.find((r) => r.status === "draft");
  const pending = track.rows.filter((r) => r.status === "approved" && !r.is_active);
  const taken = track.rows.map((r) => r.version);
  const [newVersion, setNewVersion] = useState<string | null>(null);
  const [showAll, setShowAll] = useState(false);
  const activeRow = track.rows.find((r) => r.is_active);
  const { kind, code } = track;
  const purpose = PURPOSE[code ?? kind];

  return (
    <div className="card track">
      <div className="track-head">
        <h3>{track.title}</h3>
        <span className="small muted">Versi aktif <b>{track.active ?? "—"}</b>
          {activeRow?.activated_at && <> · sejak {fmtDate(activeRow.activated_at)}</>}</span>
      </div>
      {purpose && (
        <div className="track-purpose">
          <p>{purpose.what}</p>
          <p><b>Kegunaan:</b> {purpose.use}</p>
        </div>
      )}
      {draft ? (
        <div className="draft-box">
          <div>
            <span className="pill pill-draft">Draft</span> <b>{draft.version}</b>
            <span className="small muted"> · {draft.revision} perubahan
              {draft.updated_at && <> · terakhir {fmtDate(draft.updated_at)} oleh {draft.updated_by}</>}</span>
          </div>
          <div className="row-actions">
            <button onClick={() => { onView(draft.version); openTab(); }}>Lanjut edit</button>
            {draft.base_version && <button className="link" onClick={() => onDiff(draft.base_version, draft.version)}>Lihat perubahan</button>}
            <button className="primary" onClick={() => confirm(
              `Setujui dan aktifkan versi ${draft.version}?\n\nPemeriksaan berikutnya akan memakai versi ini. Setelah disetujui, isinya tidak bisa diubah lagi.`,
            ) && act(async () => { await kb.approve(kind, draft.version, code); await kb.activate(kind, draft.version, code); }, `Versi ${draft.version} disetujui dan aktif`)}>
              Setujui &amp; aktifkan
            </button>
            <button className="link danger" onClick={() => confirm(`Buang draft ${draft.version}? Semua perubahan di draft ini akan hilang.`) &&
              act(() => kb.deleteDraft(kind, draft.version, code), `Draft ${draft.version} dibuang`)}>Buang draft</button>
          </div>
        </div>
      ) : newVersion !== null ? (
        <div className="draft-box">
          <label className="inline">Nomor versi baru
            <input value={newVersion} onChange={(e) => setNewVersion(e.target.value)} />
          </label>
          {taken.includes(newVersion.trim()) && <span className="small warn">Nomor versi ini sudah dipakai.</span>}
          <div className="row-actions">
            <button className="primary" disabled={!newVersion.trim() || taken.includes(newVersion.trim())} onClick={() =>
              act(async () => {
                await kb.createDraft(kind, track.active!, newVersion.trim(), code);
                onView(newVersion.trim());
                setNewVersion(null);
                openTab();
              }, `Draft ${newVersion} dibuat. Silakan ubah isinya di bawah.`)}>Mulai edit</button>
            <button onClick={() => setNewVersion(null)}>Batal</button>
          </div>
        </div>
      ) : (
        <div className="row-actions">
          <button className="primary" disabled={!track.active} onClick={() => setNewVersion(nextVersion(track.active, taken))}>Edit</button>
          <button onClick={() => { if (track.active) onView(track.active); openTab(); }}>Lihat isi</button>
        </div>
      )}
      {pending.map((r) => (
        <div key={r.version} className="small">
          Versi <b>{r.version}</b> sudah disetujui tetapi belum aktif.{" "}
          <button className="link" onClick={() => act(() => kb.activate(kind, r.version, code), `Versi ${r.version} aktif`)}>Aktifkan</button>
        </div>
      ))}
      <button className="link small" onClick={() => setShowAll(!showAll)}>{showAll ? "Sembunyikan riwayat versi" : `Riwayat versi (${track.rows.length})`}</button>
      {showAll && (
        <table className="table compact">
          <tbody>
            {track.rows.map((r) => (
              <tr key={r.version} className={r.version === viewing ? "selected" : ""}>
                <td className="small"><b>{r.version}</b></td>
                <td><span className={`pill ${r.is_active ? "pill-done" : `pill-${r.status}`}`}>{statusText(r)}</span></td>
                <td className="small muted">{fmtDate(r.created_at)} · {r.created_by}</td>
                <td className="row-actions">
                  <button className="link" onClick={() => { onView(r.version); openTab(); }}>Lihat</button>
                  {track.active && r.version !== track.active && <button className="link" onClick={() => onDiff(track.active!, r.version)}>Bandingkan dengan aktif</button>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

function SourceUpload({ onDone, onError }: { onDone: (m: string) => void; onError: (m: string) => void }) {
  const [code, setCode] = useState("UCP600");
  const [version, setVersion] = useState("");
  const [title, setTitle] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    if (!file) return;
    const fd = new FormData();
    fd.append("source_code", code); fd.append("version", version); fd.append("title", title); fd.append("file", file);
    setBusy(true);
    try {
      const r = await kb.uploadSource(fd);
      onDone(`${code === "UCP600" ? "UCP 600" : "ISBP 745"} versi ${r.version} diunggah sebagai draft (${r.chunks ?? "?"} pasal). Periksa isinya, lalu setujui & aktifkan.`);
      setFile(null); setVersion(""); setTitle("");
    } catch (e) {
      onError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div>
      <p className="small muted">
        Gunakan saat ICC menerbitkan edisi atau revisi baru. Unggah PDF resminya; sistem memecahnya per pasal secara otomatis.
        Hasilnya menjadi draft yang bisa diperiksa dan dikoreksi di tab UCP / ISBP sebelum disetujui.
      </p>
      <div className="grid3">
        <label>Publikasi<select value={code} onChange={(e) => setCode(e.target.value)}><option value="UCP600">UCP 600</option><option value="ISBP745">ISBP 745</option></select></label>
        <label>Versi / tahun edisi<input value={version} placeholder="mis. 2027" onChange={(e) => setVersion(e.target.value)} /></label>
        <label>Judul<input value={title} placeholder="mis. ICC UCP 600 revisi 2027" onChange={(e) => setTitle(e.target.value)} /></label>
      </div>
      <div className="file-form">
        <label className="small">File PDF<input type="file" accept=".pdf" onChange={(e) => setFile(e.target.files?.[0] ?? null)} /></label>
        <button className="primary" disabled={!file || !version.trim() || !title.trim() || busy} onClick={submit}>{busy ? "Memproses…" : "Unggah"}</button>
      </div>
    </div>
  );
}
