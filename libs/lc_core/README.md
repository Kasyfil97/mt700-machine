# lc_core

> Pustaka hasil pemindahan `lc_service` ke monorepo. Endpoint FastAPI, Entra auth, dan batas upload di bawah
> sudah tidak ada di sini (diganti `services/gateway`); bagian tentang tahap 1/2, kontrak LC efektif,
> pemetaan 46A/47A, dan knowledge base tetap berlaku.


Service FastAPI tanpa state yang mengubah PDF Copy SWIFT Incoming (MT700, dengan MT707 opsional)
menjadi LC efektif bertanda tangan, lalu menjadi JSON requirement per dokumen (Invoice, Bill of
Lading, Certificate of Origin) berdasarkan rule set di `knowledge_base/`.

## Alur

| Alur | Endpoint | Peran (app role) | Input | Output |
|---|---|---|---|---|
| Tahap 1 | `POST /v1/tahap1` | `LcService.Tahap1` | multipart: `files` (satu atau lebih PDF), `status_amandemen` opsional (JSON) | Kontrak LC efektif (`effective_lc/1`) bertanda tangan HMAC, plus blok `audit` |
| Tahap 2 | `POST /v1/tahap2` | `LcService.Tahap2` | `application/json`: kontrak dari Tahap 1 (boleh dengan koreksi manual) | `RequirementsResult` (`requirements/1`) plus blok `audit` |
| Gabungan | `POST /v1/gabungan` | `LcService.Gabungan` | sama dengan Tahap 1 | `{"tahap1", "tahap2", "stage2_error", "audit"}`. Jika Tahap 2 gagal, hasil Tahap 1 tetap dikembalikan dan error ada di `stage2_error`. |
| Reload KB | `POST /v1/admin/kb/reload` | `LcService.Admin` | tanpa body | Ringkasan snapshot KB baru. Jika gagal: 422 dan snapshot lama tetap aktif. |
| Health | `GET /health` | tanpa autentikasi | | Versi service dan snapshot KB aktif |

- Tahap 1 mengekstrak dan memvalidasi pesan SWIFT, menerapkan amandemen, lalu menandatangani
  kontrak LC efektif.
- Tahap 2 memverifikasi tanda tangan, memetakan klausul 46A/47A ke instance dokumen (rule dulu,
  LLM sebagai fallback), lalu menyusun poin cek per dokumen beserta status kelengkapan.
  Kontrak yang tanda tangannya tidak cocok tetap diproses, tetapi berstatus
  `belum_terverifikasi`.
- Error dikembalikan sebagai `application/problem+json` dengan `code` yang stabil dan `trace_id`.
  Setiap respons membawa header `X-Trace-ID`.

## Prasyarat Entra ID

Token divalidasi sebagai access token Entra ID v2 untuk grant client credentials.

1. App registration service memakai access token versi 2: set `requestedAccessTokenVersion: 2`
   di manifest (`api.requestedAccessTokenVersion`).
2. Tambahkan klaim opsional `idtyp` pada access token. Service hanya menerima `idtyp=app`.
3. Definisikan app role `LcService.Tahap1`, `LcService.Tahap2`, `LcService.Gabungan`, dan
   `LcService.Admin`. Berikan role langsung ke service principal setiap aplikasi pemanggil
   (bukan lewat grup).
4. Daftarkan client ID setiap pemanggil di allowlist `azp` (`LC_ENTRA_ALLOWED_AZP`).

Token v1 (issuer `sts.windows.net`, klaim `appid`, tanpa `idtyp`) ditolak. Tanpa langkah 1 dan 2,
semua pemanggil akan ditolak.

## Variabel environment

Service (`lc_service/config.py`, prefiks `LC_`, juga dibaca dari `.env`):

| Variabel | Keterangan |
|---|---|
| `LC_ENVIRONMENT` | `local`, `test`, `production`, dan seterusnya. Di luar `local`, kunci HMAC dan konfigurasi Entra wajib diisi. |
| `LC_LOG_LEVEL` | Level log. |
| `LC_KB_DIR` | Folder knowledge base (berisi `extraction/` dan `rulesets/`). |
| `LC_AUTH_DISABLED` | Mematikan autentikasi. Hanya diizinkan jika `LC_ENVIRONMENT=local`. |
| `LC_ENTRA_TENANT_ID` | Tenant Entra ID. |
| `LC_ENTRA_AUDIENCE` | Audience token (client ID / App ID URI service). |
| `LC_ENTRA_ALLOWED_AZP` | Allowlist client ID pemanggil, dipisah koma. |
| `LC_HMAC_KEY_ID`, `LC_HMAC_KEY` | Kunci tanda tangan kontrak saat ini (minimal 32 byte). Di lokal tanpa kunci, service memakai kunci sementara per proses. |
| `LC_HMAC_PREVIOUS_KEY_ID`, `LC_HMAC_PREVIOUS_KEY` | Kunci sebelumnya, hanya untuk verifikasi selama masa rotasi. |
| `LC_MAX_FILE_BYTES`, `LC_MAX_FILES`, `LC_MAX_TOTAL_BYTES`, `LC_MAX_PAGES_PER_FILE` | Batas upload Tahap 1 dan Gabungan. Jika dilampaui, respons 413. |
| `LC_MAX_STAGE2_BODY_BYTES` | Batas body Tahap 2. |
| `LC_MAX_PENDING_AMENDMENTS` | Batas amandemen berstatus pending. |
| `LC_PARSE_TIMEOUT_SECONDS`, `LC_WORKER_MEMORY_LIMIT_MB` | Timeout dan batas memori worker PDF. |
| `LC_LLM_CALL_TIMEOUT_SECONDS`, `LC_LLM_TOTAL_BUDGET_SECONDS`, `LC_LLM_MAX_TOKENS`, `LC_LLM_CONFIDENCE_THRESHOLD`, `LC_LLM_RETRY_AFTER_SECONDS` | Anggaran dan ambang classifier LLM. |

