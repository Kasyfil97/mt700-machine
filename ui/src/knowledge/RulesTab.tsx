import { useEffect, useMemo, useState } from "react";
import { kb } from "../api";
import { Chips, LockHint, Messages, TextField, same, useLoad, useSaver } from "./common";
import { CHECK_TYPE, checkTypeLabel, docLabel, refLabel } from "./labels";

const EMPTY_RULE = {
  item: "", check_type: "", mandatory: true, source_tags: [] as string[],
  rule_text: { tidak_disebut: "", disebut: "" }, reject_condition: "", citation: "", condition: "",
  disebut_khusus_patterns: [] as string[], disusun_manual: true,
};

export default function RulesTab({ version, onChanged }: { version: string; onChanged: () => void }) {
  const rules = useLoad(() => kb.rules(version), [version]);
  const tags = useLoad(() => kb.tags(version), [version]);
  const ext = useLoad(() => kb.extraction(version), [version]);
  const [docType, setDocType] = useState("ALL");
  const [q, setQ] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);

  const list: any[] = rules.data?.rules ?? [];
  const docTypes = useMemo(() => Array.from(new Set(list.map((r) => r.document_type))), [list]);
  const checkTypes = useMemo(() => Array.from(new Set([...Object.keys(CHECK_TYPE), ...list.map((r) => r.check_type)])).sort(), [list]);
  const shown = list.filter((r) => (docType === "ALL" || r.document_type === docType) &&
    (!q || `${r.id} ${r.item} ${checkTypeLabel(r.check_type)} ${r.citation ?? ""}`.toLowerCase().includes(q.toLowerCase())));
  const current = list.find((r) => `${r.ruleset}/${r.id}` === selected) ?? null;
  const tagOptions = Object.entries(tags.data?.message_types?.MT700 ?? {}).map(([value, label]) => ({ value, label: String(label) }));
  const patternOptions = (ext.data?.files?.patterns?.collections?.disebut_khusus?.entries ?? [])
    .map((p: any) => ({ value: p.id, label: p.phrase ?? p.description?.split(/[.(]/)[0] ?? p.id }));
  const editable = !!rules.data?.editable;

  useEffect(() => { if (!selected && shown.length) setSelected(`${shown[0].ruleset}/${shown[0].id}`); }, [shown, selected]);

  if (rules.error) return <Messages error={rules.error} />;
  if (!rules.data) return <p className="muted">Memuat aturan…</p>;

  const reload = async () => { await rules.reload(); await tags.reload(); onChanged(); };

  return (
    <div>
      <LockHint editable={editable} status={rules.data.status} />
      <p className="small muted">Hal yang diperiksa pada setiap dokumen, ketentuannya, dan kapan dinyatakan discrepancy.</p>
      <div className="kb-layout">
        <div className="kb-list">
          <div className="filters">
            <select value={docType} onChange={(e) => setDocType(e.target.value)}>
              <option value="ALL">Semua dokumen ({list.length})</option>
              {docTypes.map((d) => <option key={d} value={d}>{docLabel(d)}</option>)}
            </select>
            <input placeholder="Cari…" value={q} onChange={(e) => setQ(e.target.value)} />
          </div>
          {editable && <button className="small-btn" onClick={() => { setCreating(true); setSelected(null); }}>+ Tambah pemeriksaan</button>}
          <table className="table compact selectable">
            <tbody>
              {shown.map((r) => {
                const key = `${r.ruleset}/${r.id}`;
                return (
                  <tr key={key} className={key === selected && !creating ? "selected" : ""} onClick={() => { setSelected(key); setCreating(false); }}>
                    <td><b>{r.item}</b><div className="small muted">{docLabel(r.document_type)} · {r.id}</div></td>
                    <td>{r.mandatory ? <span className="pill">wajib</span> : null}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <div className="kb-detail card">
          {creating ? (
            <RuleForm key="new" version={version} revision={rules.data.revision} editable={editable}
              rule={{ ...EMPTY_RULE, id: "", ruleset: list[0]?.ruleset ?? "", document_type: docType !== "ALL" ? docType : docTypes[0] }}
              docTypes={docTypes} checkTypes={checkTypes} isNew tagOptions={tagOptions} patternOptions={patternOptions}
              onSaved={async (id) => { setCreating(false); await reload(); setSelected(id); }} />
          ) : current ? (
            <RuleForm key={selected} version={version} revision={rules.data.revision} editable={editable}
              rule={current} docTypes={docTypes} checkTypes={checkTypes} tagOptions={tagOptions} patternOptions={patternOptions}
              onSaved={async () => { await reload(); }} onDeleted={async () => { setSelected(null); await reload(); }} />
          ) : <p className="muted">Pilih pemeriksaan di kiri.</p>}
        </div>
      </div>
    </div>
  );
}

function RuleForm({ version, revision, editable, rule, docTypes, checkTypes, isNew, tagOptions, patternOptions, onSaved, onDeleted }: {
  version: string; revision: number; editable: boolean; rule: any; docTypes: string[]; checkTypes: string[]; isNew?: boolean;
  tagOptions: { value: string; label: string }[]; patternOptions: { value: string; label: string }[];
  onSaved: (key: string) => unknown; onDeleted?: () => unknown;
}) {
  const initial = useMemo(() => ({
    id: rule.id ?? "", document_type: rule.document_type, item: rule.item ?? "", check_type: rule.check_type ?? "",
    mandatory: !!rule.mandatory, condition: rule.condition ?? "", source_tags: rule.source_tags ?? [],
    rule_text: { tidak_disebut: rule.rule_text?.tidak_disebut ?? "", disebut: rule.rule_text?.disebut ?? "" },
    reject_condition: rule.reject_condition ?? "", citation: rule.citation ?? "",
    disebut_khusus_patterns: rule.disebut_khusus_patterns ?? [], disusun_manual: !!rule.disusun_manual,
  }), [rule]);
  const [form, setForm] = useState(initial);
  const saver = useSaver(() => undefined);
  const set = (k: string, v: unknown) => setForm((f) => ({ ...f, [k]: v }));
  const dirty = !same(form, initial);
  const disabled = !editable || saver.busy;
  const missing = !form.item.trim() || !form.check_type || (isNew && !form.id.trim());

  const changed = () => {
    const out: Record<string, unknown> = {};
    for (const k of ["item", "check_type", "mandatory", "condition", "source_tags", "rule_text", "reject_condition",
      "citation", "disebut_khusus_patterns", "disusun_manual"] as const) {
      if (isNew || !same((form as any)[k], (initial as any)[k])) out[k] = (form as any)[k];
    }
    return out;
  };

  const save = () => saver.run(async () => {
    if (isNew) {
      await kb.addRule(version, rule.ruleset, form.document_type, { id: form.id.trim(), ...changed() }, revision);
    } else {
      await kb.updateRule(version, rule.ruleset, rule.id, changed(), revision);
    }
    await onSaved(`${rule.ruleset}/${isNew ? form.id.trim() : rule.id}`);
  }, isNew ? "Pemeriksaan ditambahkan ke draft" : "Tersimpan di draft");

  return (
    <div className="rule-form">
      <div className="doc-head">
        <h3>{isNew ? "Pemeriksaan baru" : rule.item}</h3>
        {!isNew && <span className="small muted">{docLabel(rule.document_type)} · kode {rule.id}</span>}
      </div>
      <Messages error={saver.error} notice={saver.notice} />
      {isNew && (
        <div className="grid2">
          <label className="field"><span>Dokumen</span>
            <select value={form.document_type} onChange={(e) => set("document_type", e.target.value)}>
              {docTypes.map((d) => <option key={d} value={d}>{docLabel(d)}</option>)}
            </select>
          </label>
          <TextField label="Kode pemeriksaan" value={form.id} onChange={(v) => set("id", v.toUpperCase().replace(/\s+/g, "-"))}
            placeholder="mis. INV-HS-CODE" hint="Kode singkat yang unik, tampil di hasil pemeriksaan." />
        </div>
      )}
      <div className="grid2">
        <TextField label="Nama pemeriksaan" value={form.item} disabled={disabled} onChange={(v) => set("item", v)} />
        <label className="field"><span>Jenis pemeriksaan</span>
          <select value={form.check_type} disabled={disabled || !isNew} onChange={(e) => set("check_type", e.target.value)}>
            {!form.check_type && <option value="">Pilih…</option>}
            {checkTypes.map((c) => <option key={c} value={c}>{checkTypeLabel(c)}</option>)}
          </select>
          {!isNew && <span className="small muted">Menentukan cara sistem memeriksa; hubungi tim teknis untuk mengubahnya.</span>}
        </label>
      </div>
      <label className="check"><input type="checkbox" checked={form.mandatory} disabled={disabled} onChange={(e) => set("mandatory", e.target.checked)} /> Wajib diperiksa</label>
      <Chips label="Field LC yang menjadi acuan" values={form.source_tags} disabled={disabled} restrict
        options={tagOptions} onChange={(v) => set("source_tags", v)} placeholder="Ketik nomor field, mis. 46A"
        hint="Isi field LC ini dibandingkan dengan dokumen." />
      <TextField label="Ketentuan standar (jika LC tidak mengatur khusus)" value={form.rule_text.tidak_disebut} multiline disabled={disabled}
        onChange={(v) => set("rule_text", { ...form.rule_text, tidak_disebut: v })} />
      <TextField label="Ketentuan jika LC mengatur khusus" value={form.rule_text.disebut} multiline disabled={disabled}
        onChange={(v) => set("rule_text", { ...form.rule_text, disebut: v })} />
      <Chips label="Kata kunci di LC yang menandakan aturan khusus" values={form.disebut_khusus_patterns} disabled={disabled} restrict
        options={patternOptions} onChange={(v) => set("disebut_khusus_patterns", v)} placeholder="Pilih kata kunci"
        hint="Kelola daftar kata kunci di tab Istilah & kata kunci." />
      <TextField label="Kondisi yang menyebabkan discrepancy" value={form.reject_condition} multiline disabled={disabled} onChange={(v) => set("reject_condition", v)} />
      <TextField label="Hanya berlaku jika (opsional)" value={form.condition} disabled={disabled} onChange={(v) => set("condition", v)} />
      <TextField label="Rujukan UCP 600 / ISBP 745" value={form.citation} disabled={disabled} onChange={(v) => set("citation", v)}
        placeholder="mis. UCP 600 art. 18(a)(i); ISBP 745 C2" />
      <CitationPreview text={form.citation} />
      <label className="check"><input type="checkbox" checked={form.disusun_manual} disabled={disabled} onChange={(e) => set("disusun_manual", e.target.checked)} /> Ketentuan ini masih perlu dikonfirmasi trade ops</label>
      {editable && (
        <div className="actions">
          {!isNew && onDeleted && (
            <button className="link danger" disabled={saver.busy} onClick={() => {
              if (confirm(`Hapus pemeriksaan "${rule.item}" dari draft ${version}?`)) {
                saver.run(async () => { await kb.deleteRule(version, rule.ruleset, rule.id, revision); await onDeleted(); }, "Pemeriksaan dihapus dari draft");
              }
            }}>Hapus pemeriksaan</button>
          )}
          <button disabled={!dirty || saver.busy} onClick={() => setForm(initial)}>Batalkan</button>
          <button className="primary" disabled={(!dirty && !isNew) || saver.busy || missing} onClick={save}>
            {saver.busy ? "Menyimpan…" : "Simpan ke draft"}
          </button>
        </div>
      )}
    </div>
  );
}

function CitationPreview({ text }: { text: string }) {
  const [data, setData] = useState<any>(null);
  useEffect(() => {
    if (!text.trim()) { setData(null); return; }
    const t = setTimeout(() => kb.citations(text).then(setData).catch(() => setData(null)), 400);
    return () => clearTimeout(t);
  }, [text]);
  if (!data) return null;
  if (!data.refs.length) return <p className="small warn citation-preview">Rujukan belum dikenali. Gunakan format seperti "UCP 600 art. 18" atau "ISBP 745 C2".</p>;
  return (
    <details className="citation-preview">
      <summary className="small">Lihat teks pasal: {data.refs.map((r: string) => <span key={r} className="chip">{refLabel(r)}</span>)}</summary>
      {data.chunks.map((c: any, i: number) => (
        <div key={i} className="chunk-preview">
          <div className="small"><b>{refLabel(c.article_ref)}</b> {c.heading}</div>
          <pre>{c.text}</pre>
        </div>
      ))}
    </details>
  );
}
