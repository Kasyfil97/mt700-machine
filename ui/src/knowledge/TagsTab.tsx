import { useState } from "react";
import { kb } from "../api";
import { LockHint, Messages, useLoad, useSaver } from "./common";
import { MESSAGE_TYPE } from "./labels";

export default function TagsTab({ version, onChanged }: { version: string; onChanged: () => void }) {
  const tags = useLoad(() => kb.tags(version), [version]);
  const [mt, setMt] = useState("MT700");
  const [q, setQ] = useState("");
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [newTag, setNewTag] = useState({ tag: "", name: "" });
  const saver = useSaver(async () => { setEdits({}); await tags.reload(); onChanged(); });

  if (tags.error) return <Messages error={tags.error} />;
  if (!tags.data) return <p className="muted">Memuat daftar field…</p>;
  const editable: boolean = tags.data.editable;
  const rev: number = tags.data.revision;
  const types = Object.keys(tags.data.message_types);
  if (!types.length) return <p className="muted">Versi {version} belum memiliki daftar field SWIFT.</p>;
  const entries = Object.entries<string>(tags.data.message_types[mt] ?? {})
    .filter(([t, n]) => !q || `${t} ${n}`.toLowerCase().includes(q.toLowerCase()));
  const usedBy: Record<string, string[]> = tags.data.used_by ?? {};

  return (
    <div>
      <LockHint editable={editable} status={tags.data.status} />
      <p className="small muted">
        Nama resmi field pada pesan SWIFT. Sistem memakai daftar ini untuk membaca LC dan amandemen; field yang tidak ada di
        daftar akan ditandai untuk dicek manual. Field yang masih dipakai pemeriksaan tidak bisa dihapus.
      </p>
      <Messages error={saver.error} notice={saver.notice} />
      <div className="filters">
        <div className="seg">
          {types.map((t) => (
            <button key={t} className={t === mt ? "on" : ""} onClick={() => { setMt(t); setEdits({}); }}>
              {MESSAGE_TYPE[t] ?? t} <span className="muted">({Object.keys(tags.data.message_types[t]).length})</span>
            </button>
          ))}
        </div>
        <input placeholder="Cari nomor atau nama field…" value={q} onChange={(e) => setQ(e.target.value)} />
      </div>
      <table className="table compact">
        <thead><tr><th style={{ width: 80 }}>Field</th><th>Nama resmi</th><th>Dipakai pemeriksaan</th><th style={{ width: 170 }} /></tr></thead>
        <tbody>
          {entries.map(([tag, name]) => {
            const value = edits[tag] ?? name;
            const dirty = value !== name;
            const users = mt === "MT700" ? usedBy[tag] ?? [] : [];
            return (
              <tr key={tag}>
                <td className="mono">{tag}</td>
                <td><input className="wide" value={value} disabled={!editable || saver.busy} onChange={(e) => setEdits({ ...edits, [tag]: e.target.value })} /></td>
                <td className="small muted">{users.length ? `${users.length} pemeriksaan` : "—"}</td>
                <td>
                  {editable && (
                    <span className="row-actions">
                      {dirty && <button className="primary" disabled={saver.busy || !value.trim()}
                        onClick={() => saver.run(() => kb.updateTag(version, mt, tag, value, rev), `Field ${tag} diperbarui di draft`)}>Simpan</button>}
                      {dirty && <button onClick={() => { const e = { ...edits }; delete e[tag]; setEdits(e); }}>Batal</button>}
                      {!dirty && (
                        <button className="link danger" disabled={saver.busy || users.length > 0}
                          title={users.length ? `Dipakai oleh: ${users.join(", ")}` : ""}
                          onClick={() => confirm(`Hapus field ${tag} dari daftar ${MESSAGE_TYPE[mt] ?? mt}?`) &&
                            saver.run(() => kb.deleteTag(version, mt, tag, rev), `Field ${tag} dihapus dari draft`)}>Hapus</button>
                      )}
                    </span>
                  )}
                </td>
              </tr>
            );
          })}
          {editable && (
            <tr className="add-row">
              <td><input style={{ width: 70 }} placeholder="mis. 45H" value={newTag.tag}
                onChange={(e) => setNewTag({ ...newTag, tag: e.target.value.toUpperCase() })} /></td>
              <td><input className="wide" placeholder="Nama resmi field" value={newTag.name} onChange={(e) => setNewTag({ ...newTag, name: e.target.value })} /></td>
              <td />
              <td><button disabled={!newTag.tag.trim() || !newTag.name.trim() || saver.busy} onClick={async () => {
                if (await saver.run(() => kb.addTag(version, mt, newTag.tag, newTag.name, rev), `Field ${newTag.tag} ditambahkan ke draft`)) {
                  setNewTag({ tag: "", name: "" });
                }
              }}>Tambah</button></td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  );
}
