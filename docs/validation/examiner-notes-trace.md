# Penelusuran catatan examiner ke poin cek

Bukti success criteria U13: setiap discrepancy Invoice, B/L, dan CoO di catatan pemeriksaan
examiner untuk sampel 01–10 dipetakan ke poin cek (`item_id`) di JSON requirement Tahap 2.

Dokumen ini ikut di-commit, jadi isinya hanya nomor sampel, kategori discrepancy dalam kata-kata
umum, kode dokumen, kunci instance, dan ID poin cek. Nama pihak, nomor LC, nominal, tanggal, dan
kutipan catatan sengaja tidak dicantumkan.

`tests/integration/test_examiner_notes_trace.py` membaca tabel di bawah dan memastikan setiap
`item_id` ada di instance dengan kunci dan kode dokumen yang sama pada output sampel tersebut
(alur gabungan, rule set 2026.1). Test dilewati jika `documents/` tidak ada.

## Sumber catatan

- Sampel 01 dan 03: catatan berupa gambar di dalam `.docx`, dibaca manual. Status comply, tanpa
  discrepancy dokumen.
- Sampel 02: file catatan kosong.
- Sampel 06: status clean, tanpa discrepancy.
- Sampel 09: tidak ada file catatan examiner.
- Sampel 04, 05, 07, 08, 10: catatan teks, dirinci di bawah.

## Format tabel

Satu baris per discrepancy per dokumen. Kolom:

- `sampel`: nomor sampel dua digit.
- `kategori`: jenis discrepancy dalam kata-kata umum.
- `kode_dokumen`: `document_type` instance (`INVOICE`, `BILL_OF_LADING`, `CERTIFICATE_OF_ORIGIN`).
- `instance`: kunci instance, `<kode dokumen>:<id klausul 46A>`.
- `item_id`: satu atau lebih ID poin cek, dipisah koma.
- `cakupan`: `langsung` jika teks aturan poin cek itu memang membahas jenis discrepancy ini;
  `parsial` jika hanya sebagian (penjelasan di bagian Celah).

## Penelusuran

| sampel | kategori | kode_dokumen | instance | item_id | cakupan |
|---|---|---|---|---|---|
| 04 | jumlah salinan non-negotiable B/L yang diserahkan kurang dari yang diminta | BILL_OF_LADING | BILL_OF_LADING:v0:46A:2 | BL-ORIGINALS | parsial |
| 04 | harga satuan pada invoice tidak konsisten | INVOICE | INVOICE:v0:46A:1 | INV-UNIT-PRICE, INV-VALUE | langsung |
| 07 | CoO bentuk khusus (form D) tidak diserahkan (46A item 7) | CERTIFICATE_OF_ORIGIN | CERTIFICATE_OF_ORIGIN:v0:46A:7 | COO-TITLE | langsung |
| 07 | nilai penarikan melebihi nilai LC (overdrawn) | INVOICE | INVOICE:v0:46A:1 | INV-QUANTITY-TOLERANCE, INV-ABOUT-TOLERANCE | parsial |
| 07 | kuantitas pengapalan melebihi LC (overshipment) | INVOICE | INVOICE:v0:46A:1 | INV-QUANTITY-TOLERANCE, INV-GOODS-SHIPPED, INV-TOTAL-QUANTITY | langsung |
| 07 | ejaan nama barang pada invoice berbeda dari 45A | INVOICE | INVOICE:v0:46A:1 | INV-GOODS-DESCRIPTION | langsung |
| 07 | invoice tidak mencantumkan data harga yang disebut di 45A | INVOICE | INVOICE:v0:46A:1 | INV-UNIT-PRICE, INV-GOODS-DESCRIPTION | langsung |
| 08 | invoice mencantumkan potongan (deduction) | INVOICE | INVOICE:v0:46A:1 | INV-DISCOUNT | langsung |
| 08 | nomor dan tanggal B/L yang dikutip di invoice tidak sesuai dengan B/L | INVOICE | INVOICE:v0:46A:1 | INV-GOODS-ADDITIONAL-DATA | parsial |

Jumlah: 9 discrepancy dalam scope (6 langsung, 3 parsial), tersebar di sampel 04, 07, dan 08.
Selain itu ada 1 permintaan di bagian catatan (sampel 08) yang tidak tercakup sama sekali; lihat
Celah nomor 4.

## Di luar scope

Dokumen atau hal berikut tidak termasuk rule set Invoice, B/L, dan CoO, sehingga tidak
dipetakan:

- Draft/BOE: endorsement draft tidak ada (05); jumlah dalam huruf pada draft tertulis ganda (08).
- Health certificate: kurang satu salinan (05).
- Certificate of analysis: pernyataan sertifikasi yang diminta tidak dicantumkan (07); ejaan nama
  barang berbeda dari 45A (07).
- Sertifikat kesehatan/sanitasi lain (sanitary, pesticide, contaminant, additive): diterbitkan dua
  bahasa, tidak sesuai syarat LC (10).
- Fasilitas kredit (bank line) kedaluwarsa (01, 04): bukan discrepancy dokumen.
- Catatan prosedural umum di setiap catatan (batas jam revisi, kewajiban endorsement, tanggal
  presentasi dan expiry sebagai pengingat): bukan discrepancy.

## Celah

Tidak ada poin cek yang dikarang untuk menutup celah di bawah. Celah ini perlu dibahas dengan trade
ops untuk rule set berikutnya.

1. **Jumlah salinan B/L (04).** Rule set tidak punya poin cek untuk jumlah salinan non-negotiable.
   `BL-ORIGINALS` hanya membahas jumlah original. Jumlah salinan yang diminta tetap tersedia di
   `jumlah_dokumen.copies` pada instance B/L, tetapi bukan poin cek.
2. **Overdrawn (07).** Tidak ada poin cek khusus yang membandingkan nilai invoice dengan batas
   32B ditambah toleransi 39A. Larangan melebihi nilai LC hanya muncul di teks aturan
   `INV-QUANTITY-TOLERANCE`, dan toleransi "about" di `INV-ABOUT-TOLERANCE`.
3. **Data invoice yang bertentangan dengan dokumen transport (08).** Tidak ada poin cek umum
   konsistensi data antar dokumen untuk invoice. Yang ada hanya untuk kuantitas
   (`INV-TOTAL-QUANTITY`). `INV-GOODS-ADDITIONAL-DATA` hanya membahas data tambahan yang mengubah
   makna isi LC.
4. **B/L full set diminta dilampirkan (08, bagian catatan).** B/L di LC ini berjenis charter party,
   yang tidak didukung rule set 2026.1 (klausulnya berstatus `tidak_didukung`, tanpa instance B/L).
   Tidak ada poin cek yang mencakupnya.
