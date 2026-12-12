import { useEffect, useState } from "react";
import { kb } from "../api";
import { EntryFields, LockHint, Messages, same, useLoad, useSaver, type FieldSpec } from "./common";
import { docLabel, EXTRACTION_SECTION } from "./labels";

/**
 * Istilah & kata kunci yang dikelola analis. Bagian teknis (pola regex, prompt AI,
 * pengaturan normalisasi) tetap ada di knowledge base tetapi tidak ditampilkan di sini.
 */
interface Section {
  file: string;
  coll: string;
  fields: FieldSpec[];
  title: (e: any) => string;
  subtitle?: (e: any) => string;
  canAdd: boolean;
  canDelete: boolean;
  blank?: () => Record<string, any>;
  /** Entri yang tidak boleh diubah analis (mis. kata kunci berbasis pola teknis). */
  readOnly?: (e: any) => boolean;
}

const SECTIONS: Section[] = [
  {
    file: "synonyms", coll: "synonyms", canAdd: false, canDelete: false,
    fields: [{ key: "titles", type: "chips", hint: "Ketik judul lalu tekan Enter." }],
    title: (e) => docLabel(e.document_type),
    subtitle: (e) => (e.titles ?? []).join(", "),
  },
  {
    file: "patterns", coll: "disebut_khusus", canAdd: true, canDelete: true,
    fields: [
      { key: "phrase", hint: "Tulis persis seperti di LC, mis. MANUALLY SIGNED." },
      { key: "description", type: "textarea", hint: "Opsional: contoh klausul LC atau alasan." },
    ],
    title: (e) => e.phrase ?? e.description?.split(/[.(]/)[0] ?? e.id,
    subtitle: (e) => e.description ?? "",
    blank: () => ({ phrase: "", description: "" }),
    readOnly: (e) => !e.phrase,
  },
  {
    file: "normalization", coll: "replacements", canAdd: true, canDelete: true,
    fields: [{ key: "from" }, { key: "to" }],
    title: (e) => `${e.from} → ${e.to}`,
    blank: () => ({ from: "", to: "" }),
  },
  {
    file: "documents", coll: "document_types", canAdd: false, canDelete: false,
    fields: [{ key: "name" }, { key: "supported", type: "bool" }],
    title: (e) => e.name,
    subtitle: (e) => (e.supported ? "Diperiksa sistem" : "Belum diperiksa otomatis"),
  },
];

const slug = (s: string) => s.trim().toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "").slice(0, 60);

