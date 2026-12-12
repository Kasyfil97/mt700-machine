import { DOC_LABEL } from "../api";

/** Label yang dibaca analis trade finance; nama field sistem tidak pernah tampil di UI. */

export const STATUS_TEXT: Record<string, string> = {
  draft: "Draft",
  approved: "Disetujui",
  retired: "Tidak dipakai lagi",
};

export const docLabel = (code: string) => DOC_LABEL[code] ?? humanize(code);

/** "judul_dokumen" → "Judul dokumen". */
export function humanize(code: string) {
  const s = code.replace(/_/g, " ").toLowerCase();
  return s.charAt(0).toUpperCase() + s.slice(1);
}

/** Jenis pemeriksaan (dipakai mesin validasi; analis hanya memilih dari daftar ini). */
export const CHECK_TYPE: Record<string, string> = {
  biaya_tambahan: "Biaya tambahan",
  clean: "Clean (tanpa catatan cacat)",
  consignee: "Consignee",
  delivery_agent: "Delivery agent",
  deskripsi_barang: "Deskripsi barang",
  freight: "Freight",
  harga_satuan: "Harga satuan",
  judul_dokumen: "Judul dokumen",
  jumlah_original: "Jumlah original",
  konsistensi_antar_dokumen: "Konsistensi antar dokumen",
  koreksi: "Koreksi / perubahan",
  mata_uang: "Mata uang",
  nilai: "Nilai / jumlah",
  notify_party: "Notify party",
  on_board: "On board notation",
  pelabuhan: "Pelabuhan",
  pelepasan_barang: "Pelepasan barang",
  penerbit: "Penerbit dokumen",
  pihak: "Pihak (beneficiary / applicant)",
  potongan: "Potongan",
  referensi: "Nomor referensi (LC, invoice)",
  tanda_tangan: "Tanda tangan",
  tanggal: "Tanggal",
  tanggal_pengiriman: "Tanggal pengiriman",
  toleransi: "Toleransi",
  trade_term: "Trade term (Incoterms)",
  transhipment_partial: "Transhipment / partial shipment",
};
export const checkTypeLabel = (c: string) => CHECK_TYPE[c] ?? humanize(c);

export const MESSAGE_TYPE: Record<string, string> = {
  MT700: "MT700 · LC",
  MT701: "MT701 · Lanjutan LC",
  MT707: "MT707 · Amandemen",
  MT708: "MT708 · Lanjutan amandemen",
};

/** Label kolom untuk isi rule, master data, dan istilah dokumen. */
export const FIELD: Record<string, string> = {
  item: "Nama pemeriksaan",
  check_type: "Jenis pemeriksaan",
  mandatory: "Wajib",
  source_tags: "Field LC acuan",
  rule_text: "Ketentuan",
  tidak_disebut: "Ketentuan standar",
  disebut: "Ketentuan jika LC mengatur khusus",
  reject_condition: "Kondisi discrepancy",
  citation: "Rujukan UCP / ISBP",
  condition: "Berlaku jika",
  disebut_khusus_patterns: "Kata kunci aturan khusus",
  disusun_manual: "Perlu konfirmasi trade ops",
  aliases: "Penulisan lain",
  variants: "Variasi penulisan",
  titles: "Judul yang diterima",
  country: "Kode negara",
  base: "Satuan dasar",
  factor: "Faktor konversi",
  phrase: "Frasa di LC",
  description: "Catatan / contoh",
  from: "Tulisan di dokumen",
  to: "Dibaca sebagai",
  name: "Nama",
  supported: "Diperiksa sistem",
  article_ref: "Nomor pasal",
  heading: "Judul pasal",
  text: "Teks pasal",
  value: "Nama field",
};
export const fieldLabel = (k: string) => FIELD[k] ?? humanize(k);

/** "UCP600-18" → "UCP 600 art. 18", "ISBP745-C1" → "ISBP 745 ¶C1". */
export function refLabel(ref: string) {
  const m = ref.match(/^(UCP|ISBP)(\d+)-(.+)$/);
  if (!m) return ref;
  return m[1] === "UCP" ? `UCP ${m[2]} art. ${m[3]}` : `ISBP ${m[2]} ¶${m[3]}`;
}

