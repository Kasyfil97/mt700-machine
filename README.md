# Trade Machine

Validasi dokumen trade finance (LC, Commercial Invoice, Bill of Lading, Certificate of Origin)
terhadap syarat LC dan UCP 600 / ISBP 745. Semua service, UI, skema DB, dan knowledge base ada
di satu monorepo dan dijalankan dengan Docker Compose.

## Alur

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/architecture/architecture-dark.png">
  <img alt="Arsitektur high-level Trade Machine: Analis → Web UI → gateway → Redis → orchestrator → extractor/validator/summarizer; service knowledge untuk knowledge berversi; PostgreSQL, MongoDB, volume /data; PaddleOCR, OCRIA-1, Amazon Bedrock, embedding" src="docs/architecture/architecture.png">
</picture>

Sumber diagram: [docs/architecture/architecture.html](docs/architecture/architecture.html) (unduh lalu buka di browser; gambar PNG dibuat dari file ini).

| Tahap (`app.job_step`) | Service | Hasil |
|---|---|---|
| `extract_lc` | extractor | Mongo `lc_extractions`: kontrak LC efektif, requirement per dokumen, ringkasan fakta LC |
| `extract_docs` | extractor | Mongo `documents`: teks per halaman (+bbox), tipe dokumen, field + halaman + kutipan + `grounded` |
| `rule_plan` | validator | Postgres `app.rule_plan`, temuan kelengkapan |
| `vertical` | validator | temuan per check point per dokumen |
| `horizontal` | validator | temuan konsistensi antar dokumen |
| `summarize` | summarizer | Mongo `reports` |

Status temuan: `COMPLIANT`, `DISCREPANT`, `NEEDS_REVIEW`, `NOT_CHECKED`. Tahap yang gagal dicatat
dan tahap berikutnya tetap berjalan; pemeriksaan yang datanya tidak ada menjadi `NOT_CHECKED`.
Tanda tangan/stempel tidak pernah dinyatakan `DISCREPANT` hanya dari OCR teks (jadi `NEEDS_REVIEW`).

## Struktur

```
docker-compose.yml        postgres (pgvector), mongo, redis, gateway, knowledge, 4 worker, ui
docker/python.Dockerfile  image bersama service Python (build arg SERVICE)
db/init/                  skema Postgres (app.*, kb.*, trigger imutabilitas versi, 002 kolom edit draft)
libs/lc_core/             parser SWIFT MT700/MT707, amandemen, pemetaan 46A/47A, requirement (eks lc_service)
libs/tm_common/           config, DB, storage, queue, schema, klien OCR/embedding/LLM, normalisasi, kalkulator, repo KB
services/<nama>/          gateway, knowledge, orchestrator, extractor, validator, summarizer
ui/                       React + Vite (nginx: /api/kb → knowledge, /api lain → gateway)
knowledge_base/           sumber seed: rule set YAML, extraction KB (termasuk katalog tag SWIFT), master data, daftar sumber UCP/ISBP
scripts/seed_knowledge.py memuat knowledge ke Postgres (idempoten)
```

## Menjalankan

Prasyarat: Docker, `bedrock_session.py` di root repo (tidak di-commit), dan `.env` (salin dari
`.env.example`; isi kredensial Bedrock dan `EMBED_*`).

```powershell
docker compose up -d --build
```

Seed knowledge sekali (atau setiap ada perubahan di `knowledge_base/`). PDF UCP 600 dan ISBP 745
dibaca dari `documents/` sesuai `knowledge_base/sources/sources.yaml`:

```powershell
docker compose exec knowledge python scripts/seed_knowledge.py --bundle-version 2026.12.2 --activate --approver trade-ops
```

Buka UI di http://localhost:3000 (API job di http://localhost:8080/docs, API knowledge di
http://localhost:8081/docs). Port host bisa diubah lewat `.env` (`TM_UI_PORT`, `TM_GATEWAY_PORT`,
`TM_KNOWLEDGE_PORT`, `TM_PG_PORT`, dst.). Port 8000 sengaja tidak dipakai karena
API OCRIA-1 berjalan di sana.

OCRIA-1 (VLM, CPU, lisensi non-komersial) dijalankan **terpisah** dari compose ini, dengan API di
`127.0.0.1:8000` host. Extractor membacanya lewat `OCRIA_URL` (default
`http://host.docker.internal:8000`). Jika kosong atau `GET /health` tidak 200, OCRIA dilewati dan
dokumen scan dibaca dengan PaddleOCR (`PADDLE_OCR_URL`) saja. Folder `ocria-service/` tidak
di-commit.

