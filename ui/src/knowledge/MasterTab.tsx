import { useEffect, useState } from "react";
import { kb } from "../api";
import { EntryFields, LockHint, Messages, TextField, same, useLoad, useSaver, type FieldSpec } from "./common";
import { CATEGORY, docLabel, fieldLabel, humanize } from "./labels";

/** Kolom per kategori; kolom lain di data (bila ada) tetap tersimpan apa adanya. */
const FIELDS: Record<string, FieldSpec[]> = {
  port_alias: [{ key: "aliases", type: "chips" }, { key: "country", hint: "Kode negara 2 huruf, mis. ID, CN." }],
  country_alias: [{ key: "aliases", type: "chips" }],
  company_suffix: [{ key: "variants", type: "chips" }],
  unit: [{ key: "aliases", type: "chips" }, { key: "base" }, { key: "factor", type: "number", hint: "1 satuan ini = faktor × satuan dasar." }],
  doc_title_synonym: [{ key: "titles", type: "chips" }],
};

const fieldsFor = (cat: string, sample?: Record<string, any>): FieldSpec[] =>
  FIELDS[cat] ?? Object.keys(sample ?? {}).map((key) => ({ key }));

const summary = (v: Record<string, any>) =>
  Object.entries(v).map(([k, x]) => `${fieldLabel(k)}: ${Array.isArray(x) ? x.join(", ") : String(x)}`).join(" · ");

export default function MasterTab({ version, onChanged }: { version: string; onChanged: () => void }) {
  const md = useLoad(() => kb.masterData(version), [version]);
  const [cat, setCat] = useState<string | null>(null);
  const [key, setKey] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const [adding, setAdding] = useState(false);
  const saver = useSaver(async () => { await md.reload(); onChanged(); });

  const cats = Object.keys(md.data?.data ?? {});
  useEffect(() => { if (!cat && cats.length) setCat(cats[0]); }, [cats, cat]);

  if (md.error) return <Messages error={md.error} />;
  if (!md.data) return <p className="muted">Memuat data referensi…</p>;
  const editable: boolean = md.data.editable;
  const rev: number = md.data.revision;
  const catInfo = cat ? CATEGORY[cat] : undefined;
  const keyText = (k: string) => (cat === "doc_title_synonym" ? docLabel(k) : k);
  const entries = Object.entries<any>(cat ? md.data.data[cat] ?? {} : {})
    .filter(([k, v]) => !q || `${keyText(k)} ${JSON.stringify(v)}`.toLowerCase().includes(q.toLowerCase()));
  const current = key && cat ? md.data.data[cat]?.[key] : null;
  const sample = Object.values<any>(md.data.data[cat ?? ""] ?? {})[0];
  const fields = cat ? fieldsFor(cat, sample) : [];
  const blank = () => Object.fromEntries(fields.map((f) => [f.key, f.type === "chips" ? [] : f.type === "number" ? 1 : ""]));

  return (
    <div>
      <LockHint editable={editable} status={md.data.status} />
      <Messages error={saver.error} notice={saver.notice} />
      <div className="filters">
        <div className="seg wrap">
          {cats.map((c) => (
            <button key={c} className={c === cat ? "on" : ""} onClick={() => { setCat(c); setKey(null); setAdding(false); }}>
              {CATEGORY[c]?.label ?? humanize(c)} <span className="muted">({Object.keys(md.data.data[c]).length})</span>
            </button>
          ))}
        </div>
      </div>
      {catInfo && <p className="small muted">{catInfo.help}</p>}
      <div className="kb-layout">
        <div className="kb-list">
          <div className="filters">
            <input placeholder="Cari…" value={q} onChange={(e) => setQ(e.target.value)} />
            {editable && cat && cat !== "doc_title_synonym" && <button className="small-btn" onClick={() => { setAdding(true); setKey(null); }}>+ Tambah</button>}
          </div>
          <table className="table compact selectable">
            <tbody>
              {entries.map(([k, v]) => (
                <tr key={k} className={k === key && !adding ? "selected" : ""} onClick={() => { setKey(k); setAdding(false); }}>
                  <td><b>{keyText(k)}</b><div className="small muted clamp">{summary(v)}</div></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="kb-detail card">
          {adding && cat ? (
            <MasterForm key="new" isNew keyLabel={catInfo?.keyLabel ?? "Nama"} entryKey="" value={blank()} fields={fields} editable={editable} busy={saver.busy}
              onSave={async (k, v) => { if (await saver.run(() => kb.addMaster(version, cat, k, v, rev), `${k} ditambahkan ke draft`)) { setAdding(false); setKey(k); } }} />
          ) : current && cat && key ? (
            <MasterForm key={key} keyLabel={catInfo?.keyLabel ?? "Nama"} entryKey={key} keyLocked={cat === "doc_title_synonym"} keyDisplay={keyText(key)}
              value={current} fields={fieldsFor(cat, current)} editable={editable} busy={saver.busy}
              onSave={async (k, v) => { if (await saver.run(() => kb.updateMaster(version, cat, key, v, rev, k !== key ? k : undefined), "Tersimpan di draft")) setKey(k); }}
              onDelete={cat === "doc_title_synonym" ? undefined : () => confirm(`Hapus ${key} dari draft?`) &&
                saver.run(async () => { await kb.deleteMaster(version, cat, key, rev); setKey(null); }, `${key} dihapus dari draft`)} />
          ) : <p className="muted">Pilih entri di kiri.</p>}
        </div>
      </div>
    </div>
  );
}

function MasterForm({ keyLabel, entryKey, keyLocked, keyDisplay, value, fields, editable, busy, isNew, onSave, onDelete }: {
  keyLabel: string; entryKey: string; keyLocked?: boolean; keyDisplay?: string; value: Record<string, any>; fields: FieldSpec[];
  editable: boolean; busy: boolean; isNew?: boolean;
  onSave: (key: string, value: Record<string, any>) => unknown; onDelete?: () => unknown;
}) {
  const [k, setK] = useState(entryKey);
  const [v, setV] = useState(value);
  const dirty = k !== entryKey || !same(v, value);
  return (
    <div>
      {keyLocked
        ? <h3>{keyDisplay}</h3>
        : <TextField label={keyLabel} value={k} disabled={!editable || busy} onChange={(s) => setK(s.toUpperCase())} />}
      <EntryFields value={v} fields={fields} onChange={setV} disabled={!editable || busy} />
      {editable && (
        <div className="actions">
          {onDelete && <button className="link danger" disabled={busy} onClick={() => onDelete()}>Hapus</button>}
          <button disabled={!dirty || busy} onClick={() => { setK(entryKey); setV(value); }}>Batalkan</button>
          <button className="primary" disabled={(!dirty && !isNew) || busy || !k.trim()} onClick={() => onSave(k.trim(), v)}>
            {busy ? "Menyimpan…" : "Simpan ke draft"}
          </button>
        </div>
      )}
    </div>
  );
}