/** Tampilkan nilai apa pun sebagai teks biasa (tanpa JSON): objek → "Label: nilai" per baris. */
export function plainText(v: unknown): string {
  if (v === null || v === undefined || v === "") return "—";
  if (typeof v === "boolean") return v ? "Ya" : "Tidak";
  if (Array.isArray(v)) return v.map((x) => (typeof x === "object" ? plainText(x) : String(x))).join(", ");
  if (typeof v === "object") {
    return Object.entries(v as Record<string, unknown>)
      .filter(([k]) => !HIDDEN_KEYS.includes(k))
      .map(([k, x]) => `${fieldLabel(k)}: ${plainText(x)}`).join("\n");
  }
  return String(v);
}

/** Kunci teknis yang tidak ditampilkan ke analis. */
export const HIDDEN_KEYS = ["id", "regex", "path", "ruleset", "source_row", "ordinal", "embed_model", "embedded", "sha256"];

/** Kategori master data. */
export const CATEGORY: Record<string, { label: string; help: string; keyLabel: string }> = {
  port_alias: { label: "Pelabuhan", help: "Nama lain pelabuhan yang dianggap sama, misalnya TG PRIOK = TANJUNG PRIOK.", keyLabel: "Nama baku pelabuhan" },
  country_alias: { label: "Negara", help: "Nama lain negara yang dianggap sama, misalnya PRC = CHINA.", keyLabel: "Kode negara" },
  company_suffix: { label: "Badan usaha", help: "Variasi penulisan bentuk badan usaha, misalnya CO LTD = COMPANY LIMITED.", keyLabel: "Bentuk baku" },
  unit: { label: "Satuan", help: "Penulisan lain satuan dan konversinya ke satuan dasar, misalnya KGS = KG.", keyLabel: "Satuan" },
  doc_title_synonym: { label: "Judul dokumen", help: "Judul yang diterima untuk setiap jenis dokumen.", keyLabel: "Jenis dokumen" },
};

/** Ringkasan aksi riwayat. */
export function historyAction(a: { action: string; detail?: any }) {
  if (a.action === "kb.edit") {
    const op = a.detail?.op;
    return op === "add" ? "Menambah" : op === "delete" ? "Menghapus" : "Mengubah";
  }
  const map: Record<string, string> = {
    draft: "Membuat draft", approve: "Menyetujui", activate: "Mengaktifkan",
    delete: "Membuang draft", create: "Mengunggah versi", reembed: "Memperbarui indeks pencarian",
  };
  const verb = a.action.split(".").pop() ?? "";
  return map[verb] ?? humanize(verb);
}

/** Objek yang diubah pada riwayat/diff, dalam bahasa analis. */
export function targetLabel(target: string | undefined, before?: any, after?: any): string {
  if (!target) return "";
  const [kind, rest = ""] = target.split(/:(.*)/s);
  const parts = rest.split("/");
  switch (kind) {
    case "rule": return `Pemeriksaan ${parts[parts.length - 1]}`;
    case "tag": return `Field SWIFT ${parts[0]} ${parts[1] ?? ""}`;
    case "master": return `${CATEGORY[parts[0]]?.label ?? humanize(parts[0])}: ${parts.slice(1).join("/")}`;
    case "chunk": {
      const ref = after?.article_ref ?? before?.article_ref;
      return ref ? `Pasal ${refLabel(ref)}` : "Pasal";
    }
    case "extraction": return `${EXTRACTION_SECTION[`${parts[0]}/${parts[1]}`]?.title ?? "Istilah dokumen"}${parts[2] ? `: ${parts[2]}` : ""}`;
    default: return "Isi knowledge";
  }
}

/** Bagian "Istilah & kata kunci" yang boleh dikelola analis (sisanya diatur tim teknis). */
export const EXTRACTION_SECTION: Record<string, { title: string; help: string }> = {
  "synonyms/synonyms": {
    title: "Judul dokumen yang diterima",
    help: "Judul yang membuat sebuah dokumen dikenali sebagai jenis tertentu, misalnya TAX INVOICE dikenali sebagai Commercial Invoice.",
  },
  "patterns/disebut_khusus": {
    title: "Kata kunci aturan khusus",
    help: "Jika frasa ini muncul di syarat LC (46A/47A), pemeriksaan memakai \"Ketentuan jika LC mengatur khusus\".",
  },
  "normalization/replacements": {
    title: "Penyeragaman penulisan",
    help: "Penulisan yang diseragamkan sebelum dokumen dibandingkan, misalnya B / L dibaca sebagai B/L.",
  },
  "documents/document_types": {
    title: "Jenis dokumen",
    help: "Jenis dokumen yang dikenal sistem dan apakah sudah diperiksa otomatis.",
  },
};
