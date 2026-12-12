---
title: "feat: Service FastAPI untuk LC efektif dan JSON requirement per dokumen"
type: feat
date: 2026-12-01
origin: docs/brainstorms/2026-12-01-lc-requirement-builder-service-requirements.md
---

# feat: Service FastAPI untuk LC efektif dan JSON requirement per dokumen

## Summary

Service FastAPI tanpa state ini dibangun dari nol dalam empat lapis.

1. **Ingest PDF dan Tahap 1.** Lapis ini mengamankan dan mengekstrak PDF Copy SWIFT dengan pdfplumber, mem-parse field MT700/MT701, memecah klausul, lalu menerapkan MT707 menjadi kandidat LC efektif.
2. **Kontrak LC efektif.** Kontrak berversi dan bertanda tangan ini menjadi serah terima antara Tahap 1 dan Tahap 2.
3. **Tahap 2.** Lapis ini memetakan klausul ke dokumen secara rule-first dengan LLM sebagai fallback, lalu menyusun JSON requirement per instance dokumen dari knowledge base YAML.
4. **API.** Lapis ini menyediakan endpoint dengan autentikasi Entra ID, batas upload, dan jejak audit.

Knowledge base awal untuk Invoice, B/L, dan CoO disusun dari spreadsheet Mapping Rules BRI.

---

## Problem Frame

Desain validasi dokumen LC membutuhkan daftar syarat per dokumen yang konsisten dan bisa diaudit sebelum Tahap 3–6 dibangun (see origin: docs/brainstorms/2026-12-01-lc-requirement-builder-service-requirements.md). Repo saat ini hanya berisi helper LLM `bedrock_session.py` dan dokumen desain, sehingga semua komponen service dibangun baru.

Riset pada kesepuluh sampel menunjukkan bahwa input PDF tidak bisa dianggap sederhana. Library PDF yang umum menghilangkan spasi antarkata di separuh sampel, penandaan butir 46A/47A berbeda antar-bank penerbit, dan isi field sering berlanjut ke MT701 atau dipindah ke 47A.

---

## Requirements

Plan ini memenuhi seluruh requirement origin, R1–R42. Pemetaan per kelompok:

| Kelompok origin | Requirement | Unit |
|---|---|---|
| Input dan parsing PDF | R1–R7 | U4, U5, U12 |
| Pemecahan klausul | R18 (dipindah ke Tahap 1, lihat KTD) | U6 |
| LC efektif dan amandemen | R8–R16 | U5, U7, U8 |
| Pemetaan dokumen dan LLM | R19–R23 | U9, U10 |
| JSON requirement | R17, R24–R31 | U11 |
| Knowledge base YAML | R32–R35 | U2, U3 |
| API, keamanan, audit | R36–R42 | U8, U9, U12 |

Satu deviasi disengaja dari origin: kunci instance dokumen (R24) adalah kode dokumen ditambah ID klausul asal (misalnya `v0:46A:3`), bukan indeks klausul. Alasannya ada di Key Technical Decisions.

Plan ini menambah requirement turunan dari analisis alur:

- R43. Setiap request bersifat mandiri. Request Tahap 1 dan gabungan membawa tepat satu MT700 beserta semua MT707-nya, dan service tidak menyimpan snapshot di antara request.
- R44. Field 23 (Issuing Bank's Reference) setiap MT707 dalam satu request harus sama dengan field 20 MT700, begitu juga 31C jika ada. Jika tidak, seluruh request ditolak. Field 20/21 MT707 adalah referensi pesan, bukan nomor LC.
- R45. Satu request memakai satu snapshot knowledge base untuk kedua tahap, dan versinya dicatat di output.
- R46. Jumlah amandemen pending dibatasi oleh konfigurasi. Melewati batas berarti request ditolak dengan alasan yang jelas.
- R47. Pada alur gabungan, jika Tahap 1 berhasil tetapi Tahap 2 gagal, respons tetap memuat hasil Tahap 1 beserta keterangan kegagalan Tahap 2.

Contoh acceptance origin AE1–AE14 dibawa sebagai skenario test di unit terkait.

---

## Key Technical Decisions

- **Service tanpa state.** Snapshot versi LC hanya ada di dalam respons. Pemanggil mengirim ulang MT700 dan semua MT707 di setiap request. Konsekuensinya, R42 tentang penyimpanan snapshot cukup dipenuhi dengan "tidak ada penyimpanan" ditambah larangan menulis isi LC ke log. Pilihan ini sesuai dengan keputusan tanpa DB dan menghindari masalah retensi data nasabah.
- **Klausul dipecah di Tahap 1 dengan ID berbasis asal.** ID klausul mengikuti sumbernya (misalnya `v0:46A:3` atau `am2:46B:add1`), sehingga rujukan "47A klausul N" tetap stabil. Kunci instance dokumen (origin R24) memakai ID ini, bukan indeks, karena indeks bergeser ketika amandemen menambah atau menghapus klausul. Kunci hanya dijamin sama di semua kandidat untuk klausul yang tidak disentuh amandemen. Klausul 46A yang berasal dari amandemen membawa tautan `menggantikan` ke klausul yang dihapus atau diganti dengan kode dokumen yang sama. Tahap 2 hanya membaca daftar klausul dan tidak memecah ulang.
- **Kontrak LC efektif berversi dan ditandatangani HMAC.** Tahap 1 menandatangani output-nya dengan kunci yang punya ID (`kid`). Tahap 2 memverifikasinya terhadap kunci saat ini atau kunci sebelumnya selama masa rotasi. Input dengan `koreksi_manual` hanya diterima sebagai koreksi jika HMAC asli cocok setelah semua field yang dikoreksi dikembalikan ke nilai semulanya, sehingga edit lain yang tidak bertanda tetap terdeteksi. Selain itu, input ditandai belum terverifikasi. Ini satu-satunya cara andal untuk membedakan output parser dari JSON yang diedit (origin R38).
- **pdfplumber untuk ekstraksi, pypdf hanya sebagai gerbang keamanan.** pdfplumber dengan `x_tolerance` 1.5 menjaga spasi dan baris di kesepuluh sampel, sedangkan pypdf menghilangkan spasi di sampel 01, 03, 07, 09, dan 10. PyMuPDF tidak dipakai karena berlisensi AGPL. Versi minimum di-pin karena ada CVE: pdfminer.six ≥ 20260107 dan pypdf ≥ 6.21.2.
- **Gerbang dan ekstraksi PDF berjalan di worker satu-proses per tugas, dengan timeout dan batas memori.** `ProcessPoolExecutor` tidak bisa membatalkan satu tugas, dan mendaur ulang pool akan menggagalkan ekstraksi request lain. Dengan worker per tugas, hanya worker yang timeout yang dimatikan dan diganti (origin R7).
- **Batas upload ditegakkan dengan middleware ASGI sendiri.** FastAPI 0.138.2 yang terpasang belum menegakkan `max_body_size`. Middleware menghitung byte yang di-stream, termasuk batas jumlah file dan total ukuran.
- **YAML dibaca dengan ruamel.yaml (YAML 1.2, safe, menolak key ganda), lalu divalidasi dengan model pydantic v2 yang frozen dan strict.** PyYAML diam-diam menimpa key ganda dan mengubah `1.10` menjadi float.
- **Knowledge base dimuat sebagai snapshot immutable dengan swap atomik.** Reload dipicu lewat endpoint admin dengan peran khusus. Rule set dan knowledge ekstraksi divalidasi bersama dan di-swap sebagai satu pasangan. Jika salah satunya gagal, pasangan lama tetap aktif.
- **LLM memakai salinan `BedrockSession` di dalam paket, di balik antarmuka classifier.** `bedrock_session.py` di root repo tercantum di `.gitignore`, sehingga tidak ada di clone, CI, maupun deploy. Bagian yang dibutuhkan (federasi, refresh, invoke, pembersih `<reasoning>`) disalin ke paket, ditambah timeout client, lock refresh, dan inisialisasi lazy. Jawaban LLM divalidasi terhadap enum dan blok `<reasoning>` dibuang. Satu panggilan per teks klausul unik dipakai bersama oleh semua kandidat. Test memakai fake classifier. Teks klausul dikirim apa adanya tanpa masking, sesuai keputusan pengguna saat review dokumen.
- **Autentikasi dengan JWT Entra ID (client credentials) dan app role per alur.** Bank sudah memakai Entra ID di `bedrock_session.py`. Ada flag konfigurasi untuk mematikan autentikasi di pengembangan lokal, dan flag ini wajib mati di lingkungan lain.
- **Error memakai format problem+json (RFC 9457).** Kesalahan struktural ditolak dengan 4xx. Masalah semantik dan LLM yang tidak tersedia tetap 200 dengan flag (lihat tabel di High-Level Technical Design).
- **Golden test membaca sampel asli dari `documents/` dan dilewati jika folder itu tidak ada.** Output dibandingkan dengan file JSON di `tests/golden/samples/` yang di-gitignore, memakai helper pytest biasa tanpa framework snapshot, karena syrupy secara default menulis ke folder yang ikut di-commit. Hanya fixture sintetis yang di-commit, sehingga data nasabah asli tidak masuk ke repo.

---

## High-Level Technical Design

### Alur request gabungan

```mermaid
flowchart TB
  A[Request: PDF MT700 + MT707, status amandemen] --> B[Auth + batas upload]
  B --> C[Ambil snapshot KB]
  C --> D[Gerbang PDF: magic byte + pypdf di worker]
  D --> E[Ekstraksi pdfplumber di worker terisolasi]
  E --> F[Buang header/footer, pecah per pesan SWIFT]
  F --> G[Parse field + gabung MT700/MT701 + model pihak kanonik]
  G --> H[Pecah klausul 45A/46A/47A, ID berbasis asal]
  H --> I[Mesin amandemen: operasi MT707, kandidat kumulatif]
  I --> J[Tautan 47A ke tag + sanity check]
  J --> K[Kontrak LC efektif + HMAC]
  K --> L[Pilih rule set dari 31C/40E]
  L --> M[Pemetaan klausul: sinonim judul, pola 47A, LLM fallback]
  M --> N[Builder requirement per instance dokumen per kandidat]
  N --> O[Cek kelengkapan + status level atas]
  O --> P[Respons + cap audit]
```

### Model kandidat amandemen

Amandemen diproses menurut urutan 26E. Amandemen accepted selalu diterapkan, rejected selalu dilewati, dan pending membentuk prefix kumulatif.

```mermaid
flowchart TB
  V0[v0: MT700+MT701] --> S{Amandemen berikutnya menurut 26E}
  S -->|accepted| AP[Terapkan ke semua kandidat]
  S -->|rejected| SK[Lewati, catat]
  S -->|pending| PD[Kandidat baru = kandidat terakhir + amandemen ini]
  AP --> S
  SK --> S
  PD --> S
  S -->|habis| OUT[k+1 kandidat]
```

Arahan, bukan spesifikasi kode: kandidat ke-i berisi semua amandemen accepted ditambah i amandemen pending pertama. Amandemen accepted yang muncul setelah amandemen pending atau rejected tetap diterapkan, tetapi kandidat diberi flag (origin R13). Jika sebuah operasi tidak menemukan targetnya, kandidat diberi flag (origin R14), bukan error. Amandemen 23S `CANCEL` menghasilkan kandidat berstatus `dibatalkan`. Tahap 2 tidak membuat JSON dokumen untuk kandidat ini, hanya penanda.

### Isi kontrak LC efektif

Kontrak ini adalah arahan isi, bukan skema final:

- versi skema, identitas LC (20, 31C, 40E), dan hash input
- daftar kandidat, masing-masing berisi:
  - ID kandidat, amandemen yang diterapkan/pending/dilewati, dan status (aktif atau dibatalkan)
  - field ternormalisasi dengan provenance (`v0`, `amN`, `47A:<clause-id>`, `koreksi_manual`)
  - daftar klausul 45A/46A/47A dengan ID berbasis asal
  - tautan 47A → tag, flag review, dan peringatan sanity
- cap versi Tahap 1 (parser, knowledge ekstraksi)
- tanda tangan HMAC

### Kapan ditolak dan kapan diberi flag

| Kondisi | Respons |
|---|---|
| PDF bukan PDF, terenkripsi, berisi JavaScript/OpenAction, melebihi batas ukuran/halaman/jumlah file | 4xx (413 atau 422), seluruh request |
| PDF tanpa teks yang bisa diekstrak (hasil scan) | 422 dengan kode `pdf_tanpa_text_layer` |
| Tidak ada MT700, lebih dari satu MT700, atau field 23 MT707 tidak sama dengan field 20 MT700 | 422, seluruh request |
| Status dikirim untuk nomor amandemen yang PDF-nya tidak ada | 422 |
| Salah satu MT707 gagal diparse | 422, seluruh request |
| Jumlah amandemen pending melewati batas | 422 |
| Input Tahap 2 tidak lolos skema | 422 |
| Input Tahap 2 yang HMAC-nya gagal dan tidak lolos verifikasi koreksi | 200 dengan flag `belum_terverifikasi` dan status level atas "belum lengkap" |
| Tidak ada rule set untuk 31C/40E | 422 (Tahap 2), tanpa fallback diam-diam ke versi terbaru |
| Timeout parsing | 504 |
| Masalah semantik (origin R13, R14, R16), klausul ambigu, LLM tidak tersedia atau lewat batas waktu | 200 dengan flag `perlu_review` dan status level atas "belum lengkap" |
| Gabungan: Tahap 1 sukses, Tahap 2 gagal | 200 dengan hasil Tahap 1 dan bagian `stage2_error` |

---

## Output Structure

```text
pyproject.toml
lc_service/
  main.py                 # app factory, lifespan (muat KB), router
  config.py
  errors.py               # problem+json
  audit.py
  api/                    # stage1.py, stage2.py, combined.py, admin.py, deps.py
  security/               # auth.py (Entra JWT), limits.py (middleware batas upload)
  kb/                     # models.py, loader.py, registry.py
  pdf/                    # gate.py, extract.py, layout.py, worker.py
  swift/                  # messages.py, fields.py, normalize.py, parties.py
  clauses/                # segment.py
  amend/                  # operations.py, engine.py, crossref.py, sanity.py
  contract/               # effective_lc.py, signing.py
  llm/                    # classifier.py, bedrock.py, bedrock_session.py, fake.py
  mapping/                # documents.py, additional_conditions.py
  requirements/           # ruleset.py, builder.py, completeness.py
knowledge_base/
  rulesets/2026.1/        # manifest.yaml, invoice.yaml, bill_of_lading.yaml, certificate_of_origin.yaml
  extraction/             # manifest.yaml, documents.yaml, synonyms.yaml, patterns.yaml, normalization.yaml, prompts.yaml
scripts/
  draft_mapping_from_xlsx.py
tests/
  conftest.py
  fixtures/synthetic/     # teks MT700/MT707 sintetis, YAML KB kecil
  golden/                 # JSON hasil yang diharapkan
  unit/ ... integration/ ...
```

Struktur ini menunjukkan bentuk yang diharapkan. Implementer boleh menyesuaikannya, dan daftar **Files** di setiap unit tetap menjadi acuan utama.

---

## Implementation Units

### Fase A — Fondasi

### U1. Kerangka proyek dan error handling

**Goal:** Menyiapkan paket Python, dependensi yang di-pin, konfigurasi, app factory, dan format error problem+json.

**Requirements:** Pendukung R36–R42.

**Dependencies:** —

**Files:**
- `pyproject.toml`
- `lc_service/main.py`, `lc_service/config.py`, `lc_service/errors.py`
- `.gitignore` (sudah memuat `documents/`, `.env`, `bedrock_session.py`; tambah cache Python, `tests/golden/samples/`, dan `tests/**/__snapshots__/` sebagai pengaman)
- `tests/conftest.py`, `tests/unit/test_errors.py`

**Approach:**
- Dependensi: fastapi, uvicorn, pydantic v2, pdfplumber ≥ 0.11.11, pdfminer.six ≥ 20260107, pypdf ≥ 6.21.2, ruamel.yaml, PyJWT[crypto], boto3, requests, python-dotenv, python-multipart, openpyxl (hanya untuk skrip). Dependensi dev: pytest dan httpx.
- Konfigurasi dibaca dari environment, termasuk batas upload, batas pending, timeout, kunci HMAC, tenant/audience Entra, dan flag mematikan autentikasi.
- Handler error memetakan validasi, `HTTPException`, dan error domain ke problem+json dengan `code` dan `trace_id`. Isi LC tidak pernah ikut di pesan error.

**Patterns to follow:** `bedrock_session.py` untuk pola pembacaan `.env` dengan python-dotenv.

**Test scenarios:**
- Error domain menghasilkan body problem+json dengan `type`, `title`, `status`, `code`, dan `trace_id`.
- Error validasi request menghasilkan 422 problem+json tanpa menggemakan isi input.
- Aplikasi gagal start jika flag pematian autentikasi aktif di environment non-lokal.

**Verification:** Aplikasi bisa start lokal dan endpoint health merespons.

### U2. Model, loader, dan registry knowledge base

**Goal:** Memuat rule set dan knowledge ekstraksi dari YAML, memvalidasinya, dan menyediakan snapshot immutable dengan reload atomik.

**Requirements:** R17, R32, R34, R35, R45.

**Dependencies:** U1

**Files:**
- `lc_service/kb/models.py`, `lc_service/kb/loader.py`, `lc_service/kb/registry.py`
- `tests/unit/kb/test_loader.py`, `tests/unit/kb/test_registry.py`
- `tests/fixtures/synthetic/kb/` (KB kecil yang valid dan yang rusak)

**Approach:**
- Model rule set: manifest (versi berupa string, berlaku dari–sampai, status, penyetuju, 40E yang dicakup) dan entri per dokumen. Setiap entri memuat item, tag sumber, wajib/kondisi, jenis cek, teks aturan untuk kasus "disebut" dan "tidak disebut", kondisi tolak, sitasi, rujukan baris spreadsheet, dan penanda `disusun_manual`.
- Model knowledge ekstraksi: jenis dokumen (termasuk kode charter party B/L yang tidak didukung), sinonim judul, pola kata kunci (rujukan 47A, "disebut khusus", semua dokumen), normalisasi, dan template prompt.
- Loader memakai ruamel.yaml dalam mode safe dan menolak key ganda. Validasi memakai pydantic dengan `extra="forbid"`, frozen, dan strict, ditambah validator silang untuk keunikan ID dan referensi tag.
- Registry menyimpan satu referensi ke pasangan snapshot (semua versi rule set yang aktif ditambah satu versi knowledge ekstraksi). Reload membangun pasangan baru di samping, lalu menukarnya. Jika gagal, pasangan lama dipertahankan. Setiap snapshot membawa hash konten.
- Pemilihan rule set: versi berstatus approved atau draft yang rentang tanggalnya mencakup 31C dan mencakup 40E. Versi approved diutamakan jika keduanya cocok. Status versi yang dipilih tercatat di cap output. Jika tidak ada yang cocok, hasilnya error yang jelas.

**Test scenarios:**
- YAML valid termuat, dan versi serta hash tercatat di snapshot.
- YAML dengan key ganda ditolak dengan pesan yang menyebut lokasinya.
- Field tak dikenal di YAML ditolak (`extra="forbid"`).
- Versi `1.10` tetap string `"1.10"`, tidak menjadi float.
- Reload dengan rule set rusak gagal, snapshot lama tetap aktif, dan error dilaporkan.
- Request yang mulai sebelum reload tetap memegang snapshot lama setelah swap.
- 31C di dalam rentang memilih versi yang benar. 31C di luar semua rentang menghasilkan error pemilihan.
- Versi draft bisa dipilih, dan statusnya tercatat di snapshot.

**Verification:** Snapshot bisa dimuat ulang tanpa restart, dan versi yang dipakai bisa dilacak.

### U3. Isi awal knowledge base dari spreadsheet

**Goal:** Menyusun YAML awal untuk Invoice, B/L, dan CoO, ditambah sinonim, pola, normalisasi, dan prompt.

**Requirements:** R19, R21, R22, R26, R32, R33.

**Dependencies:** U2

**Files:**
- `scripts/draft_mapping_from_xlsx.py`
- `knowledge_base/rulesets/2026.1/manifest.yaml`, `invoice.yaml`, `bill_of_lading.yaml`, `certificate_of_origin.yaml`
- `knowledge_base/extraction/manifest.yaml`, `documents.yaml`, `synonyms.yaml`, `patterns.yaml`, `normalization.yaml`, `prompts.yaml`
- `tests/unit/kb/test_knowledge_base_content.py`

**Approach:**
- Skrip membaca sheet "Rules", "Invoice", "Bill of Lading", dan "Certificate of Origin" dari spreadsheet di `documents/`, lalu menulis draf YAML beserta rujukan baris sumbernya. Hasilnya dikurasi manual. Skrip tetap di repo supaya draf bisa dibuat ulang.
- Manifest rule set 2026.1 berlaku tanpa batas bawah tanggal, karena semua LC yang sudah beredar (31C sampel: 2026-07-20 s.d. 2026-09-17) terbit sebelum rule set ini dibuat. Manifest mencakup 40E "UCP LATEST VERSION" dan "UCPURR LATEST VERSION".
- Sitasi pasal dan tag untuk baris yang kolom "Field in LC"-nya kosong diisi sebagai draf dengan `disusun_manual: true`, dan perlu direview trade ops sebelum versi berstatus approved.
- Sinonim diambil dari kolom "Alternative Name of Document Title". Kode charter party B/L dipicu oleh frasa "CHARTER PARTY".
- Pola awal 47A dan pola "disebut khusus" diambil dari teks sampel, misalnya "ADD SEE 47A", "REFER TO F47A", "CONTINUATION OF FIELD", "NOTWITHSTANDING FIELD", "ALL DOCUMENTS", "DOCUMENTS ISSUED", "MANUALLY SIGNED", dan "DATED".

**Test scenarios:**
- KB di repo lolos validasi U2.
- Setiap entri rule set punya rujukan baris spreadsheet atau berpenanda `disusun_manual`.
- Setiap jenis dokumen yang didukung punya minimal satu sinonim judul.
- Kode charter party B/L ditandai tidak didukung.
- Manifest 2026.1 tidak punya batas bawah tanggal dan mencakup kedua nilai 40E di sampel.

**Verification:** Trade ops bisa membaca YAML tanpa membaca kode. Ini menjadi salah satu success criteria origin.

### Fase B — Tahap 1

### U4. Gerbang dan ekstraksi PDF

**Goal:** Menolak PDF yang tidak aman, lalu mengekstrak teks per baris dan membersihkan layout BRI.

**Requirements:** R1, R2, R6, R7.

**Dependencies:** U1

**Files:**
- `lc_service/pdf/gate.py`, `lc_service/pdf/extract.py`, `lc_service/pdf/layout.py`, `lc_service/pdf/worker.py`
- `tests/unit/pdf/test_gate.py`, `tests/unit/pdf/test_layout.py`, `tests/integration/test_extract_samples.py`

**Approach:**
- Magic byte `%PDF-` diperiksa di proses API. Pemeriksaan lainnya berjalan di worker terisolasi: pypdf menolak PDF terenkripsi, PDF yang jumlah halamannya melewati batas, dan PDF yang punya `/OpenAction`, `/AA`, JavaScript, berkas sisipan, atau XFA. Setelah itu pdfplumber mengekstrak teks dengan `extract_text(x_tolerance=1.5)` dan batas halaman.
- Setiap tugas memakai worker satu-proses dari sebuah kumpulan, dengan timeout dan batas memori per proses. Jika timeout atau melewati batas memori, hanya worker itu yang dimatikan dan diganti.
- PDF yang tidak menghasilkan teks sama sekali ditolak dengan kode `pdf_tanpa_text_layer` (origin R6).
- Pembersihan layout membuang baris footer `ELC…ADV… n/m`, dua baris header bank dan cabang di awal halaman, serta blok surat pengantar sebelum "Copy of SWIFT message".
- Jika ada baris pemisah `SWIFT_MT70x n/m`, teks dipecah per segmen dan jenis setiap segmen diambil dari pemisahnya. Jika tidak ada pemisah, seluruh teks adalah satu pesan dengan jenis dari "Message type:".
- Teks tidak pernah ditulis ke disk atau log.

**Test scenarios:**
- Covers AE2. Field 50 sampel 01 tersambung tanpa teks header bank.
- Setiap halaman di kesepuluh sampel kehilangan tepat satu footer, dan tidak ada "PT. BANK RAKYAT" atau "ADV001" yang tersisa di teks pesan.
- Sampel 01 dan 07 menghasilkan "46A: Documents Required" dengan spasi utuh.
- Sampel 05 dan 08 terpecah menjadi dua pesan, MT700 dan MT701. Sampel tanpa pemisah menjadi satu pesan MT700.
- File yang bukan PDF, PDF terenkripsi, PDF dengan OpenAction, dan PDF yang melebihi batas halaman ditolak dengan kode yang berbeda-beda.
- PDF yang hanya berisi gambar ditolak dengan `pdf_tanpa_text_layer`.
- Satu ekstraksi yang timeout tidak menggagalkan ekstraksi lain yang berjalan bersamaan.
- PDF yang memicu dekompresi besar ditolak karena batas memori worker, dan proses API tetap berjalan.

**Verification:** Teks kesepuluh sampel bersih dan berstruktur baris. Test integrasi dilewati jika `documents/` tidak ada.

### U5. Parser field SWIFT, normalisasi, dan model pihak kanonik

**Goal:** Mengubah teks pesan menjadi field bertag ternormalisasi, menggabungkan MT700 dengan MT701, dan menormalkan applicant/beneficiary.

**Requirements:** R3, R4, R5, R10, R44.

**Dependencies:** U4

**Files:**
- `lc_service/swift/messages.py`, `lc_service/swift/fields.py`, `lc_service/swift/normalize.py`, `lc_service/swift/parties.py`
- `tests/unit/swift/test_fields.py`, `tests/unit/swift/test_normalize.py`, `tests/unit/swift/test_parties.py`, `tests/integration/test_parse_samples.py`

**Approach:**
- Blok `NN[A-Z]?: Nama Field` di awal baris memulai field baru, dan baris berikutnya menjadi nilainya. Tag yang tidak dikenal tetap disimpan dan diberi flag.
- Normalisasi mencakup tanggal `yymmdd` ke ISO, 32B/33B (koma desimal), 31D (tanggal + tempat), 39A, dan 48 beserta narasi setelah garis miring.
- 45A/46A/47A dari MT700 dan MT701 digabung sesuai urutan field 27.
- Model pihak kanonik (nama, alamat, kota, kode pos, negara) diisi dari 50/59 lama, atau dari 50N, 50S, 50T, 50P, 50R dan 59N, 59S, 59T, 59P, 59R.
- Identitas LC divalidasi lintas pesan: field 23 setiap MT707 harus sama dengan field 20 MT700, dan 31C juga harus sama jika ada. 40E tidak ikut dicek karena opsional di MT707.

**Test scenarios:**
- Sampel 01: 32B menjadi USD 26117.00, 31C menjadi 2026-09-10, dan 31D menjadi 2026-11-05 + "INDONESIA".
- Covers AE4. 47A efektif sampel 08 berisi item MT700 diikuti item 12–17 dari MT701.
- Format lama (59) dan format SR2026 (59N/59S/59T/59P/59R) menghasilkan model pihak kanonik yang setara.
- Field 48 "21/TRANSPORT DOCUMENTS ISSUANCE DATE" menyimpan jumlah hari dan narasinya.
- Tag yang tidak dikenal tidak membuat parsing gagal dan diberi flag.
- MT707 dengan field 23 berbeda dari field 20 MT700 ditolak (R44).
- MT707 dengan field 20 yang berbeda dari nomor LC dan field 21 berisi NONREF, tetapi field 23 cocok, diterima.

**Verification:** Field v0 kesepuluh sampel terparse tanpa tag yang tidak dikenali. Golden v0 sampel 01 cocok dengan PDF.

### U6. Pemecahan klausul 46A/47A/45A

**Goal:** Memecah field teks bebas menjadi klausul dengan ID berbasis asal.

**Requirements:** R18.

**Dependencies:** U5

**Files:**
- `lc_service/clauses/segment.py`
- `tests/unit/clauses/test_segment.py`, `tests/integration/test_segment_samples.py`

**Approach:**
- Pemecah mengenali penomoran lebih dulu (`1.`, `1/`, `+1.`), lalu `+` tunggal sebagai pemisah, `+` di awal butir, baris pemisah `.`, dan baris lanjutan tanpa penanda.
- Jika `+` muncul di hampir setiap baris (pola sampel 08), item baru hanya dimulai oleh `+` tunggal atau `+N.`.
- Jika konvensinya ambigu (misalnya penanda bercampur tanpa pola yang konsisten), seluruh field diberi flag `perlu_review`, dan field tetap dipecah sebaik mungkin.
- ID klausul berbentuk `<sumber>:<tag>:<urutan>`.

**Test scenarios:**
- Covers AE3. Sampel 05 (tanpa penanda), 06 (`1.` dengan baris `.`), 07 (`1/`), dan 08 (`+` di setiap baris) terpecah sesuai penomoran aslinya.
- Sampel 01 dengan butir `+` menghasilkan satu klausul per dokumen yang diminta.
- `1 ORIGINAL + 1 COPY` di tengah klausul (sampel 10) tidak memecah klausul.
- Field dengan konvensi bercampur diberi flag `perlu_review`.
- ID klausul stabil jika fungsi dijalankan dua kali pada input yang sama.

**Verification:** Jumlah klausul 46A per sampel sama dengan jumlah butir yang dibaca examiner.

### U7. Mesin amandemen, kandidat, tautan 47A, dan sanity check

**Goal:** Menerapkan MT707 menjadi kandidat LC efektif dengan provenance, menautkan 47A ke tag, dan memberi peringatan sanity.

**Requirements:** R8–R16, R43, R46.

**Dependencies:** U5, U6, U3

**Files:**
- `lc_service/amend/operations.py`, `lc_service/amend/engine.py`, `lc_service/amend/crossref.py`, `lc_service/amend/sanity.py`
- `tests/unit/amend/test_operations.py`, `tests/unit/amend/test_engine.py`, `tests/unit/amend/test_crossref.py`, `tests/unit/amend/test_sanity.py`
- `tests/fixtures/synthetic/mt707/` (teks MT707 sintetis)

**Approach:**
- Setiap MT707 diubah menjadi daftar operasi: ganti, tambah/kurang 32B/33B, `/ADD/`, `/DELETE/`, `/REPALL/` pada 45B/46B/47B, dan `CANCEL` 23S. 31E menggantikan tanggal 31D tetapi mempertahankan tempatnya. Tag lain yang tidak terdaftar memakai operasi ganti generik dan diberi flag.
- Operasi applicant/beneficiary menargetkan model pihak kanonik.
- Operasi `/ADD/` dan `/REPALL/` menghasilkan klausul baru dengan ID asal amandemen. Klausul yang dihapus ditandai, tidak dibuang dari daftar. Klausul 46A baru yang judul dokumennya sama dengan klausul yang dihapus atau diganti oleh amandemen yang sama diberi tautan `menggantikan` ke klausul lama.
- Algoritma kandidat mengikuti diagram di High-Level Technical Design. Jumlah amandemen pending dibatasi konfigurasi (R46).
- Tautan 47A berjalan per kandidat setelah amandemen diterapkan. Pola dari knowledge ekstraksi menautkan klausul ke tag dengan provenance `47A:<clause-id>`, dan item terkait diberi flag `perlu_review`.
- Sanity check menghasilkan peringatan, misalnya 31D < 44C atau nilai LC ≤ 0.

**Test scenarios:**
- Covers AE8. 32B USD 26.117 ditambah amandemen #1 accepted 32B USD 1.000 menghasilkan USD 27.117 dengan provenance v0 + am1.
- Covers AE9. Dua amandemen pending tanpa status menghasilkan kandidat v0, v0+#1, dan v0+#1+#2.
- Covers AE10. #2 accepted sementara #1 pending menghasilkan flag.
- Covers AE11. MT700 dengan 59 diamandemen lewat 59N/59S menghasilkan satu beneficiary dengan provenance amandemen.
- Covers AE12. `/DELETE/` pada teks yang tidak ada membuat 47A tidak berubah dan memunculkan flag.
- Covers AE7. "PT FORTUNE FOREST / ADD SEE 47A" (sampel 01) menghasilkan tautan ke klausul alamat di 47A.
- Pernyataan "NOTWITHSTANDING FIELD 48" ditautkan ke tag 48.
- `CANCEL` pending menghasilkan kandidat berstatus dibatalkan, dan operasi setelah cancel diberi flag.
- Nomor amandemen loncat atau ganda menghasilkan flag. Status yang dikirim untuk amandemen yang PDF-nya tidak ada menghasilkan error.
- Jumlah pending melewati batas menghasilkan error.

**Verification:** Semua jalur amandemen tercakup fixture sintetis. Layout MT707 nyata masih asumsi (lihat Risks).

### U8. Kontrak LC efektif dan penandatanganan

**Goal:** Mendefinisikan skema serah terima Tahap 1 → Tahap 2, menandatanganinya, dan mendeteksi koreksi manual.

**Requirements:** R10, R37, R38, R41.

**Dependencies:** U7

**Files:**
- `lc_service/contract/effective_lc.py`, `lc_service/contract/signing.py`
- `tests/unit/contract/test_effective_lc.py`, `tests/unit/contract/test_signing.py`

**Approach:**
- Model pydantic untuk kontrak, dengan isi sesuai sketsa di High-Level Technical Design dan batas ukuran.
- Tanda tangan HMAC-SHA256 atas bentuk kanonik JSON (kunci terurut, satu serializer bersama untuk Tahap 1 dan Tahap 2). Kontrak membawa `kid`. Konfigurasi memuat kunci saat ini dan kunci sebelumnya untuk masa rotasi. Perbandingan memakai `hmac.compare_digest`.
- Saat verifikasi:
  - Jika tanda tangan valid, input adalah output parser.
  - Jika tidak valid tetapi ada nilai `koreksi_manual`, setiap field yang dikoreksi dikembalikan ke nilai semulanya, lalu HMAC dihitung ulang. Jika cocok, hanya field tersebut yang dianggap koreksi.
  - Selain itu, seluruh input ditandai `belum_terverifikasi`, diberi respons 200 dengan flag, dan status level atas "belum lengkap".
- `azp` pemanggil Tahap 2 dicatat di cap audit sebagai pengirim koreksi. Identitas pengedit di `koreksi_manual` hanya dicatat sebagai klaim.

**Test scenarios:**
- Output Tahap 1 yang tidak diubah lolos verifikasi.
- Nilai yang diubah tanpa provenance `koreksi_manual` membuat input ditandai belum terverifikasi.
- Nilai yang diubah dengan `koreksi_manual` lengkap diterima, dan output menyatakan bahwa inputnya hasil koreksi.
- Satu field diedit dengan `koreksi_manual` dan field lain diedit tanpa: input ditandai belum terverifikasi.
- Kontrak yang ditandatangani dengan kunci sebelumnya tetap lolos selama masa rotasi.
- Kontrak dengan versi skema yang tidak dikenal ditolak.

**Verification:** Tahap 2 bisa dijalankan dari JSON saja dan membedakan output parser dari koreksi manual.

### Fase C — Tahap 2

### U9. Classifier LLM

**Goal:** Menyediakan klasifikasi klausul berbasis LLM yang aman, dibatasi enum, dan bisa diganti.

**Requirements:** R20, R22, R23, R40, R41.

**Dependencies:** U3

**Files:**
- `lc_service/llm/classifier.py`, `lc_service/llm/bedrock.py`, `lc_service/llm/bedrock_session.py`, `lc_service/llm/fake.py`
- `tests/unit/llm/test_classifier.py`, `tests/unit/llm/test_bedrock.py`

**Approach:**
- Antarmuka classifier menerima teks klausul dan himpunan label yang diizinkan, lalu mengembalikan label, keyakinan, model, dan versi prompt.
- `lc_service/llm/bedrock_session.py` berisi salinan bagian `BedrockSession` yang dibutuhkan dari `bedrock_session.py` di root (yang di-gitignore). Perubahannya:
  - Request token Entra diberi timeout.
  - Client `bedrock-runtime` memakai konfigurasi botocore dengan connect/read timeout dari anggaran per panggilan dan retry maksimal 1.
  - Setup dan refresh dikunci supaya federasi tidak berjalan ganda.
  - Output `print` diganti logger.
- Session dibuat secara lazy saat classifier pertama kali dipakai, bukan di lifespan. Kegagalan setup atau refresh diperlakukan sebagai LLM tidak tersedia, dengan percobaan ulang setelah jeda yang bisa dikonfigurasi.
- Implementasi Bedrock memakai session tersebut. System prompt dari knowledge ekstraksi berisi instruksi dan enum, dan menyatakan bahwa isi klausul adalah data. Klausul dikirim dalam blok berpembatas, dengan teks pembatas di dalam klausul di-escape dan panjangnya dibatasi.
- Respons dibersihkan dari blok `<reasoning>`, di-parse sebagai JSON, lalu divalidasi dengan model pydantic berbasis `Literal`. Respons tidak valid, label di luar enum, atau keyakinan di bawah ambang menghasilkan `TIDAK_TAHU`.
- Temperature 0, batas token, dan timeout per panggilan. Ada cache per request berdasarkan hash teks klausul dan anggaran waktu total. Klausul yang tidak sempat diproses diberi flag `perlu_review`.
- LLM yang tidak tersedia menghasilkan `TIDAK_TAHU`, bukan exception yang menggagalkan request.

**Test scenarios:**
- Covers AE14. Klausul berisi instruksi yang membuat model menjawab di luar enum menghasilkan `TIDAK_TAHU` dan flag.
- Respons dengan blok `<reasoning>` sebelum JSON di-parse dengan benar.
- Teks klausul yang sama di dua kandidat hanya memicu satu panggilan.
- Exception dari Bedrock menghasilkan `TIDAK_TAHU` dan request tetap berhasil.
- Setup federasi yang gagal tidak mencegah aplikasi start. Tahap 1 dan alur gabungan tetap merespons 200 dengan flag.
- Stub yang lebih lambat dari timeout per panggilan menghasilkan `TIDAK_TAHU` dalam batas anggaran waktu.
- Anggaran waktu habis membuat sisa klausul diberi flag `perlu_review`.
- Model dan versi prompt tercatat per klausul.

**Verification:** Semua jalur Tahap 2 bisa diuji dengan fake classifier tanpa jaringan.

### U10. Pemetaan klausul ke dokumen

**Goal:** Menentukan instance dokumen dari 46A dan penerapan klausul 47A.

**Requirements:** R19–R22, R28, R29.

**Dependencies:** U8, U9

**Files:**
- `lc_service/mapping/documents.py`, `lc_service/mapping/additional_conditions.py`
- `tests/unit/mapping/test_documents.py`, `tests/unit/mapping/test_additional_conditions.py`

**Approach:**
- Judul dokumen diambil dari frasa nomina di awal klausul 46A setelah penanda butir, lalu dicocokkan ke sinonim judul. Dokumen lain yang disebut di dalam klausul tidak dihitung.
- Frasa "CHARTER PARTY" pada klausul B/L mengarahkan klausul itu ke daftar tidak didukung.
- Klausul yang cocok dengan nol atau lebih dari satu jenis dokumen dikirim ke classifier. Label `TIDAK_DIDUKUNG` masuk ke daftar tidak didukung, dan `TIDAK_TAHU` diberi flag `perlu_review`.
- Klausul 47A dicocokkan dulu dengan pola jenis dokumen dan pola semua dokumen, baru kemudian ke classifier dengan pilihan tambahan "semua dokumen". Klausul 47A yang tidak terklasifikasi ditautkan ke semua dokumen dan diberi flag.
- Klausul 47A yang menyatakan charter party B/L dapat diterima dicatat di daftar tidak didukung.
- Sumber setiap keputusan pemetaan (rule atau LLM) dicatat. Keputusan dari LLM yang menghasilkan `TIDAK_DIDUKUNG` atau tautan "semua dokumen" juga diberi flag `perlu_review`, supaya pengurangan atau perluasan requirement yang berasal dari LLM tetap terlihat.

**Test scenarios:**
- Covers AE1. 46A sampel 01 menghasilkan instance Invoice, B/L, dan CoO, dengan packing list, phytosanitary, fumigation, dan ISPM 15 di daftar tidak didukung.
- Covers AE5. Klausul charter party B/L sampel 06 masuk daftar tidak didukung, bukan menjadi instance B/L.
- Covers AE6. Sampel 07 menghasilkan dua instance CoO (item 6 dan 7).
- Covers AE13. "DOCUMENTS ISSUED EARLIER THAN L/C ISSUING DATE…" berlaku untuk semua dokumen tanpa memanggil LLM.
- Klausul invoice yang menyebut "B/L NUMBER AND DATE" (sampel 07) tetap menjadi Invoice.
- Klausul yang cocok dengan dua jenis dokumen diteruskan ke classifier.
- Klausul hasil injeksi yang membuat classifier menjawab `TIDAK_DIDUKUNG` (label valid) tetap diberi flag `perlu_review`, dengan sumber keputusan "llm".

**Verification:** Setiap klausul 46A dan 47A di kesepuluh sampel berakhir dengan status yang jelas.

### U11. Builder requirement dan cek kelengkapan

**Goal:** Menyusun JSON requirement per instance dokumen per kandidat, beserta ringkasan kelengkapan.

**Requirements:** R17, R24–R31, R45.

**Dependencies:** U2, U10

**Files:**
- `lc_service/requirements/ruleset.py`, `lc_service/requirements/builder.py`, `lc_service/requirements/completeness.py`
- `tests/unit/requirements/test_builder.py`, `tests/unit/requirements/test_completeness.py`

**Approach:**
- Rule set dipilih dari 31C/40E memakai snapshot request. Jika gagal, hasilnya error Tahap 2.
- Kunci setiap instance dokumen adalah kode dokumen ditambah ID klausul asal. Kunci ini sama di semua kandidat untuk klausul yang tidak disentuh amandemen. Instance dari klausul amandemen membawa tautan `menggantikan` dari U7.
- Poin cek dibangun dari entri rule set. Nilai diambil dari kandidat LC efektif beserta provenance, termasuk tautan 47A. Kasus "disebut khusus" ditentukan dengan memindai pola di klausul 46A instance dan semua klausul 47A yang berlaku untuknya.
- Tag wajib yang kosong diberi status `tag_tidak_ada`.
- Kandidat yang dibatalkan hanya menghasilkan penanda.
- Ringkasan kelengkapan berisi status 46A/47A dan status level atas "belum lengkap" jika ada item `perlu_review`.

**Test scenarios:**
- Item tanda tangan invoice sampel 01 memakai teks aturan "disebut khusus", karena klausulnya memuat "MANUALLY SIGNED".
- Item tanggal invoice memakai aturan "disebut khusus" jika 47A untuk semua dokumen memuat "DATED" (sampel 07).
- Tag wajib yang tidak ada di LC diberi status `tag_tidak_ada`.
- Tiga kandidat tanpa perubahan 46A menghasilkan tiga set requirement per instance dengan kunci yang sama.
- `/DELETE/` + `/ADD/` pada klausul invoice menghasilkan instance baru dengan tautan `menggantikan` ke instance v0.
- Satu item `perlu_review` membuat status level atas "belum lengkap".
- Tidak ada rule set untuk 31C menghasilkan error Tahap 2.
- 31C yang lebih awal dari tanggal pembuatan rule set tetap memilih 2026.1, dan status draft tercatat di cap output.
- JSON Invoice, B/L, dan CoO sampel 01 memuat setiap item sheet "Rules" untuk dokumen tersebut beserta rujukan barisnya.

**Verification:** Golden JSON sampel 01 cocok, dan pilihan kasus "disebut khusus" sesuai dengan isi LC.

### Fase D — API dan bukti penerimaan

### U12. Endpoint, autentikasi, batas upload, dan audit

**Goal:** Membuka ketiga alur lewat API yang aman dan bisa diaudit.

**Requirements:** R7, R36–R42, R43–R47.

**Dependencies:** U4–U11

**Files:**
- `lc_service/api/stage1.py`, `lc_service/api/stage2.py`, `lc_service/api/combined.py`, `lc_service/api/admin.py`, `lc_service/api/deps.py`
- `lc_service/security/auth.py`, `lc_service/security/limits.py`, `lc_service/audit.py`
- `tests/integration/test_api_stage1.py`, `tests/integration/test_api_stage2.py`, `tests/integration/test_api_combined.py`, `tests/integration/test_auth.py`, `tests/integration/test_limits.py`

**Approach:**
- Tahap 1 dan alur gabungan menerima multipart berisi beberapa PDF dan status amandemen. Tahap 2 menerima kontrak LC efektif. Endpoint admin memicu reload KB.
- Autentikasi memakai dependency `HTTPBearer` dan validasi JWT Entra ID v2 lewat JWKS yang di-cache. Validasi mencakup audience, issuer, exp/nbf/iat, `idtyp=app`, allowlist `azp`, dan app role per alur (stage1, stage2, combined, admin). Kegagalan otorisasi dicatat di log audit.
- Middleware ASGI menegakkan batas ukuran body, jumlah file, dan total ukuran dengan menghitung byte yang di-stream.
- Setiap request mengambil satu snapshot KB dan meneruskannya ke kedua tahap.
- Cap audit di output berisi identitas pemanggil (`azp`), request ID, hash input, dan versi rule set, knowledge ekstraksi, parser, model, dan prompt. Log hanya berisi metadata, tanpa isi LC.
- Pemetaan error mengikuti tabel di High-Level Technical Design.

**Test scenarios:**
- Request gabungan sampel 01 (lokal) menghasilkan LC efektif dan tiga JSON dokumen dengan cap audit lengkap.
- Tanpa token: 401. Token dengan peran salah: 403, dan tercatat di log audit.
- Token dengan audience atau issuer salah, atau token kedaluwarsa, ditolak. Test ini memakai JWT yang ditandatangani kunci RSA test dan JWKS stub, dengan klaim persis seperti token v2 (issuer `login.microsoftonline.com/{tid}/v2.0`, `azp`, `idtyp=app`, `roles`).
- Token berbentuk v1 (issuer `sts.windows.net`, `appid`, tanpa `idtyp`) ditolak dengan kode problem+json yang jelas.
- Upload melebihi batas ukuran atau jumlah file menghasilkan 413.
- Dua MT700, MT707 dengan nomor LC berbeda, atau status untuk amandemen tanpa PDF menghasilkan 422.
- Input Tahap 2 yang tidak lolos skema menghasilkan 422 tanpa menggemakan isi input.
- Alur gabungan dengan error pemilihan rule set menghasilkan 200 dengan hasil Tahap 1 dan bagian `stage2_error`.
- Reload admin saat request berjalan tidak mengubah versi yang tercatat di respons request tersebut.
- Log tidak memuat teks klausul selama test integrasi.

**Verification:** Ketiga alur bisa dipanggil dengan autentikasi, dan semua kasus tolak/flag sesuai tabel.

### U13. Golden test sampel dan bukti success criteria

**Goal:** Membuktikan success criteria origin pada kesepuluh sampel.

**Requirements:** Success criteria origin, R29.

**Dependencies:** U12

**Files:**
- `tests/golden/samples/` (golden JSON sampel asli; folder ini di-gitignore karena berisi data nasabah)
- `tests/integration/test_golden_samples.py`
- `tests/integration/test_examiner_notes_trace.py`
- `docs/validation/examiner-notes-trace.md`

**Approach:**
- Test golden diparametrisasi per sampel. Output diserialisasi dengan kunci terurut dan tanpa field volatil (request ID, timestamp), lalu dibandingkan dengan file JSON di `tests/golden/samples/` memakai helper pytest biasa. File golden diregenerasi lewat flag environment. Test dilewati jika `documents/` tidak ada.
- Golden v0 sampel 01 disusun dari PDF dan direview examiner. Selisih dengan sheet "MT 700" dicatat: 39A tidak ada di PDF, 57A vs 57D, salah ketik di 71D/57, dan format 32B.
- Dokumen penelusuran memetakan setiap discrepancy Invoice/B/L/CoO di catatan examiner ke poin cek di JSON. Dokumen ini hanya memuat nomor sampel, kategori discrepancy, dan ID poin cek, tanpa nama pihak, nomor LC, atau nominal, karena ikut di-commit. Test memastikan poin cek yang dirujuk memang ada.

**Test scenarios:**
- Kesepuluh sampel menghasilkan output yang cocok dengan golden.
- Tidak ada klausul 46A/47A tanpa status di kesepuluh sampel.
- Setiap discrepancy di dokumen penelusuran mengarah ke poin cek yang ada di output.

**Verification:** Examiner mereview JSON kesepuluh sampel dan tidak menemukan aturan yang bertentangan dengan LC. Review ini dilakukan manual di luar test.

---

## System-Wide Impact

- **Batas data:** teks klausul LC dikirim ke Bedrock gpt-oss-120b di region ap-southeast-3 apa adanya, sesuai keputusan pengguna. Izin kebijakan data bank masih tercatat sebagai asumsi origin.
- **Identitas:** service menjadi resource API di Entra ID dengan app role untuk setiap alur. App registration service wajib memakai access token versi 2 (`requestedAccessTokenVersion: 2`) dan menambahkan klaim opsional `idtyp` pada access token. Tanpa itu, validasi issuer, `azp`, dan `idtyp` menolak semua pemanggil. Pemanggil harus didaftarkan dan diberi peran langsung pada service principal-nya.
- **Konfigurasi rahasia:** kunci HMAC (beserta `kid` dan kunci sebelumnya untuk rotasi), kredensial Entra, dan role AWS dibaca dari environment. `.env` dan `bedrock_session.py` di root sudah tercantum di `.gitignore`.
- **Konsumen hilir:** Tahap 3–6 akan bergantung pada kontrak LC efektif dan bentuk JSON requirement, sehingga keduanya diberi versi skema sejak awal.

---

## Risks & Dependencies

| Risiko | Mitigasi |
|---|---|
| Layout PDF MT707/MT708 nyata berbeda dari MT700 | Parser amandemen diuji dengan fixture sintetis dan dipisah dari ekstraksi PDF. Sampel MT707 nyata dimintakan ke trade ops sebelum rilis. |
| Tampilan field SR2026 di PDF BRI belum pernah dilihat | Model pihak kanonik menerima kedua bentuk. Sampel pasca go-live dimintakan. |
| Data nasabah asli masuk repo lewat golden file | Golden untuk sampel asli disimpan di `tests/golden/samples/` yang di-gitignore. Hanya fixture sintetis yang di-commit. |
| Structured output Bedrock untuk gpt-oss belum teruji di lingkungan bank | Classifier tidak bergantung pada structured output: parsing JSON dan validasi enum tetap berjalan. Structured output menjadi peningkatan opsional. |
| Federasi Entra → STS gagal atau lambat | Session dibuat secara lazy di luar lifespan, dengan timeout dan lock. Kegagalannya diperlakukan sebagai LLM tidak tersedia, sehingga Tahap 1 tetap berjalan. |
| Sitasi pasal draf belum direview | Rule set awal berstatus draft sampai trade ops menyetujui. Status ini terlihat di cap versi output. |
| Kerentanan library PDF | Versi minimum di-pin (pdfminer.six ≥ 20260107, pypdf ≥ 6.21.2). Gerbang dan ekstraksi berjalan di worker terpisah dengan timeout dan batas memori. pdfplumber mem-pin pdfminer.six secara persis, jadi perbaikan keamanan pdfminer diikuti lewat rilis pdfplumber. |

---

## Scope Boundaries

- Tahap 3–6, eksekusi kondisi "to be rejected", OCR, input teks MT mentah, dan sanctions screening tetap di luar scope (see origin).
- Penyimpanan snapshot atau riwayat LC di antara request tidak dibangun.
- UI admin dan maker-checker di dalam aplikasi tidak dibangun. Review knowledge base dilakukan lewat git.

### Deferred to Follow-Up Work

- Mapping charter party B/L (UCP 600 pasal 22), yang muncul di sampel 06, 07, 08, dan 10.
- Mapping dokumen lain di 46A (packing list, phytosanitary, beneficiary certificate, dan lainnya).

---

## Open Questions

**Deferred to Implementation**

- Nilai batas tepat untuk ukuran file, jumlah halaman, jumlah file, jumlah pending, timeout parsing, dan anggaran waktu LLM.
- Ambang keyakinan classifier yang memicu `TIDAK_TAHU`. Nilainya diukur pada sampel.
- Apakah pola kata kunci "disebut khusus" cukup akurat, atau perlu LLM fallback juga (pertanyaan origin).
- Mekanisme autentikasi yang diwajibkan standar platform bank, jika berbeda dari JWT Entra ID (pertanyaan origin).
- Bentuk final skema kontrak LC efektif dan JSON requirement, mengikuti sketsa di plan ini.

---

## Sources & Research

- Origin: `docs/brainstorms/2026-12-01-lc-requirement-builder-service-requirements.md`.
- Helper LLM yang ada: `bedrock_session.py` (`BedrockSession.invoke`, refresh kredensial, `_strip_reasoning`).
- SWIFT MT707: field 20 dan 21 adalah referensi pesan, nomor LC ada di field 23 (Issuing Bank's Reference); lihat `documents/us7m - guidebook swift 7xx.pdf`.
- Uji ekstraksi pada kesepuluh sampel: pypdf 6.21.4 menghilangkan spasi di sampel 01, 03, 07, 09, dan 10. pdfplumber 0.11.11 dengan `x_tolerance` 1.5 bersih, sedangkan tolerance default 3 menempelkan kata. Footer `^ELC\d+ADV\d+ \d+/\d+$` muncul tepat sekali per halaman. Semua sampel dibuat oleh "Ibex PDF Creator" dan tidak ada yang terenkripsi.
- CVE library PDF: CVE-2025-64512 dan CVE-2025-70559 (pdfminer.six), CVE-2026-27026 (pypdf).
- FastAPI request body limits: https://fastapi.tiangolo.com/advanced/request-body-limits/ (tidak berlaku di 0.138.2 yang terpasang).
- Validasi token Entra ID: https://learn.microsoft.com/entra/identity-platform/claims-validation
- Structured output Bedrock: https://docs.aws.amazon.com/bedrock/latest/userguide/structured-output.html
- ruamel.yaml: https://yaml.dev/doc/ruamel.yaml/
