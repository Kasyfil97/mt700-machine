-- Edit knowledge per nilai (alur draft -> approve -> aktif).
--
-- Draft dibuat dengan menyalin isi versi lain (base_version), lalu diedit per nilai. Setiap
-- perubahan menaikkan revision (optimistic concurrency: klien mengirim revision yang dilihatnya,
-- server menolak dengan 409 bila sudah berubah). Trigger 001 tetap berlaku: isi hanya boleh
-- berubah selama versi berstatus draft.
--
-- Volume Postgres lama: jalankan manual
--   docker compose exec -T postgres psql -U trade -d trade -f /docker-entrypoint-initdb.d/002_kb_edit.sql

ALTER TABLE kb.bundle_version      ADD COLUMN IF NOT EXISTS base_version TEXT;
ALTER TABLE kb.bundle_version      ADD COLUMN IF NOT EXISTS revision INT NOT NULL DEFAULT 0;
ALTER TABLE kb.bundle_version      ADD COLUMN IF NOT EXISTS updated_by TEXT;
ALTER TABLE kb.bundle_version      ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ;

ALTER TABLE kb.source_version      ADD COLUMN IF NOT EXISTS base_version TEXT;
ALTER TABLE kb.source_version      ADD COLUMN IF NOT EXISTS revision INT NOT NULL DEFAULT 0;
ALTER TABLE kb.source_version      ADD COLUMN IF NOT EXISTS updated_by TEXT;
ALTER TABLE kb.source_version      ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ;

ALTER TABLE kb.master_data_version ADD COLUMN IF NOT EXISTS base_version TEXT;
ALTER TABLE kb.master_data_version ADD COLUMN IF NOT EXISTS revision INT NOT NULL DEFAULT 0;
ALTER TABLE kb.master_data_version ADD COLUMN IF NOT EXISTS updated_by TEXT;
ALTER TABLE kb.master_data_version ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS audit_event_subject ON app.audit_event (subject, at DESC);
