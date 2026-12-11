-- Skema awal trade-machine. Dijalankan otomatis oleh image postgres saat volume masih kosong.
-- Perubahan skema berikutnya: tambahkan file 00N_*.sql baru (dan jalankan manual pada volume lama).

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE SCHEMA IF NOT EXISTS app;
CREATE SCHEMA IF NOT EXISTS kb;

-- =====================================================================================
-- KNOWLEDGE (berversi, immutable setelah approved)
-- =====================================================================================

-- Status siklus hidup sebuah versi knowledge.
--   draft    : masih bisa diubah/dihapus, belum dipakai job
--   approved : sudah direview, isinya terkunci, siap diaktifkan
--   retired  : pernah aktif/approved, digantikan versi lain (tetap disimpan untuk audit)
CREATE TYPE kb.version_status AS ENUM ('draft', 'approved', 'retired');

-- Bundle rule set + extraction KB (isi folder knowledge_base/rulesets dan /extraction).
-- lc_core memuat bundle ini sebagai folder; tabel kb.rule adalah turunan untuk query/UI/diff.
CREATE TABLE kb.bundle_version (
    id              BIGSERIAL PRIMARY KEY,
    version         TEXT NOT NULL UNIQUE,
    status          kb.version_status NOT NULL DEFAULT 'draft',
    is_active       BOOLEAN NOT NULL DEFAULT FALSE,
    description     TEXT,
    content_sha256  TEXT NOT NULL,
    created_by      TEXT NOT NULL DEFAULT 'system',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    approved_by     TEXT,
    approved_at     TIMESTAMPTZ,
    activated_at    TIMESTAMPTZ,
    CHECK (NOT is_active OR status = 'approved')
);
CREATE UNIQUE INDEX bundle_version_one_active ON kb.bundle_version ((TRUE)) WHERE is_active;

CREATE TABLE kb.bundle_file (
    bundle_id   BIGINT NOT NULL REFERENCES kb.bundle_version(id) ON DELETE CASCADE,
    path        TEXT NOT NULL,            -- relatif terhadap root KB, mis. rulesets/2026.1/invoice.yaml
    content     TEXT NOT NULL,
    sha256      TEXT NOT NULL,
    PRIMARY KEY (bundle_id, path)
);

CREATE TABLE kb.rule (
    bundle_id        BIGINT NOT NULL REFERENCES kb.bundle_version(id) ON DELETE CASCADE,
    ruleset_version  TEXT NOT NULL,       -- versi rule set di manifest (mis. 2026.1)
    document_type    TEXT NOT NULL,
    rule_code        TEXT NOT NULL,
    item             TEXT NOT NULL,
    check_type       TEXT NOT NULL,
    mandatory        BOOLEAN NOT NULL,
    source_tags      TEXT[] NOT NULL DEFAULT '{}',
    rule_text        JSONB NOT NULL,      -- {"disebut": ..., "tidak_disebut": ...}
    reject_condition TEXT,
    citation         TEXT,
    citation_refs    TEXT[] NOT NULL DEFAULT '{}',  -- mis. {UCP600-18, ISBP745-C1}
    PRIMARY KEY (bundle_id, ruleset_version, rule_code)
);

-- Sumber normatif (UCP 600, ISBP 745, ...). Satu versi aktif per source_code.
CREATE TABLE kb.source_version (
    id              BIGSERIAL PRIMARY KEY,
    source_code     TEXT NOT NULL,        -- UCP600 | ISBP745 | ...
    version         TEXT NOT NULL,
    title           TEXT NOT NULL,
    status          kb.version_status NOT NULL DEFAULT 'draft',
    is_active       BOOLEAN NOT NULL DEFAULT FALSE,
    file_name       TEXT,
    file_sha256     TEXT NOT NULL,
    embed_model     TEXT,
    created_by      TEXT NOT NULL DEFAULT 'system',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    approved_by     TEXT,
    approved_at     TIMESTAMPTZ,
    activated_at    TIMESTAMPTZ,
    UNIQUE (source_code, version),
    CHECK (NOT is_active OR status = 'approved')
);
CREATE UNIQUE INDEX source_version_one_active ON kb.source_version (source_code) WHERE is_active;

CREATE TABLE kb.knowledge_chunk (
    id               BIGSERIAL PRIMARY KEY,
    source_version_id BIGINT NOT NULL REFERENCES kb.source_version(id) ON DELETE CASCADE,
    article_ref      TEXT NOT NULL,       -- mis. UCP600-18, ISBP745-C1
    heading          TEXT,
    ordinal          INT NOT NULL,
    text             TEXT NOT NULL,
    content_sha256   TEXT NOT NULL,
    embed_model      TEXT,
    embedding        vector(1024)         -- EMBED_DIM (bge-m3 = 1024)
);
CREATE INDEX knowledge_chunk_ref ON kb.knowledge_chunk (article_ref);
CREATE INDEX knowledge_chunk_source ON kb.knowledge_chunk (source_version_id);
CREATE INDEX knowledge_chunk_embedding ON kb.knowledge_chunk USING hnsw (embedding vector_cosine_ops);

