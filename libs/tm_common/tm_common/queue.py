"""Nama antrian arq dan helper enqueue."""

from __future__ import annotations

from arq import create_pool
from arq.connections import ArqRedis, RedisSettings

from tm_common.config import get_settings

Q_ORCHESTRATOR = "q:orchestrator"
Q_EXTRACTOR = "q:extractor"
Q_VALIDATOR = "q:validator"
Q_SUMMARIZER = "q:summarizer"


def redis_settings() -> RedisSettings:
    return RedisSettings.from_dsn(get_settings().redis_url)


async def arq_pool() -> ArqRedis:
    return await create_pool(redis_settings())
