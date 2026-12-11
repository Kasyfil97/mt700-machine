"""Koneksi PostgreSQL (psycopg 3, sync) dan MongoDB (pymongo)."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pymongo import MongoClient
from pymongo.database import Database

from tm_common.config import get_settings

_mongo_lock = threading.Lock()
_mongo_client: MongoClient | None = None

__all__ = ["Jsonb", "pg", "mongo", "pg_fetchall", "pg_fetchone", "pg_execute"]


@contextmanager
def pg(dsn: str | None = None) -> Iterator[psycopg.Connection]:
    """Satu koneksi + transaksi; commit saat keluar tanpa error, rollback jika error."""
    conn = psycopg.connect(dsn or get_settings().pg_dsn, row_factory=dict_row)
    try:
        with conn.transaction():
            yield conn
    finally:
        conn.close()


def pg_fetchall(sql: str, params: Any = None) -> list[dict[str, Any]]:
    with pg() as conn:
        return list(conn.execute(sql, params).fetchall())


def pg_fetchone(sql: str, params: Any = None) -> dict[str, Any] | None:
    with pg() as conn:
        return conn.execute(sql, params).fetchone()


def pg_execute(sql: str, params: Any = None) -> None:
    with pg() as conn:
        conn.execute(sql, params)


def mongo() -> Database:
    global _mongo_client
    settings = get_settings()
    with _mongo_lock:
        if _mongo_client is None:
            _mongo_client = MongoClient(settings.mongo_url, tz_aware=True)
        return _mongo_client[settings.mongo_db]
