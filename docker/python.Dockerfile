# Image Python bersama untuk semua service backend. Build arg SERVICE = nama folder di services/.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TM_DATA_DIR=/data \
    BEDROCK_SESSION_PATH=/app/vendor/bedrock_session.py

WORKDIR /app

# Lapisan dependensi pustaka bersama (jarang berubah) dulu supaya cache build efektif.
COPY libs/lc_core /app/libs/lc_core
COPY libs/tm_common /app/libs/tm_common
RUN pip install /app/libs/lc_core /app/libs/tm_common

ARG SERVICE
COPY services/${SERVICE} /app/services/${SERVICE}
RUN pip install /app/services/${SERVICE}

COPY scripts /app/scripts
COPY knowledge_base /app/knowledge_base

RUN useradd --create-home --uid 1000 app && mkdir -p /data /app/vendor && chown -R app /data
USER app