## Knowledge base berversi

Knowledge dikelola service `knowledge` (`/api/kb/*`). Tiga jenis knowledge, masing-masing berversi dengan status `draft → approved → retired` dan satu
versi aktif:

- **bundle**: rule set YAML + extraction KB lc_core (`kb.bundle_version`, `kb.bundle_file`, `kb.rule`).
  Termasuk katalog tag SWIFT MT700/701/707/708 (`extraction/tag_catalog.yaml`) yang dipakai parser
  untuk mengenali field; `source_tags` rule harus ada di katalog MT700.
- **source**: teks UCP 600 / ISBP 745 per pasal/paragraf + embedding (`kb.source_version`, `kb.knowledge_chunk`)
- **master_data**: alias pelabuhan/negara, bentuk badan usaha, satuan, sinonim judul dokumen

Aturan:

- Isi versi yang sudah `approved` dikunci trigger DB; koreksi selalu lewat versi baru. Satu-satunya
  perubahan yang diizinkan adalah re-embedding (teks chunk tidak berubah).
- Setiap job mencatat versi bundle, source, dan master data yang aktif saat dibuat, dan memakai
  versi itu sampai selesai. Job lama tetap bisa dijelaskan dengan versi aslinya.
- Aktivasi versi baru langsung dipakai job berikutnya tanpa restart (cache per versi).
- Setiap edit nilai, upload, approve, activate, dan hapus draft dicatat di `app.audit_event`
  (edit: `kb.edit` dengan nilai sebelum/sesudah).

Cara mengubah knowledge:

1. **Edit per nilai di UI** (halaman Knowledge, `/admin`): klik **Edit** di kartu bundle, master
   data, atau sumber → draft baru disalin dari versi aktif. Lalu ubah langsung per nilai di tab
   Rule, Katalog tag, Ekstraksi, Master data, atau UCP / ISBP. Setiap simpan:
   - langsung ditulis ke draft di Postgres (YAML diubah round-trip sehingga komentar tetap ada);
   - divalidasi dengan model lc_core (nilai tidak valid ditolak, DB tidak berubah);
   - menaikkan `revision` draft (edit dari revisi lama ditolak 409 agar tidak menimpa perubahan orang lain);
   - untuk teks pasal UCP/ISBP, di-embed ulang.

   Setelah selesai: **Lihat perubahan** (diff per nilai), lalu **Setujui & aktifkan**. Tab
   Riwayat menampilkan siapa mengubah apa.
2. **Unggah versi utuh** (tab "Unggah versi utuh"): YAML/ZIP rule set, PDF UCP/ISBP edisi baru,
   atau YAML master data → draft → setujui → aktifkan.
3. **Dari Git**: ubah `knowledge_base/`, lalu jalankan `seed_knowledge.py` dengan `--bundle-version`
   baru. Embedding chunk yang isinya tidak berubah dipakai ulang.

Volume Postgres yang dibuat sebelum `db/init/002_kb_edit.sql` ada perlu menjalankannya sekali
(Postgres hanya menjalankan `db/init/` saat volume baru):

```bash
docker compose exec -T postgres psql -U trade -d trade < db/init/002_kb_edit.sql
```

Bundle sebelum 2026.12.2 tidak memiliki `tag_catalog.yaml`, sehingga tidak bisa dimuat lagi oleh
lc_core; job yang dibuat dengan bundle itu tidak bisa di-rerun (buat job baru).

## Pengembangan

```powershell
python -m venv .venv
.venv\Scripts\pip install -e libs/lc_core[dev] -e libs/tm_common -e services/gateway -e services/knowledge -e services/orchestrator -e services/extractor -e services/validator -e services/summarizer
.venv\Scripts\python -m pytest -q libs services
```

UI dengan hot reload (`/api/kb` diproksikan ke knowledge di port 8081, `/api` lain ke gateway di port 8080):

```powershell
cd ui; npm install; npm run dev
```

## Catatan

- Model LLM (`gpt-oss-120b` via Bedrock) hanya menerima teks; elemen visual (tanda tangan, stempel,
  koreksi tulisan tangan) hanya bisa dinilai jika OCRIA-1 aktif, dan tetap perlu konfirmasi examiner.
- `documents/` berisi sampel nyata nasabah dan tidak boleh di-commit. Teks UCP 600 / ISBP 745
  berlisensi ICC; jangan didistribusikan di luar penggunaan internal.
- MVP tanpa autentikasi; header `X-User` hanya untuk jejak audit.
