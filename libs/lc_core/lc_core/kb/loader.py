"""Loader knowledge base dari YAML.

Struktur folder (``root``)::

    rulesets/<versi>/manifest.yaml       # RuleSetManifest; nama folder == version
    rulesets/<versi>/<dokumen>.yaml      # DocumentRules, satu file per jenis dokumen
    extraction/manifest.yaml             # ExtractionManifest
    extraction/documents.yaml            # DocumentCatalog
    extraction/synonyms.yaml             # SynonymTable
    extraction/patterns.yaml             # PatternSet
    extraction/normalization.yaml        # Normalization
    extraction/prompts.yaml              # PromptCatalog

YAML dibaca dengan ruamel.yaml (YAML 1.2, safe, pure) yang menolak key ganda. Skalar
float tidak dikonversi: teks aslinya dipertahankan sebagai string, sehingga versi
``1.10`` tetap ``"1.10"`` (KB memang tidak punya field float). List menjadi tuple supaya
model strict/frozen bisa memvalidasinya. Hash sha256 dihitung dari byte file yang sama
yang di-parse.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError
from ruamel.yaml import YAML
from ruamel.yaml.constructor import DuplicateKeyError, SafeConstructor
from ruamel.yaml.error import MarkedYAMLError, YAMLError

from lc_core.kb.errors import KBLoadError
from lc_core.kb.models import (
    DocumentCatalog,
    DocumentRules,
    ExtractionKnowledge,
    ExtractionManifest,
    KBSnapshot,
    Normalization,
    PatternSet,
    PromptCatalog,
    RuleSet,
    RuleSetManifest,
    SynonymTable,
    TagCatalog,
)

RULESETS_DIR = "rulesets"
EXTRACTION_DIR = "extraction"
MANIFEST_FILE = "manifest.yaml"
YAML_SUFFIX = ".yaml"

EXTRACTION_FILES: dict[str, tuple[str, type[BaseModel]]] = {
    "manifest": ("manifest.yaml", ExtractionManifest),
    "documents": ("documents.yaml", DocumentCatalog),
    "synonyms": ("synonyms.yaml", SynonymTable),
    "patterns": ("patterns.yaml", PatternSet),
    "normalization": ("normalization.yaml", Normalization),
    "prompts": ("prompts.yaml", PromptCatalog),
    "tag_catalog": ("tag_catalog.yaml", TagCatalog),
}

M = TypeVar("M", bound=BaseModel)


class _KBConstructor(SafeConstructor):
    """Konstruktor safe yang mempertahankan teks asli skalar float."""


def _construct_float_as_text(constructor: SafeConstructor, node: Any) -> str:
    return str(constructor.construct_scalar(node))


_KBConstructor.add_constructor("tag:yaml.org,2002:float", _construct_float_as_text)


def _new_yaml() -> YAML:
    yaml = YAML(typ="safe", pure=True)
    yaml.Constructor = _KBConstructor
    yaml.allow_duplicate_keys = False
    return yaml


def _freeze(value: Any) -> Any:
    if isinstance(value, list):
        return tuple(_freeze(v) for v in value)
    if isinstance(value, dict):
        return {k: _freeze(v) for k, v in value.items()}
    return value


def _location(path: Path, exc: MarkedYAMLError) -> str:
    mark = exc.problem_mark or exc.context_mark
    if mark is None:
        return str(path)
    return f"{path}:{mark.line + 1}:{mark.column + 1}"


def parse_yaml_bytes(data: bytes, path: Path) -> Any:
    """Parse byte YAML menjadi struktur Python (dict/tuple/skalar). ``path`` hanya untuk pesan."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise KBLoadError([f"{path}: bukan UTF-8 yang valid (byte {exc.start})"]) from None
    try:
        loaded = _new_yaml().load(text)
    except DuplicateKeyError as exc:
        raise KBLoadError([f"{_location(path, exc)}: key ganda: {exc.problem}"]) from None
    except MarkedYAMLError as exc:
        raise KBLoadError([f"{_location(path, exc)}: YAML tidak valid: {exc.problem}"]) from None
    except YAMLError as exc:
        raise KBLoadError([f"{path}: YAML tidak valid: {exc}"]) from None
    return _freeze(loaded)


def load_yaml_file(path: Path) -> Any:
    """Baca dan parse satu file YAML KB."""
    return parse_yaml_bytes(_read_bytes(path), path)


