"""Akses tabel app.job / app.job_step / app.job_file."""

from __future__ import annotations

from typing import Any

from tm_common.db import Jsonb, pg, pg_fetchall, pg_fetchone
from tm_common.schemas import STEPS


def create_job(*, reference: str | None, created_by: str, versions: dict[str, Any],
               presentation_date: str | None = None) -> dict[str, Any]:
    with pg() as conn:
        job = conn.execute(
            "INSERT INTO app.job (reference, created_by, bundle_version, source_versions, master_data_version, "
            "presentation_date) VALUES (%s, %s, %s, %s, %s, COALESCE(%s::date, CURRENT_DATE)) RETURNING *",
            (reference, created_by, versions.get("bundle"), Jsonb(versions.get("sources", {})),
             versions.get("master_data"), presentation_date),
        ).fetchone()
        for step in STEPS:
            conn.execute("INSERT INTO app.job_step (job_id, step) VALUES (%s, %s)", (job["id"], step))
    return job


def add_file(job_id: str, *, file_id: str, role: str, declared_type: str | None, file_name: str,
             storage_path: str, size_bytes: int, sha256: str) -> None:
    with pg() as conn:
        conn.execute(
            "INSERT INTO app.job_file (id, job_id, role, declared_type, file_name, storage_path, size_bytes, sha256) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (file_id, job_id, role, declared_type, file_name, storage_path, size_bytes, sha256),
        )


def get_job(job_id: str) -> dict[str, Any] | None:
    return pg_fetchone("SELECT * FROM app.job WHERE id = %s", (job_id,))


def job_files(job_id: str) -> list[dict[str, Any]]:
    return pg_fetchall("SELECT * FROM app.job_file WHERE job_id = %s ORDER BY role DESC, created_at, file_name",
                       (job_id,))


def job_steps(job_id: str) -> list[dict[str, Any]]:
    rows = pg_fetchall("SELECT * FROM app.job_step WHERE job_id = %s", (job_id,))
    order = {s: i for i, s in enumerate(STEPS)}
    return sorted(rows, key=lambda r: order.get(r["step"], 99))


def list_jobs(limit: int = 50) -> list[dict[str, Any]]:
    return pg_fetchall(
        "SELECT j.*, (SELECT count(*) FROM app.job_file f WHERE f.job_id = j.id) AS file_count "
        "FROM app.job j ORDER BY created_at DESC LIMIT %s", (limit,))


def set_job_status(job_id: str, status: str, error: str | None = None) -> None:
    extra = {"RUNNING": ", started_at = COALESCE(started_at, now())",
             "DONE": ", finished_at = now()", "FAILED": ", finished_at = now()"}.get(status, "")
    with pg() as conn:
        conn.execute(f"UPDATE app.job SET status = %s, error = %s{extra} WHERE id = %s", (status, error, job_id))


def set_step(job_id: str, step: str, status: str, *, detail: dict[str, Any] | None = None,
             error: str | None = None) -> None:
    sets = ["status = %s", "error = %s"]
    params: list[Any] = [status, error]
    if status == "RUNNING":
        sets.append("started_at = now()")
        sets.append("finished_at = NULL")
    if status in {"DONE", "FAILED", "SKIPPED"}:
        sets.append("finished_at = now()")
    if detail is not None:
        sets.append("detail = %s")
        params.append(Jsonb(detail))
    with pg() as conn:
        conn.execute(f"UPDATE app.job_step SET {', '.join(sets)} WHERE job_id = %s AND step = %s",
                     (*params, job_id, step))