Classifier LLM (`lc_service/llm/bedrock_session.py`, federasi Entra ID → AWS STS → Bedrock):

| Variabel | Keterangan |
|---|---|
| `AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET` | Kredensial client credentials untuk token federasi. |
| `AWS_ROLE_ARN_BRIDGE`, `AWS_ROLE_ARN_TARGET` | Role bridge (web identity) dan role target (akun Bedrock). |
| `AWS_REGION` | Region Bedrock. Opsional, ada default. |
| `BEDROCK_MODEL_ID` | Model ID. Opsional, ada default. |

Session Bedrock dibuat secara lazy pada pemanggilan pertama, tidak saat start. Jika variabel
belum diisi atau federasi gagal, LLM dianggap tidak tersedia: klausul yang membutuhkan LLM
ditandai `perlu_review`, dan Tahap 1 tetap berjalan.

Jangan commit `.env` atau `bedrock_session.py` di root repo. Keduanya sudah tercantum di
`.gitignore`.

## Menjalankan lokal

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"

$env:LC_ENVIRONMENT = "local"
$env:LC_AUTH_DISABLED = "true"
.venv\Scripts\python -m uvicorn lc_service.main:create_app --factory --port 8000
```

Contoh panggilan (lokal, tanpa token):

```powershell
curl.exe -F "files=@swift.pdf;type=application/pdf" http://localhost:8000/v1/gabungan
```

Dokumentasi OpenAPI tersedia di `http://localhost:8000/docs`.

## Test

```powershell
.venv\Scripts\python -m pytest
```

Seluruh suite berjalan sekitar 4 menit. Test integrasi pada sampel asli di
`documents/Sampel Dokumen Eksplorasi/` otomatis dilewati jika folder itu tidak ada. Folder itu
di-gitignore.

Golden test (`tests/integration/test_golden_samples.py`) membandingkan output alur gabungan
kesepuluh sampel dengan `tests/golden/samples/<folder sampel>.json`. Field volatil seperti
`request_id`, `timestamp`, dan `submitted_by` dibuang sebelum dibandingkan. Golden berisi data
nasabah, sehingga folder ini di-gitignore dan tidak boleh di-commit. Untuk membuat atau
memperbarui golden:

```powershell
$env:LC_UPDATE_GOLDEN = "1"
.venv\Scripts\python -m pytest tests/integration/test_golden_samples.py
Remove-Item Env:LC_UPDATE_GOLDEN
```

Setelah regenerasi, review perubahannya sebelum dipakai sebagai acuan baru.

Bahan validasi untuk examiner ada di `docs/validation/`:

- `examiner-notes-trace.md` memetakan discrepancy di catatan examiner ke poin cek. Isinya
  diuji oleh `tests/integration/test_examiner_notes_trace.py`.
- `sample-01-mt700-sheet-differences.md` mencatat selisih sheet "MT 700" dengan hasil parse PDF.

## Knowledge base

```
knowledge_base/
  extraction/              # versi KB ekstraksi (manifest.yaml)
    manifest.yaml
    documents.yaml         # jenis dokumen dan judul yang dikenali
    patterns.yaml          # pola regex (disebut khusus, tautan 47A, dan sejenisnya)
    synonyms.yaml
    normalization.yaml
    prompts.yaml           # prompt classifier LLM (berversi)
  rulesets/
    2026.1/
      manifest.yaml        # versi, status (draft/approved), approver, applicable_rules
      invoice.yaml
      bill_of_lading.yaml
      certificate_of_origin.yaml
```

- Rule set dipilih berdasarkan field 40E (applicable rules) LC. Jika tidak ada rule set yang cocok,
  respons 422 `rule_set_tidak_ditemukan`. Pada alur gabungan, error ini masuk ke `stage2_error`.
- Setelah KB diubah, panggil `POST /v1/admin/kb/reload` (peran `LcService.Admin`). KB baru
  divalidasi lebih dulu. Jika tidak valid, snapshot lama tetap dipakai. Request yang sedang
  berjalan tetap memakai snapshot saat request itu dimulai. Versi dan hash snapshot tercatat di
  `audit.versions` setiap respons.
- `scripts/draft_mapping_from_xlsx.py` membuat draf rule set dari spreadsheet Mapping Rules.
  Hasilnya perlu dikurasi manual.

## Catatan dan batasan

- **Layout MT707 belum terverifikasi.** Parser amandemen hanya diuji dengan fixture sintetis
  (`tests/fixtures/synthetic/mt707/`). Sampel MT707 nyata perlu diminta ke trade ops sebelum rilis.
- **Batas memori worker di Linux belum diuji.** Jalur `RLIMIT_AS` untuk POSIX belum pernah
  dijalankan. Pengembangan dan test berjalan di Windows (Job Object).
- **Rule set 2026.1 masih draft.** Sitasi pasal dan sebagian tag yang bertanda
  `disusun_manual: true` wajib direview trade ops. Setelah review, isi `approver` dan ubah
  `status` ke `approved`. Status draft terlihat di cap versi setiap output.
- **LLM menerima teks klausul apa adanya.** Teks klausul 46A/47A dikirim tanpa masking ke Bedrock
  (region ap-southeast-3), sesuai keputusan pengguna. Teks klausul tidak pernah ditulis ke log.
