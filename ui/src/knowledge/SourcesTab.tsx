import { useEffect, useState } from "react";
import { kb } from "../api";
import { LockHint, Messages, TextField, useLoad, useSaver } from "./common";
import { refLabel } from "./labels";

export default function SourcesTab({ code, version, onChanged }: { code: string; version: string; onChanged: () => void }) {
  const [q, setQ] = useState("");
  const [query, setQuery] = useState("");
  const [offset, setOffset] = useState(0);
  const chunks = useLoad(() => kb.chunks(code, version, query, offset), [code, version, query, offset]);
  const [selected, setSelected] = useState<number | "new" | null>(null);
  const saver = useSaver(async () => { await chunks.reload(); onChanged(); });

  useEffect(() => { const t = setTimeout(() => { setQuery(q); setOffset(0); }, 300); return () => clearTimeout(t); }, [q]);
  useEffect(() => { setSelected(null); }, [code, version]);

  if (chunks.error) return <Messages error={chunks.error} />;
  if (!chunks.data) return <p className="muted">Memuat pasal…</p>;
  const editable: boolean = chunks.data.editable;
  const rev: number = chunks.data.revision;
  const list: any[] = chunks.data.chunks;
  const current = typeof selected === "number" ? list.find((c) => c.id === selected) : null;

  return (
    <div>
      <LockHint editable={editable} status={chunks.data.status} />
      <p className="small muted">
        {chunks.data.title}. Teks pasal ini menjadi dasar penilaian dan rujukan pada hasil pemeriksaan. Perubahan teks langsung
        dipakai untuk pencarian pasal. Teks UCP/ISBP adalah materi berlisensi ICC, hanya untuk penggunaan internal.
      </p>
      <Messages error={saver.error} notice={saver.notice} />
      <div className="kb-layout">
        <div className="kb-list">
          <div className="filters">
            <input placeholder="Cari nomor atau isi pasal…" value={q} onChange={(e) => setQ(e.target.value)} />
            <span className="small muted">{chunks.data.total} pasal</span>
          </div>
          {editable && <button className="small-btn" onClick={() => setSelected("new")}>+ Pasal baru</button>}
          <table className="table compact selectable">
            <tbody>
              {list.map((c) => (
                <tr key={c.id} className={c.id === selected ? "selected" : ""} onClick={() => setSelected(c.id)}>
                  <td className="small"><b>{refLabel(c.article_ref)}</b></td>
                  <td className="small">{c.heading ?? ""}<div className="muted">{c.text.slice(0, 90)}…</div></td>
                  <td>{c.embedded ? null : <span className="pill pill-draft" title="Belum bisa ditemukan lewat pencarian pasal">belum terindeks</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="pager">
            <button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 50))}>‹ Sebelumnya</button>
            <span className="small muted">{offset + 1}–{Math.min(offset + 50, chunks.data.total)}</span>
            <button disabled={offset + 50 >= chunks.data.total} onClick={() => setOffset(offset + 50)}>Berikutnya ›</button>
          </div>
        </div>
        <div className="kb-detail card">
          {selected === "new" ? (
            <ChunkForm key="new" chunk={{ article_ref: `${code}-`, heading: "", text: "" }} editable={editable} busy={saver.busy}
              onSave={async (v) => { const ok = await saver.run(() => kb.addChunk(code, version, v, rev), "Pasal ditambahkan ke draft"); if (ok) setSelected(null); }} />
          ) : current ? (
            <ChunkForm key={`${current.id}-${rev}`} chunk={current} editable={editable} busy={saver.busy}
              onSave={(v) => saver.run(async () => {
                const r = await kb.updateChunk(code, version, current.id, v, rev);
                if (!r.reembedded && v.text !== current.text) throw new Error("Tersimpan, tetapi pencarian pasal belum diperbarui. Hubungi tim teknis.");
              }, "Tersimpan di draft")}
              onDelete={() => confirm(`Hapus ${refLabel(current.article_ref)} dari draft?`) &&
                saver.run(async () => { await kb.deleteChunk(code, version, current.id, rev); setSelected(null); }, "Pasal dihapus dari draft")} />
          ) : <p className="muted">Pilih pasal di kiri.</p>}
        </div>
      </div>
    </div>
  );
}

function ChunkForm({ chunk, editable, busy, onSave, onDelete }: {
  chunk: any; editable: boolean; busy: boolean; onSave: (v: any) => unknown; onDelete?: () => unknown;
}) {
  const [v, setV] = useState({ article_ref: chunk.article_ref, heading: chunk.heading ?? "", text: chunk.text });
  const dirty = v.article_ref !== chunk.article_ref || v.heading !== (chunk.heading ?? "") || v.text !== chunk.text;
  return (
    <div>
      <div className="grid2">
        <TextField label="Nomor pasal" value={v.article_ref} disabled={!editable || busy} onChange={(s) => setV({ ...v, article_ref: s })}
          hint="Contoh: UCP600-18 (UCP 600 art. 18) atau ISBP745-C1 (ISBP 745 ¶C1)." />
        <TextField label="Judul" value={v.heading} disabled={!editable || busy} onChange={(s) => setV({ ...v, heading: s })} />
      </div>
      <TextField label="Teks pasal" value={v.text} multiline disabled={!editable || busy} onChange={(s) => setV({ ...v, text: s })} />
      {editable && (
        <div className="actions">
          {onDelete && <button className="link danger" disabled={busy} onClick={() => onDelete()}>Hapus pasal</button>}
          <button className="primary" disabled={!dirty || busy} onClick={() => onSave(v)}>{busy ? "Menyimpan…" : "Simpan ke draft"}</button>
        </div>
      )}
    </div>
  );
}
