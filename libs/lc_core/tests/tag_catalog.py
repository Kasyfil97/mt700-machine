"""Katalog tag SWIFT dari knowledge base repo (``knowledge_base/extraction/tag_catalog.yaml``)."""

from __future__ import annotations

from pathlib import Path

from lc_core.kb.loader import load_yaml_file
from lc_core.kb.models import TagCatalog

TAG_CATALOG_FILE = Path(__file__).resolve().parents[3] / "knowledge_base" / "extraction" / "tag_catalog.yaml"

CATALOG = TagCatalog.model_validate(load_yaml_file(TAG_CATALOG_FILE)).message_types