export default function ExtractionTab({ version, onChanged }: { version: string; onChanged: () => void }) {
  const ext = useLoad(() => kb.extraction(version), [version]);
  const [sectionKey, setSectionKey] = useState(`${SECTIONS[0].file}/${SECTIONS[0].coll}`);
  const [selected, setSelected] = useState<number | "new" | null>(null);
  const [q, setQ] = useState("");
  const saver = useSaver(async () => { await ext.reload(); onChanged(); });

  useEffect(() => { setSelected(null); setQ(""); }, [sectionKey, version]);

  if (ext.error) return <Messages error={ext.error} />;
  if (!ext.data) return <p className="muted">Memuat…</p>;
  const editable: boolean = ext.data.editable;
  const rev: number = ext.data.revision;
  const sec = SECTIONS.find((s) => `${s.file}/${s.coll}` === sectionKey)!;
  const coll = ext.data.files?.[sec.file]?.collections?.[sec.coll];
  const idField: string | null = coll?.id_field ?? null;
  const entries: any[] = coll?.entries ?? [];
  const shown = entries.map((e, i) => ({ e, i }))
    .filter(({ e }) => !q || JSON.stringify(e).toLowerCase().includes(q.toLowerCase()));
  const entryId = (i: number) => String(idField ? entries[i][idField] : i);
  const current = typeof selected === "number" ? entries[selected] : null;

  const create = (value: Record<string, any>) => {
    const entry = { ...value };
    if (sec.coll === "disebut_khusus") {
      const base = slug(entry.phrase || "kata_kunci") || "kata_kunci";
      let id = base;
      for (let n = 2; entries.some((x) => x.id === id); n++) id = `${base}_${n}`;
      entry.id = id;
      if (!entry.description) delete entry.description;
    }
    return entry;
  };

  return (
    <div>
      <LockHint editable={editable} status={ext.data.status} />
      <Messages error={saver.error} notice={saver.notice} />
      <div className="filters">
        <div className="seg wrap">
          {SECTIONS.map((s) => {
            const key = `${s.file}/${s.coll}`;
            const n = ext.data.files?.[s.file]?.collections?.[s.coll]?.entries?.length ?? 0;
            return <button key={key} className={key === sectionKey ? "on" : ""} onClick={() => setSectionKey(key)}>
              {EXTRACTION_SECTION[key].title} <span className="muted">({n})</span></button>;
          })}
        </div>
      </div>
      <p className="small muted">{EXTRACTION_SECTION[sectionKey].help}</p>
      <div className="kb-layout">
        <div className="kb-list">
          <div className="filters">
            <input placeholder="Cari…" value={q} onChange={(e) => setQ(e.target.value)} />
            {editable && sec.canAdd && <button className="small-btn" onClick={() => setSelected("new")}>+ Tambah</button>}
          </div>
          <table className="table compact selectable">
            <tbody>
              {shown.map(({ e, i }) => (
                <tr key={i} className={i === selected ? "selected" : ""} onClick={() => setSelected(i)}>
                  <td><b>{sec.title(e)}</b>{sec.subtitle && <div className="small muted clamp">{sec.subtitle(e)}</div>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="kb-detail card">
          {selected === "new" ? (
            <EntryForm key="new" title="Entri baru" entry={sec.blank?.() ?? {}} fields={sec.fields} editable={editable} busy={saver.busy} isNew
              onSave={async (v) => {
                if (await saver.run(() => kb.addEntry(version, sec.file, sec.coll, create(v), rev), "Ditambahkan ke draft")) setSelected(null);
              }} />
          ) : current ? (
            <EntryForm key={`${sectionKey}-${selected}`} title={sec.title(current)} entry={current} fields={sec.fields}
              editable={editable && !sec.readOnly?.(current)} busy={saver.busy}
              note={sec.readOnly?.(current) ? "Kata kunci ini dikenali dengan pola khusus dan diatur oleh tim teknis." : undefined}
              onSave={(v) => saver.run(() => kb.updateEntry(version, sec.file, sec.coll, entryId(selected as number), v, rev), "Tersimpan di draft")}
              onDelete={editable && sec.canDelete && !sec.readOnly?.(current) ? () => confirm("Hapus entri ini dari draft?") &&
                saver.run(async () => { await kb.deleteEntry(version, sec.file, sec.coll, entryId(selected as number), rev); setSelected(null); }, "Dihapus dari draft") : undefined} />
          ) : <p className="muted">Pilih entri di kiri.</p>}
        </div>
      </div>
    </div>
  );
}

function EntryForm({ title, entry, fields, editable, busy, isNew, note, onSave, onDelete }: {
  title: string; entry: any; fields: FieldSpec[]; editable: boolean; busy: boolean; isNew?: boolean; note?: string;
  onSave: (v: any) => unknown; onDelete?: () => unknown;
}) {
  const [value, setValue] = useState(entry);
  const dirty = !same(value, entry);
  const missing = fields.some((f) => (f.type ?? "text") === "text" && f.key !== "description" && !String(value[f.key] ?? "").trim());
  return (
    <div>
      <h3>{title}</h3>
      {note && <p className="small muted">{note}</p>}
      <EntryFields value={value} fields={fields} onChange={setValue} disabled={!editable || busy} />
      {editable && (
        <div className="actions">
          {onDelete && <button className="link danger" disabled={busy} onClick={() => onDelete()}>Hapus</button>}
          <button disabled={!dirty || busy} onClick={() => setValue(entry)}>Batalkan</button>
          <button className="primary" disabled={(!dirty && !isNew) || busy || missing} onClick={() => onSave(value)}>
            {busy ? "Menyimpan…" : "Simpan ke draft"}
          </button>
        </div>
      )}
    </div>
  );
}
