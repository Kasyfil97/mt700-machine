# Trade Machine

Validasi dokumen trade finance (LC, Commercial Invoice, Bill of Lading, Certificate of Origin)
terhadap syarat LC dan UCP 600 / ISBP 745. Semua service, UI, skema DB, dan knowledge base ada
di satu monorepo dan dijalankan dengan Docker Compose.

## Alur

```
UI (React) ──► gateway (FastAPI) ──► Redis queue ──► orchestrator
                   │                                     │
                   │ simpan PDF ke volume /data          ├─► extractor  : extract_lc (lc_core tahap 1+2)
                   │ buat job (Postgres app.*)           │               extract_document (text layer / PaddleOCR
                   │ bekukan versi knowledge aktif       │               [+ OCRIA-1] → segmentasi → LLM field + grounding)
                   ▼                                     ├─► validator  : rule plan + kelengkapan (46A vs presentasi)
              Postgres (app, kb + pgvector)              │               vertikal (deterministik + LLM judge + kalkulator
              MongoDB (lc_extractions, documents,        │               + pasal UCP/ISBP dari pgvector)
                       findings, reports)                │               horizontal (konsistensi antar dokumen, UCP 14(d))
                                                         └─► summarizer : ringkasan + narasi untuk analis
```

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
docker-compose.yml        postgres (pgvector), mongo, redis, gateway, 4 worker, ui
docker/python.Dockerfile  image bersama service Python (build arg SERVICE)
db/init/                  skema Postgres (app.*, kb.*, trigger imutabilitas versi)
libs/lc_core/             parser SWIFT MT700/MT707, amandemen, pemetaan 46A/47A, requirement (eks lc_service)
libs/tm_common/           config, DB, storage, queue, schema, klien OCR/embedding/LLM, normalisasi, kalkulator, repo KB
services/<nama>/          gateway, orchestrator, extractor, validator, summarizer
ui/                       React + Vite (nginx, proxy /api → gateway)
knowledge_base/           sumber seed: rule set YAML, extraction KB, master data, daftar sumber UCP/ISBP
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
docker compose exec gateway python scripts/seed_knowledge.py --bundle-version 2026.12.1 --activate --approver trade-ops
```

Buka UI di http://localhost:3000 (API di http://localhost:8080/docs). Port host bisa diubah lewat
`.env` (`TM_UI_PORT`, `TM_GATEWAY_PORT`, `TM_PG_PORT`, dst.). Port 8000 sengaja tidak dipakai karena
API OCRIA-1 berjalan di sana.

OCRIA-1 (VLM, CPU, lisensi non-komersial) dijalankan **terpisah** dari compose ini, dengan API di
`127.0.0.1:8000` host. Extractor membacanya lewat `OCRIA_URL` (default
`http://host.docker.internal:8000`). Jika kosong atau `GET /health` tidak 200, OCRIA dilewati dan
dokumen scan dibaca dengan PaddleOCR (`PADDLE_OCR_URL`) saja. Folder `ocria-service/` tidak
di-commit.

## Knowledge base berversi

Tiga jenis knowledge, masing-masing berversi dengan status `draft → approved → retired` dan satu
versi aktif:

- **bundle**: rule set YAML + extraction KB lc_core (`kb.bundle_version`, `kb.bundle_file`, `kb.rule`)
- **source**: teks UCP 600 / ISBP 745 per pasal/paragraf + embedding (`kb.source_version`, `kb.knowledge_chunk`)
- **master_data**: alias pelabuhan/negara, bentuk badan usaha, satuan, sinonim judul dokumen

Aturan:

- Isi versi yang sudah `approved` dikunci trigger DB; koreksi selalu lewat versi baru. Satu-satunya
  perubahan yang diizinkan adalah re-embedding (teks chunk tidak berubah).
- Setiap job mencatat versi bundle, source, dan master data yang aktif saat dibuat, dan memakai
  versi itu sampai selesai. Job lama tetap bisa dijelaskan dengan versi aslinya.
- Aktivasi versi baru langsung dipakai job berikutnya tanpa restart (cache per versi).
- Upload, approve, activate, dan hapus draft dicatat di `app.audit_event`.

Cara mengubah knowledge:

1. **Halaman Knowledge di UI** (`/admin`): unggah YAML yang diubah (sisanya diambil dari versi
   aktif) atau ZIP lengkap → divalidasi dengan model lc_core → draft + diff vs versi aktif →
   Setujui → Aktifkan. Sumber UCP/ISBP baru (PDF) dan master data (YAML) dengan alur yang sama.
2. **Dari Git**: ubah `knowledge_base/`, lalu jalankan `seed_knowledge.py` dengan `--bundle-version`
   baru. Embedding chunk yang isinya tidak berubah dipakai ulang.

## Pengembangan

```powershell
python -m venv .venv
.venv\Scripts\pip install -e libs/lc_core[dev] -e libs/tm_common -e services/gateway -e services/orchestrator -e services/extractor -e services/validator -e services/summarizer
.venv\Scripts\python -m pytest -q libs services
```

UI dengan hot reload (API diproksikan ke gateway di port 8080):

```powershell
cd ui; npm install; npm run dev
```

## Catatan

- Model LLM (`gpt-oss-120b` via Bedrock) hanya menerima teks; elemen visual (tanda tangan, stempel,
  koreksi tulisan tangan) hanya bisa dinilai jika OCRIA-1 aktif, dan tetap perlu konfirmasi examiner.
- `documents/` berisi sampel nyata nasabah dan tidak boleh di-commit. Teks UCP 600 / ISBP 745
  berlisensi ICC; jangan didistribusikan di luar penggunaan internal.
- MVP tanpa autentikasi; header `X-User` hanya untuk jejak audit.
