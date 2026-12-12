import { kb, type KbKind } from "../api";
import { fmtDate } from "../components";
import { Messages, useLoad } from "./common";
import { CATEGORY, docLabel, fieldLabel, historyAction, humanize, MESSAGE_TYPE, plainText, refLabel, targetLabel } from "./labels";

/** Riwayat perubahan satu versi: siapa mengubah apa, dengan nilai sebelum dan sesudah. */
export function History({ kind, version, code }: { kind: KbKind; version: string; code?: string }) {
  const h = useLoad(() => kb.history(kind, version, code), [kind, version, code]);
  if (h.error) return <Messages error={h.error} />;
  if (!h.data) return <p className="muted">Memuat riwayat…</p>;
  // Draft dibuat dengan menyalin versi asal; catatan "unggah" yang menyertainya tidak perlu tampil terpisah.
  const rows = h.data.some((a) => a.action.endsWith(".draft")) ? h.data.filter((a) => !a.action.endsWith(".create")) : h.data;
  if (!rows.length) return <p className="muted">Belum ada riwayat untuk versi {version}.</p>;
  return (
    <table className="table compact">
      <thead><tr><th>Waktu</th><th>Oleh</th><th>Aksi</th><th>Yang diubah</th><th>Sebelum</th><th>Sesudah</th></tr></thead>
      <tbody>
        {rows.map((a) => (
          <tr key={a.id}>
            <td className="small nowrap">{fmtDate(a.at)}</td>
            <td>{a.actor}</td>
            <td className="small">{historyAction(a)}</td>
            <td className="small">{a.action === "kb.edit"
              ? targetLabel(a.detail?.target, a.detail?.before, a.detail?.after)
              : a.detail?.from ? `Dari versi ${a.detail.from}` : `Versi ${version}`}</td>
            <td><Val v={a.detail?.before} /></td>
            <td><Val v={a.detail?.after} /></td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Val({ v }: { v: unknown }) {
  if (v === undefined || v === null) return <span className="muted">—</span>;
  const s = plainText(v);
  return <pre className="val">{s.length > 600 ? s.slice(0, 600) + "…" : s}</pre>;
}

/** Nama yang mudah dibaca untuk kunci perubahan pada diff. */
function diffLabel(group: string, x: any): string {
  if (group === "Aturan pemeriksaan") return `${docLabel(x.document_type)} · ${x.item ?? x.rule_code} (${x.rule_code})`;
  const key: string = x.key ?? "";
  const parts = key.split("/");
  if (group === "Field SWIFT") return `${MESSAGE_TYPE[parts[0]] ?? parts[0]} · field ${parts[1]}`;
  if (group === "Data referensi") return `${CATEGORY[parts[0]]?.label ?? humanize(parts[0])}: ${parts[0] === "doc_title_synonym" ? docLabel(parts[1]) : parts.slice(1).join("/")}`;
  if (group === "Pasal") return refLabel(key.split("#")[0]);
  return targetLabel(`extraction:${key}`);
}

/** Perbandingan dua versi, per nilai. */
export function DiffView({ diff }: { diff: any }) {
  const groups: [string, any][] = ([
    ["Aturan pemeriksaan", diff.rules], ["Field SWIFT", diff.tags], ["Istilah & kata kunci", diff.extraction],
    ["Data referensi", diff.entries], ["Pasal", diff.chunks],
  ] as [string, any][]).filter(([, g]) => g);
  const total = groups.reduce((n, [, g]) => n + g.added.length + g.removed.length + g.changed.length, 0);
  if (!total) return <p className="muted">Belum ada perubahan dibanding versi asalnya.</p>;
  return (
    <div>
      {groups.map(([title, g]) => (g.added.length + g.removed.length + g.changed.length) > 0 && (
        <div key={title} className="diff-group">
          <h4>{title}</h4>
          {g.added.map((x: any) => <div key={`a${JSON.stringify(x)}`} className="diff-line add">+ Ditambah: {diffLabel(title, x)}</div>)}
          {g.removed.map((x: any) => <div key={`r${JSON.stringify(x)}`} className="diff-line del">− Dihapus: {diffLabel(title, x)}</div>)}
          {g.changed.map((x: any) => (
            <details key={`c${JSON.stringify(x.key ?? x.rule_code)}`} className="diff-line chg">
              <summary>~ Diubah: {diffLabel(title, x)}</summary>
              {Object.entries<any>(x.changes ?? {}).map(([f, c]) => (
                <div key={f} className="diff-field">
                  {f !== "value" && <div className="small muted">{fieldLabel(f)}</div>}
                  <div className="grid2">
                    <div><div className="small muted">Sebelum</div><pre className="val del">{plainText(c.old)}</pre></div>
                    <div><div className="small muted">Sesudah</div><pre className="val add">{plainText(c.new)}</pre></div>
                  </div>
                </div>
              ))}
            </details>
          ))}
        </div>
      ))}
    </div>
  );
}