def _read_bytes(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        raise KBLoadError([f"{path}: file tidak ditemukan"]) from None
    except OSError as exc:
        raise KBLoadError([f"{path}: tidak bisa dibaca ({exc.strerror})"]) from None


def _validation_issues(prefix: str, exc: ValidationError) -> list[str]:
    issues = []
    for err in exc.errors(include_input=False, include_url=False):
        loc = ".".join(str(p) for p in err["loc"])
        issues.append(f"{prefix}: {loc}: {err['msg']}" if loc else f"{prefix}: {err['msg']}")
    return issues


def _validate(model: type[M], data: Any, prefix: str) -> M:
    if not isinstance(data, dict):
        kind = "kosong" if data is None else f"berisi {type(data).__name__}"
        raise KBLoadError([f"{prefix}: isi file harus berupa mapping, bukan {kind}"])
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise KBLoadError(_validation_issues(prefix, exc)) from None


def _build(factory: Callable[[], M], prefix: str) -> M:
    try:
        return factory()
    except ValidationError as exc:
        raise KBLoadError(_validation_issues(prefix, exc)) from None


class _Hasher:
    def __init__(self) -> None:
        self._h = hashlib.sha256()

    def add(self, name: str, data: bytes) -> None:
        encoded = name.encode("utf-8")
        for part in (encoded, data):
            self._h.update(len(part).to_bytes(8, "big"))
            self._h.update(part)

    def hexdigest(self) -> str:
        return self._h.hexdigest()


def _yaml_files(directory: Path) -> list[Path]:
    if not directory.is_dir():
        raise KBLoadError([f"{directory}: folder tidak ditemukan"])
    stray = sorted(p.name for p in directory.iterdir() if p.is_file() and p.suffix.lower() == ".yml")
    if stray:
        raise KBLoadError([f"{directory}: pakai ekstensi .yaml, bukan .yml: {stray}"])
    return sorted(p for p in directory.iterdir() if p.is_file() and p.suffix == YAML_SUFFIX)


def load_rule_set(directory: Path) -> RuleSet:
    """Muat satu versi rule set dari ``rulesets/<versi>/``."""
    directory = Path(directory)
    files = _yaml_files(directory)
    if not any(p.name == MANIFEST_FILE for p in files):
        raise KBLoadError([f"{directory / MANIFEST_FILE}: file tidak ditemukan"])
    hasher = _Hasher()
    issues: list[str] = []
    manifest: RuleSetManifest | None = None
    documents: list[DocumentRules] = []
    for path in files:
        data = _read_bytes(path)
        hasher.add(path.name, data)
        try:
            parsed = parse_yaml_bytes(data, path)
            if path.name == MANIFEST_FILE:
                manifest = _validate(RuleSetManifest, parsed, str(path))
            else:
                documents.append(_validate(DocumentRules, parsed, str(path)))
        except KBLoadError as exc:
            issues.extend(exc.issues)
    if issues:
        raise KBLoadError(issues)
    assert manifest is not None
    if manifest.version != directory.name:
        raise KBLoadError(
            [f"{directory / MANIFEST_FILE}: version '{manifest.version}' harus sama dengan nama folder '{directory.name}'"]
        )
    if not documents:
        raise KBLoadError([f"{directory}: rule set tidak punya file dokumen"])
    sha = hasher.hexdigest()
    return _build(
        lambda: RuleSet(manifest=manifest, documents=tuple(documents), content_sha256=sha), str(directory)
    )


def load_extraction(directory: Path) -> ExtractionKnowledge:
    """Muat knowledge ekstraksi dari ``extraction/``. Ketujuh file wajib ada, tidak boleh ada file lain."""
    directory = Path(directory)
    files = {p.name: p for p in _yaml_files(directory)}
    expected = {name for name, _ in EXTRACTION_FILES.values()}
    issues = [f"{directory / name}: file tidak ditemukan" for name in sorted(expected - files.keys())]
    issues += [f"{directory / name}: file tidak dikenal" for name in sorted(files.keys() - expected)]
    if issues:
        raise KBLoadError(issues)
    raw = {name: _read_bytes(path) for name, path in sorted(files.items())}
    hasher = _Hasher()
    for name, data in raw.items():
        hasher.add(name, data)
    parts: dict[str, BaseModel] = {}
    for key, (name, model) in EXTRACTION_FILES.items():
        path = files[name]
        try:
            parts[key] = _validate(model, parse_yaml_bytes(raw[name], path), str(path))
        except KBLoadError as exc:
            issues.extend(exc.issues)
    if issues:
        raise KBLoadError(issues)
    sha = hasher.hexdigest()
    return _build(lambda: ExtractionKnowledge(**parts, content_sha256=sha), str(directory))  # type: ignore[arg-type]


def load_kb(root: Path, *, now: datetime | None = None) -> KBSnapshot:
    """Muat dan validasi pasangan snapshot (semua rule set + knowledge ekstraksi) dari ``root``.

    Melempar ``KBLoadError`` berisi semua masalah yang ditemukan; tidak ada hasil parsial.
    """
    root = Path(root)
    issues: list[str] = []
    rule_sets: list[RuleSet] = []
    rulesets_dir = root / RULESETS_DIR
    if not rulesets_dir.is_dir():
        issues.append(f"{rulesets_dir}: folder tidak ditemukan")
    else:
        version_dirs = sorted(p for p in rulesets_dir.iterdir() if p.is_dir())
        if not version_dirs:
            issues.append(f"{rulesets_dir}: tidak ada versi rule set")
        for version_dir in version_dirs:
            try:
                rule_sets.append(load_rule_set(version_dir))
            except KBLoadError as exc:
                issues.extend(exc.issues)
    extraction: ExtractionKnowledge | None = None
    try:
        extraction = load_extraction(root / EXTRACTION_DIR)
    except KBLoadError as exc:
        issues.extend(exc.issues)
    if issues:
        raise KBLoadError(issues)
    assert extraction is not None
    hasher = _Hasher()
    hasher.add("extraction", extraction.content_sha256.encode("ascii"))
    for rs in rule_sets:
        hasher.add(f"ruleset:{rs.version}", rs.content_sha256.encode("ascii"))
    sha = hasher.hexdigest()
    loaded_at = now or datetime.now(UTC)
    return _build(
        lambda: KBSnapshot(
            rule_sets=tuple(rule_sets), extraction=extraction, content_sha256=sha, loaded_at=loaded_at
        ),
        str(root),
    )
