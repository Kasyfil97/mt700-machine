import { useCallback, useEffect, useId, useState, type ReactNode } from "react";
import { fieldLabel } from "./labels";

/** Muat data async dengan status loading/error dan fungsi reload. */
export function useLoad<T>(fn: () => Promise<T>, deps: unknown[]) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const reload = useCallback(() => {
    setLoading(true);
    return fn()
      .then((d) => { setData(d); setError(null); })
      .catch((e) => setError((e as Error).message))
      .finally(() => setLoading(false));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  useEffect(() => { reload(); }, [reload]);
  return { data, error, loading, reload };
}

/** Jalankan aksi simpan: tampilkan pesan, muat ulang bila berhasil. */
export function useSaver(onSaved: () => unknown) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await fn();
      setNotice(ok);
      await onSaved();
      return true;
    } catch (e) {
      setError((e as Error).message);
      return false;
    } finally {
      setBusy(false);
    }
  };
  return { busy, error, notice, run, setError, clear: () => { setError(null); setNotice(null); } };
}

export function Messages({ error, notice }: { error?: string | null; notice?: string | null }) {
  return (
    <>
      {error && <div className="alert">{error}</div>}
      {notice && <div className="notice">{notice}</div>}
    </>
  );
}

/** Status hanya-baca sudah ditampilkan di bilah versi tiap tab; komponen ini sengaja tidak menampilkan apa pun lagi. */
export function LockHint(_props: { editable: boolean; status?: string }) {
  return null;
}

/** Input teks; otomatis textarea bila nilainya multi-baris atau `multiline`. */
export function TextField({ label, value, onChange, disabled, multiline, mono, placeholder, hint }: {
  label: ReactNode; value: string; onChange: (v: string) => void; disabled?: boolean; multiline?: boolean;
  mono?: boolean; placeholder?: string; hint?: ReactNode;
}) {
  const multi = multiline || value.includes("\n") || value.length > 90;
  return (
    <label className="field">
      <span>{label}</span>
      {multi ? (
        <textarea className={mono ? "mono" : ""} rows={Math.min(14, Math.max(3, value.split("\n").length + 1))}
          value={value} disabled={disabled} placeholder={placeholder} onChange={(e) => onChange(e.target.value)} />
      ) : (
        <input className={mono ? "mono" : ""} value={value} disabled={disabled} placeholder={placeholder}
          onChange={(e) => onChange(e.target.value)} />
      )}
      {hint && <span className="small muted">{hint}</span>}
    </label>
  );
}

/** Daftar nilai sebagai chip; `options` memberi label yang mudah dibaca dan saran pilihan. */
export function Chips({ label, values, onChange, disabled, options, placeholder, restrict, hint }: {
  label: ReactNode; values: string[]; onChange: (v: string[]) => void; disabled?: boolean;
  options?: { value: string; label?: string }[]; placeholder?: string; restrict?: boolean; hint?: ReactNode;
}) {
  const [draft, setDraft] = useState("");
  const listId = useId();
  const known = new Map((options ?? []).map((o) => [o.value, o.label]));
  // Input boleh berupa nilai atau labelnya (mis. "46A" atau "46A Documents Required").
  const resolve = (text: string) => {
    const t = text.trim();
    if (!t) return null;
    const byLabel = (options ?? []).find((o) => `${o.value} ${o.label ?? ""}`.trim().toUpperCase() === t.toUpperCase()
      || (o.label ?? "").toUpperCase() === t.toUpperCase());
    if (byLabel) return byLabel.value;
    if (restrict && !known.has(t) && !known.has(t.toUpperCase())) return null;
    return known.has(t.toUpperCase()) ? t.toUpperCase() : t;
  };
  const add = () => {
    const v = resolve(draft);
    if (v && !values.includes(v)) onChange([...values, v]);
    setDraft("");
  };
  return (
    <div className="field">
      <span>{label}</span>
      <div className={`chips ${disabled ? "disabled" : ""}`}>
        {values.length === 0 && disabled && <span className="muted small">—</span>}
        {values.map((v) => (
          <span key={v} className="chip">
            {known.get(v) ? <><b>{v}</b> <span className="chip-sub">{known.get(v)}</span></> : v}
            {!disabled && <button className="chip-x" aria-label={`hapus ${v}`} onClick={() => onChange(values.filter((x) => x !== v))}>×</button>}
          </span>
        ))}
        {!disabled && (
          <>
            <input className="chip-input" list={options ? listId : undefined} value={draft} placeholder={placeholder ?? "Ketik lalu Enter"}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); add(); } }}
              onBlur={add} />
            {options && (
              <datalist id={listId}>
                {options.filter((o) => !values.includes(o.value)).map((o) => <option key={o.value} value={`${o.value} ${o.label ?? ""}`.trim()} />)}
              </datalist>
            )}
          </>
        )}
      </div>
      {hint && <span className="small muted">{hint}</span>}
    </div>
  );
}

export type FieldSpec = { key: string; label?: string; type?: "text" | "textarea" | "chips" | "bool" | "number"; hint?: string };

/** Form untuk satu entri dengan kolom tetap. Kolom yang tidak didaftarkan tetap disimpan apa adanya. */
export function EntryFields({ value, fields, onChange, disabled }: {
  value: Record<string, any>; fields: FieldSpec[]; onChange: (v: Record<string, any>) => void; disabled?: boolean;
}) {
  const set = (k: string, v: any) => onChange({ ...value, [k]: v });
  return (
    <div className="obj-editor">
      {fields.map((f) => {
        const label = f.label ?? fieldLabel(f.key);
        const v = value[f.key];
        const type = f.type ?? (typeof v === "boolean" ? "bool" : Array.isArray(v) ? "chips" : typeof v === "number" ? "number" : "text");
        if (type === "bool") {
          return <label key={f.key} className="check"><input type="checkbox" checked={!!v} disabled={disabled} onChange={(e) => set(f.key, e.target.checked)} /> {label}</label>;
        }
        if (type === "chips") {
          return <Chips key={f.key} label={label} values={v ?? []} disabled={disabled} onChange={(s) => set(f.key, s)} hint={f.hint} />;
        }
        if (type === "number") {
          return <TextField key={f.key} label={label} value={v === undefined || v === null ? "" : String(v)} disabled={disabled} hint={f.hint}
            onChange={(s) => set(f.key, s === "" ? null : Number.isNaN(Number(s)) ? s : Number(s))} />;
        }
        return <TextField key={f.key} label={label} value={v ?? ""} multiline={type === "textarea"} disabled={disabled} hint={f.hint}
          onChange={(s) => set(f.key, s)} />;
      })}
    </div>
  );
}

export const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

/** Saran nomor versi berikutnya: naikkan segmen angka terakhir sampai belum dipakai. */
export function nextVersion(base: string | null | undefined, taken: string[]) {
  const seed = base || "1";
  const m = seed.match(/^(.*?)(\d+)$/);
  let prefix = m ? m[1] : `${seed}.`;
  let n = m ? Number(m[2]) + 1 : 1;
  if (!m) prefix = `${seed}.`;
  while (taken.includes(`${prefix}${n}`)) n += 1;
  return `${prefix}${n}`;
}