-- Master data (alias pelabuhan, bentuk badan usaha, satuan, sinonim judul dokumen).
CREATE TABLE kb.master_data_version (
    id              BIGSERIAL PRIMARY KEY,
    version         TEXT NOT NULL UNIQUE,
    status          kb.version_status NOT NULL DEFAULT 'draft',
    is_active       BOOLEAN NOT NULL DEFAULT FALSE,
    description     TEXT,
    content_sha256  TEXT NOT NULL,
    created_by      TEXT NOT NULL DEFAULT 'system',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    approved_by     TEXT,
    approved_at     TIMESTAMPTZ,
    activated_at    TIMESTAMPTZ,
    CHECK (NOT is_active OR status = 'approved')
);
CREATE UNIQUE INDEX master_data_version_one_active ON kb.master_data_version ((TRUE)) WHERE is_active;

CREATE TABLE kb.master_data (
    version_id  BIGINT NOT NULL REFERENCES kb.master_data_version(id) ON DELETE CASCADE,
    category    TEXT NOT NULL,            -- port_alias | company_suffix | unit | doc_title_synonym
    key         TEXT NOT NULL,
    value       JSONB NOT NULL,
    PRIMARY KEY (version_id, category, key)
);

-- ---- Penguncian isi versi non-draft --------------------------------------------------

-- Header versi: setelah keluar dari draft, isi (versi, hash, deskripsi) tidak boleh berubah;
-- yang boleh berubah hanya status/approval/aktivasi. Versi non-draft tidak boleh dihapus.
CREATE FUNCTION kb.guard_version_header() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF OLD.status <> 'draft' THEN
            RAISE EXCEPTION 'versi % (%) sudah %, tidak boleh dihapus', OLD.version, TG_TABLE_NAME, OLD.status;
        END IF;
        RETURN OLD;
    END IF;
    IF OLD.status <> 'draft' AND (NEW.version IS DISTINCT FROM OLD.version
                                  OR NEW.content_sha256 IS DISTINCT FROM OLD.content_sha256) THEN
        RAISE EXCEPTION 'versi % (%) sudah %, isinya terkunci', OLD.version, TG_TABLE_NAME, OLD.status;
    END IF;
    IF OLD.status = 'retired' AND NEW.status <> 'retired' THEN
        RAISE EXCEPTION 'versi % (%) sudah retired', OLD.version, TG_TABLE_NAME;
    END IF;
    IF OLD.status = 'approved' AND NEW.status = 'draft' THEN
        RAISE EXCEPTION 'versi % (%) sudah approved, tidak bisa kembali ke draft', OLD.version, TG_TABLE_NAME;
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION kb.guard_source_header() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF OLD.status <> 'draft' THEN
            RAISE EXCEPTION 'sumber %/% sudah %, tidak boleh dihapus', OLD.source_code, OLD.version, OLD.status;
        END IF;
        RETURN OLD;
    END IF;
    IF OLD.status <> 'draft' AND (NEW.version IS DISTINCT FROM OLD.version
                                  OR NEW.file_sha256 IS DISTINCT FROM OLD.file_sha256
                                  OR NEW.source_code IS DISTINCT FROM OLD.source_code) THEN
        RAISE EXCEPTION 'sumber %/% sudah %, isinya terkunci', OLD.source_code, OLD.version, OLD.status;
    END IF;
    IF OLD.status = 'retired' AND NEW.status <> 'retired' THEN
        RAISE EXCEPTION 'sumber %/% sudah retired', OLD.source_code, OLD.version;
    END IF;
    IF OLD.status = 'approved' AND NEW.status = 'draft' THEN
        RAISE EXCEPTION 'sumber %/% sudah approved', OLD.source_code, OLD.version;
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER bundle_version_guard BEFORE UPDATE OR DELETE ON kb.bundle_version
    FOR EACH ROW EXECUTE FUNCTION kb.guard_version_header();
CREATE TRIGGER master_data_version_guard BEFORE UPDATE OR DELETE ON kb.master_data_version
    FOR EACH ROW EXECUTE FUNCTION kb.guard_version_header();
CREATE TRIGGER source_version_guard BEFORE UPDATE OR DELETE ON kb.source_version
    FOR EACH ROW EXECUTE FUNCTION kb.guard_source_header();

-- Baris isi (file, rule, chunk, master data) hanya boleh ditulis selama versi induk masih draft.
-- Pengecualian: kolom embedding chunk boleh diisi ulang (re-embedding) tanpa mengubah teks.
CREATE FUNCTION kb.guard_child_rows() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    parent_status kb.version_status;
    parent_id BIGINT;
BEGIN
    IF TG_OP = 'DELETE' THEN
        parent_id := CASE TG_ARGV[0]
            WHEN 'bundle' THEN (to_jsonb(OLD) ->> 'bundle_id')::BIGINT
            WHEN 'source' THEN (to_jsonb(OLD) ->> 'source_version_id')::BIGINT
            ELSE (to_jsonb(OLD) ->> 'version_id')::BIGINT END;
    ELSE
        parent_id := CASE TG_ARGV[0]
            WHEN 'bundle' THEN (to_jsonb(NEW) ->> 'bundle_id')::BIGINT
            WHEN 'source' THEN (to_jsonb(NEW) ->> 'source_version_id')::BIGINT
            ELSE (to_jsonb(NEW) ->> 'version_id')::BIGINT END;
    END IF;

    IF TG_ARGV[0] = 'bundle' THEN
        SELECT status INTO parent_status FROM kb.bundle_version WHERE id = parent_id;
    ELSIF TG_ARGV[0] = 'source' THEN
        SELECT status INTO parent_status FROM kb.source_version WHERE id = parent_id;
    ELSE
        SELECT status INTO parent_status FROM kb.master_data_version WHERE id = parent_id;
    END IF;

    -- Induk sudah terhapus (cascade dari versi draft) -> izinkan.
    IF parent_status IS NULL OR parent_status = 'draft' THEN
        RETURN COALESCE(NEW, OLD);
    END IF;

    IF TG_OP = 'UPDATE' AND TG_TABLE_NAME = 'knowledge_chunk' THEN
        -- re-embedding saja: teks, rujukan, dan hash tidak boleh berubah
        IF to_jsonb(NEW) - ARRAY['embedding', 'embed_model'] = to_jsonb(OLD) - ARRAY['embedding', 'embed_model'] THEN
            RETURN NEW;
        END IF;
    END IF;

    RAISE EXCEPTION 'isi % terkunci: versi induk berstatus %', TG_TABLE_NAME, parent_status;
END $$;

CREATE TRIGGER bundle_file_guard BEFORE INSERT OR UPDATE OR DELETE ON kb.bundle_file
    FOR EACH ROW EXECUTE FUNCTION kb.guard_child_rows('bundle');
CREATE TRIGGER rule_guard BEFORE INSERT OR UPDATE OR DELETE ON kb.rule
    FOR EACH ROW EXECUTE FUNCTION kb.guard_child_rows('bundle');
CREATE TRIGGER knowledge_chunk_guard BEFORE INSERT OR UPDATE OR DELETE ON kb.knowledge_chunk
    FOR EACH ROW EXECUTE FUNCTION kb.guard_child_rows('source');
CREATE TRIGGER master_data_guard BEFORE INSERT OR UPDATE OR DELETE ON kb.master_data
    FOR EACH ROW EXECUTE FUNCTION kb.guard_child_rows('master');

-- =====================================================================================
-- APLIKASI (job, tahap, file, rule plan, audit)
-- =====================================================================================

CREATE TABLE app.job (
    id                   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    status               TEXT NOT NULL DEFAULT 'QUEUED',  -- QUEUED|RUNNING|DONE|FAILED
    reference            TEXT,                            -- nomor LC / referensi analis
    created_by           TEXT NOT NULL DEFAULT 'analis',
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at           TIMESTAMPTZ,
    finished_at          TIMESTAMPTZ,
    presentation_date    DATE NOT NULL DEFAULT CURRENT_DATE,
    -- versi knowledge yang dibekukan saat job dibuat
    bundle_version       TEXT,
    source_versions      JSONB NOT NULL DEFAULT '{}'::jsonb,  -- {"UCP600": "2007", ...}
    master_data_version  TEXT,
    error                TEXT
);
CREATE INDEX job_created_at ON app.job (created_at DESC);

CREATE TABLE app.job_file (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id          UUID NOT NULL REFERENCES app.job(id) ON DELETE CASCADE,
    role            TEXT NOT NULL,          -- LC | DOCUMENT
    declared_type   TEXT,                   -- tipe yang dipilih user (opsional)
    file_name       TEXT NOT NULL,
    storage_path    TEXT NOT NULL,
    size_bytes      BIGINT NOT NULL,
    sha256          TEXT NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX job_file_job ON app.job_file (job_id);

CREATE TABLE app.job_step (
    job_id       UUID NOT NULL REFERENCES app.job(id) ON DELETE CASCADE,
    step         TEXT NOT NULL,             -- extract_lc | extract_docs | rule_plan | vertical | horizontal | summarize
    status       TEXT NOT NULL DEFAULT 'PENDING',  -- PENDING|RUNNING|DONE|FAILED|SKIPPED
    detail       JSONB NOT NULL DEFAULT '{}'::jsonb,
    started_at   TIMESTAMPTZ,
    finished_at  TIMESTAMPTZ,
    error        TEXT,
    PRIMARY KEY (job_id, step)
);

CREATE TABLE app.rule_plan (
    job_id          UUID PRIMARY KEY REFERENCES app.job(id) ON DELETE CASCADE,
    bundle_version  TEXT NOT NULL,
    plan            JSONB NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE app.audit_event (
    id          BIGSERIAL PRIMARY KEY,
    at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    actor       TEXT NOT NULL,
    action      TEXT NOT NULL,
    subject     TEXT NOT NULL,
    detail      JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX audit_event_at ON app.audit_event (at DESC);
