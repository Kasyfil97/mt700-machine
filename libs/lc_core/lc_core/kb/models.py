"""Model pydantic v2 untuk knowledge base (rule set dan knowledge ekstraksi).

Semua model frozen, strict, dan ``extra="forbid"``. Daftar disimpan sebagai tuple supaya
snapshot benar-benar immutable (loader mengubah list YAML menjadi tuple sebelum validasi).

Validasi dalam satu file ada di model masing-masing. Validasi silang antara rule set dan
knowledge ekstraksi (jenis dokumen, rujukan pola) ada di ``KBSnapshot``.
"""

from __future__ import annotations

import re
import string
from collections.abc import Iterable
from datetime import date, datetime
from typing import Annotated, Literal, Self

from lc_core.swift.fields import SUPPORTED_MESSAGE_TYPES
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PrivateAttr,
    StringConstraints,
    model_validator,
)

# --------------------------------------------------------------------------- tipe dasar


def _parse_iso_date(value: object) -> object:
    """Terima ``date`` (bukan ``datetime``) atau string ``YYYY-MM-DD``."""
    if isinstance(value, datetime):
        raise ValueError("tanggal tidak boleh memuat jam; pakai format YYYY-MM-DD")
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            raise ValueError("tanggal harus berformat YYYY-MM-DD") from None
    return value


IsoDate = Annotated[date, BeforeValidator(_parse_iso_date)]
NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.\-]*$", max_length=64)]
DocumentCode = Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9_]*$", max_length=64)]
SwiftTag = Annotated[str, StringConstraints(pattern=r"^\d{2}[A-Z]?$")]
VersionStr = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._\-]*$", max_length=32)]
CheckType = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)]


def normalize_text(value: str) -> str:
    """Bentuk pembanding: huruf besar dan spasi tunggal."""
    return " ".join(value.split()).upper()


def normalize_applicable_rules(value: str) -> str:
    """Bentuk pembanding nilai 40E (Applicable Rules)."""
    return normalize_text(value)


def _duplicates(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    dup: list[str] = []
    for v in values:
        if v in seen and v not in dup:
            dup.append(v)
        seen.add(v)
    return dup


class KBModel(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")


# --------------------------------------------------------------------------- rule set


RuleSetStatus = Literal["draft", "approved", "retired"]
"""``retired`` tetap dimuat (untuk jejak) tetapi tidak pernah dipilih."""


class RuleSetManifest(KBModel):
    """``rulesets/<versi>/manifest.yaml``."""

    version: VersionStr
    status: RuleSetStatus
    valid_from: IsoDate | None = None
    """Tanggal 31C paling awal yang dicakup. Kosong berarti tanpa batas bawah."""
    valid_to: IsoDate | None = None
    """Tanggal 31C paling akhir yang dicakup (inklusif). Kosong berarti tanpa batas atas."""
    approver: NonEmptyStr | None = None
    applicable_rules: tuple[NonEmptyStr, ...] = Field(min_length=1)
    """Nilai 40E yang dicakup, misalnya ``UCP LATEST VERSION``."""
    description: str | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.valid_from and self.valid_to and self.valid_to < self.valid_from:
            raise ValueError("valid_to tidak boleh lebih awal dari valid_from")
        if self.status == "approved" and not self.approver:
            raise ValueError("rule set berstatus approved wajib mencantumkan approver")
        dup = _duplicates(normalize_applicable_rules(r) for r in self.applicable_rules)
        if dup:
            raise ValueError(f"applicable_rules ganda: {dup}")
        return self

    @property
    def normalized_applicable_rules(self) -> frozenset[str]:
        return frozenset(normalize_applicable_rules(r) for r in self.applicable_rules)

    def covers_date(self, issue_date: date) -> bool:
        if self.valid_from is not None and issue_date < self.valid_from:
            return False
        if self.valid_to is not None and issue_date > self.valid_to:
            return False
        return True

    def covers_rules(self, applicable_rules: str) -> bool:
        return normalize_applicable_rules(applicable_rules) in self.normalized_applicable_rules


class SourceRow(KBModel):
    """Rujukan ke baris spreadsheet Mapping Rules asal entri."""

    sheet: NonEmptyStr
    row: int = Field(ge=1)


class RuleTexts(KBModel):
    """Teks aturan untuk kasus "disebut khusus di LC" dan "tidak disebut khusus di LC"."""

    disebut: NonEmptyStr
    tidak_disebut: NonEmptyStr


class RuleItem(KBModel):
    """Satu poin cek untuk satu jenis dokumen."""

    id: Identifier
    item: NonEmptyStr
    source_tags: tuple[SwiftTag, ...] = ()
    """Tag LC sumber nilai (misalnya ``50``, ``46A``)."""
    mandatory: bool
    condition: NonEmptyStr | None = None
    """Kondisi tambahan kapan item berlaku/wajib (teks bebas)."""
    check_type: CheckType
    rule_text: RuleTexts
    disebut_khusus_patterns: tuple[Identifier, ...] = ()
    """ID pola kategori ``disebut_khusus`` di knowledge ekstraksi yang menentukan kasus "disebut"."""
    reject_condition: NonEmptyStr | None = None
    citation: NonEmptyStr | None = None
    """Sitasi UCP 600 / ISBP."""
    source_row: SourceRow | None = None
    disusun_manual: bool = False

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.source_row is None and not self.disusun_manual:
            raise ValueError(f"item '{self.id}': tanpa source_row wajib berpenanda disusun_manual: true")
        for name, values in (("source_tags", self.source_tags), ("disebut_khusus_patterns", self.disebut_khusus_patterns)):
            dup = _duplicates(values)
            if dup:
                raise ValueError(f"item '{self.id}': {name} ganda: {dup}")
        return self


class DocumentRules(KBModel):
    """Satu file dokumen di folder rule set, misalnya ``invoice.yaml``."""

    document_type: DocumentCode
    items: tuple[RuleItem, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> Self:
        dup = _duplicates(i.id for i in self.items)
        if dup:
            raise ValueError(f"ID item ganda di dokumen {self.document_type}: {dup}")
        return self


class RuleSetStamp(KBModel):
    """Cap versi rule set untuk output dan audit."""

    version: str
    status: RuleSetStatus
    approver: str | None
    content_sha256: str


class RuleSet(KBModel):
    """Satu versi rule set lengkap (manifest + semua dokumen)."""

    manifest: RuleSetManifest
    documents: tuple[DocumentRules, ...] = Field(min_length=1)
    content_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]

    @model_validator(mode="after")
    def _check(self) -> Self:
        dup = _duplicates(d.document_type for d in self.documents)
        if dup:
            raise ValueError(f"jenis dokumen ganda di rule set {self.manifest.version}: {dup}")
        dup = _duplicates(i.id for d in self.documents for i in d.items)
        if dup:
            raise ValueError(f"ID item ganda di rule set {self.manifest.version}: {dup}")
        return self

    @property
    def version(self) -> str:
        return self.manifest.version

    @property
    def status(self) -> RuleSetStatus:
        return self.manifest.status

    @property
    def stamp(self) -> RuleSetStamp:
        return RuleSetStamp(
            version=self.version,
            status=self.status,
            approver=self.manifest.approver,
            content_sha256=self.content_sha256,
        )

    def document(self, document_type: str) -> DocumentRules | None:
        for doc in self.documents:
            if doc.document_type == document_type:
                return doc
        return None

    @property
    def document_types(self) -> tuple[str, ...]:
        return tuple(d.document_type for d in self.documents)


# --------------------------------------------------------------------------- knowledge ekstraksi


class ExtractionManifest(KBModel):
    """``extraction/manifest.yaml``."""

    version: VersionStr
    description: str | None = None


class DocumentType(KBModel):
    code: DocumentCode
    name: NonEmptyStr
    supported: bool
    """``False`` untuk dokumen yang dikenali tetapi belum dipetakan (misalnya charter party B/L)."""


class DocumentCatalog(KBModel):
    """``extraction/documents.yaml``."""

    document_types: tuple[DocumentType, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> Self:
        dup = _duplicates(d.code for d in self.document_types)
        if dup:
            raise ValueError(f"kode jenis dokumen ganda: {dup}")
        return self

    def get(self, code: str) -> DocumentType | None:
        for d in self.document_types:
            if d.code == code:
                return d
        return None


class TitleSynonyms(KBModel):
    document_type: DocumentCode
    titles: tuple[NonEmptyStr, ...] = Field(min_length=1)


class SynonymTable(KBModel):
    """``extraction/synonyms.yaml``: sinonim judul dokumen 46A."""

    synonyms: tuple[TitleSynonyms, ...]

    @model_validator(mode="after")
    def _check(self) -> Self:
        dup = _duplicates(s.document_type for s in self.synonyms)
        if dup:
            raise ValueError(f"jenis dokumen muncul lebih dari sekali di synonyms: {dup}")
        dup = _duplicates(normalize_text(t) for s in self.synonyms for t in s.titles)
        if dup:
            raise ValueError(f"sinonim judul ganda (setelah normalisasi): {dup}")
        return self

    def titles_for(self, document_type: str) -> tuple[str, ...]:
        for s in self.synonyms:
            if s.document_type == document_type:
                return s.titles
        return ()


class KeywordPattern(KBModel):
    """Satu pola kata kunci. Isi tepat satu dari ``phrase`` (literal) atau ``regex``.

    Pencocokan selalu tidak peka huruf besar/kecil.
    """

    id: Identifier
    phrase: NonEmptyStr | None = None
    regex: NonEmptyStr | None = None
    document_type: DocumentCode | None = None
    """Untuk kategori ``dokumen`` dan ``tidak_didukung``: jenis dokumen yang ditunjuk."""
    tag: SwiftTag | None = None
    """Untuk kategori ``rujukan_tag`` dengan ``phrase``: tag yang dirujuk."""
    description: str | None = None

    _compiled: re.Pattern[str] = PrivateAttr()

    @model_validator(mode="after")
    def _check(self) -> Self:
        if (self.phrase is None) == (self.regex is None):
            raise ValueError(f"pola '{self.id}': isi tepat satu dari phrase atau regex")
        try:
            source = self.regex if self.regex is not None else re.escape(self.phrase or "")
            self._compiled = re.compile(source, re.IGNORECASE)
        except re.error as exc:
            raise ValueError(f"pola '{self.id}': regex tidak valid ({exc})") from None
        return self

    @property
    def compiled(self) -> re.Pattern[str]:
        return self._compiled

    def search(self, text: str) -> re.Match[str] | None:
        return self._compiled.search(text)


PatternCategory = Literal[
    "rujukan_47a", "rujukan_tag", "dokumen", "semua_dokumen", "disebut_khusus", "tidak_didukung"
]


class PatternSet(KBModel):
    """``extraction/patterns.yaml``: pola kata kunci per kategori.

    - ``rujukan_47a``: nilai field yang merujuk ke 47A (misalnya "ADD SEE 47A").
    - ``rujukan_tag``: klausul 47A yang merujuk/melanjutkan/menimpa tag; tag diambil dari
      grup regex bernama ``tag`` atau dari field ``tag``.
    - ``dokumen``: klausul 47A yang menyebut satu jenis dokumen (wajib ``document_type``).
    - ``semua_dokumen``: klausul 47A yang berlaku untuk semua dokumen.
    - ``disebut_khusus``: pola kasus "disebut khusus di LC", dirujuk oleh item rule set.
    - ``tidak_didukung``: frasa yang mengarahkan klausul ke jenis dokumen tidak didukung
      (wajib ``document_type``), misalnya "CHARTER PARTY".
    """

    rujukan_47a: tuple[KeywordPattern, ...] = ()
    rujukan_tag: tuple[KeywordPattern, ...] = ()
    dokumen: tuple[KeywordPattern, ...] = ()
    semua_dokumen: tuple[KeywordPattern, ...] = ()
    disebut_khusus: tuple[KeywordPattern, ...] = ()
    tidak_didukung: tuple[KeywordPattern, ...] = ()

    @model_validator(mode="after")
    def _check(self) -> Self:
        all_ids = [p.id for cat in self._categories() for p in cat[1]]
        dup = _duplicates(all_ids)
        if dup:
            raise ValueError(f"ID pola ganda: {dup}")
        for name, patterns in self._categories():
            for p in patterns:
                needs_doc = name in ("dokumen", "tidak_didukung")
                if needs_doc and p.document_type is None:
                    raise ValueError(f"pola '{p.id}' ({name}) wajib punya document_type")
                if not needs_doc and p.document_type is not None:
                    raise ValueError(f"pola '{p.id}' ({name}) tidak boleh punya document_type")
                if name == "rujukan_tag":
                    has_group = p.regex is not None and "tag" in p.compiled.groupindex
                    if has_group == (p.tag is not None):
                        raise ValueError(
                            f"pola '{p.id}' (rujukan_tag) butuh tepat satu dari grup regex (?P<tag>...) atau field tag"
                        )
                elif p.tag is not None:
                    raise ValueError(f"pola '{p.id}' ({name}) tidak boleh punya tag")
        return self

    def _categories(self) -> tuple[tuple[PatternCategory, tuple[KeywordPattern, ...]], ...]:
        return (
            ("rujukan_47a", self.rujukan_47a),
            ("rujukan_tag", self.rujukan_tag),
            ("dokumen", self.dokumen),
            ("semua_dokumen", self.semua_dokumen),
            ("disebut_khusus", self.disebut_khusus),
            ("tidak_didukung", self.tidak_didukung),
        )

    def category(self, name: PatternCategory) -> tuple[KeywordPattern, ...]:
        return dict(self._categories())[name]

    def get(self, pattern_id: str) -> KeywordPattern | None:
        for _, patterns in self._categories():
            for p in patterns:
                if p.id == pattern_id:
                    return p
        return None


class Replacement(KBModel):
    """Penggantian literal; di YAML ditulis ``{from: ..., to: ...}``."""

    from_: NonEmptyStr = Field(alias="from")
    to: str


class Normalization(KBModel):
    """``extraction/normalization.yaml``: aturan normalisasi teks dasar sebelum pencocokan."""

    collapse_whitespace: bool = True
    uppercase: bool = True
    replacements: tuple[Replacement, ...] = ()
    """Penggantian literal, diterapkan berurutan setelah uppercase."""
    decimal_separator: Literal[",", "."] = ","

    def apply(self, text: str) -> str:
        out = " ".join(text.split()) if self.collapse_whitespace else text
        if self.uppercase:
            out = out.upper()
        for r in self.replacements:
            out = out.replace(r.from_.upper() if self.uppercase else r.from_, r.to)
        return out


PROMPT_PLACEHOLDERS: frozenset[str] = frozenset({"clause", "labels"})


class PromptTemplate(KBModel):
    id: Identifier
    version: VersionStr
    system: NonEmptyStr
    user: NonEmptyStr
    """Template ``str.format`` dengan placeholder dari ``PROMPT_PLACEHOLDERS``."""

    @model_validator(mode="after")
    def _check(self) -> Self:
        for part_name, text in (("system", self.system), ("user", self.user)):
            try:
                fields = {f for _, f, _, _ in string.Formatter().parse(text) if f is not None}
            except ValueError as exc:
                raise ValueError(f"prompt '{self.id}' ({part_name}): template tidak valid ({exc})") from None
            unknown = sorted(fields - PROMPT_PLACEHOLDERS)
            if unknown:
                raise ValueError(f"prompt '{self.id}' ({part_name}): placeholder tidak dikenal {unknown}")
        if "{clause}" not in self.user:
            raise ValueError(f"prompt '{self.id}': template user wajib memuat {{clause}}")
        return self


class PromptCatalog(KBModel):
    """``extraction/prompts.yaml``."""

    prompts: tuple[PromptTemplate, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> Self:
        dup = _duplicates(p.id for p in self.prompts)
        if dup:
            raise ValueError(f"ID prompt ganda: {dup}")
        return self

    def get(self, prompt_id: str) -> PromptTemplate | None:
        for p in self.prompts:
            if p.id == prompt_id:
                return p
        return None


class TagCatalog(KBModel):
    """``extraction/tag_catalog.yaml``: tag SWIFT → nama resmi field, per jenis pesan."""

    message_types: dict[str, dict[SwiftTag, NonEmptyStr]]

    @model_validator(mode="after")
    def _check(self) -> Self:
        types = set(self.message_types)
        missing = sorted(set(SUPPORTED_MESSAGE_TYPES) - types)
        if missing:
            raise ValueError(f"katalog tag tanpa jenis pesan {missing}")
        unknown = sorted(types - set(SUPPORTED_MESSAGE_TYPES))
        if unknown:
            raise ValueError(f"jenis pesan tidak didukung di katalog tag: {unknown}")
        empty = [mt for mt, tags in self.message_types.items() if not tags]
        if empty:
            raise ValueError(f"katalog tag kosong untuk {empty}")
        return self

    def tags(self, message_type: str) -> dict[str, str]:
        return self.message_types.get(message_type.upper(), {})


class ExtractionStamp(KBModel):
    version: str
    content_sha256: str


class ExtractionKnowledge(KBModel):
    """Satu versi knowledge ekstraksi (gabungan tujuh file di ``extraction/``)."""

    manifest: ExtractionManifest
    documents: DocumentCatalog
    synonyms: SynonymTable
    patterns: PatternSet
    normalization: Normalization
    prompts: PromptCatalog
    tag_catalog: TagCatalog
    content_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]

    @model_validator(mode="after")
    def _check(self) -> Self:
        mt700 = self.tag_catalog.tags("MT700")
        for p in self.patterns.rujukan_tag:
            if p.tag is not None and p.tag not in mt700:
                raise ValueError(f"pola '{p.id}': tag {p.tag} tidak ada di katalog tag MT700")
        known = {d.code: d for d in self.documents.document_types}
        for s in self.synonyms.synonyms:
            if s.document_type not in known:
                raise ValueError(f"synonyms: jenis dokumen tidak dikenal '{s.document_type}'")
        missing = [
            d.code for d in self.documents.document_types if d.supported and not self.synonyms.titles_for(d.code)
        ]
        if missing:
            raise ValueError(f"jenis dokumen yang didukung tanpa sinonim judul: {missing}")
        for p in self.patterns.dokumen:
            if p.document_type not in known:
                raise ValueError(f"pola '{p.id}': jenis dokumen tidak dikenal '{p.document_type}'")
        for p in self.patterns.tidak_didukung:
            doc = known.get(p.document_type or "")
            if doc is None:
                raise ValueError(f"pola '{p.id}': jenis dokumen tidak dikenal '{p.document_type}'")
            if doc.supported:
                raise ValueError(f"pola '{p.id}' (tidak_didukung) menunjuk jenis dokumen yang didukung '{doc.code}'")
        return self

    @property
    def version(self) -> str:
        return self.manifest.version

    @property
    def stamp(self) -> ExtractionStamp:
        return ExtractionStamp(version=self.version, content_sha256=self.content_sha256)


# --------------------------------------------------------------------------- snapshot


class KBSnapshot(KBModel):
    """Pasangan immutable: semua versi rule set + satu versi knowledge ekstraksi.

    Satu request memegang satu snapshot untuk kedua tahap (R45). Validasi silang pasangan:

    - setiap ``document_type`` rule set dikenal dan didukung oleh knowledge ekstraksi;
    - setiap ``disebut_khusus_patterns`` merujuk pola kategori ``disebut_khusus``;
    - versi rule set unik, dan dua versi dengan status sama (approved, atau draft) tidak
      boleh tumpang tindih untuk 40E dan rentang tanggal yang sama, supaya pemilihan
      selalu deterministik.
    """

    rule_sets: tuple[RuleSet, ...] = Field(min_length=1)
    extraction: ExtractionKnowledge
    content_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    loaded_at: datetime

    @model_validator(mode="after")
    def _check(self) -> Self:
        dup = _duplicates(rs.version for rs in self.rule_sets)
        if dup:
            raise ValueError(f"versi rule set ganda: {dup}")
        catalog = self.extraction.documents
        disebut_ids = {p.id for p in self.extraction.patterns.disebut_khusus}
        mt700_tags = self.extraction.tag_catalog.tags("MT700")
        for rs in self.rule_sets:
            for doc in rs.documents:
                known = catalog.get(doc.document_type)
                if known is None:
                    raise ValueError(
                        f"rule set {rs.version}: jenis dokumen '{doc.document_type}' tidak ada di knowledge ekstraksi"
                    )
                if not known.supported:
                    raise ValueError(
                        f"rule set {rs.version}: jenis dokumen '{doc.document_type}' ditandai tidak didukung"
                    )
                for item in doc.items:
                    bad_tags = [t for t in item.source_tags if t not in mt700_tags]
                    if bad_tags:
                        raise ValueError(
                            f"rule set {rs.version}, item '{item.id}': source_tags {bad_tags} tidak ada di katalog tag MT700"
                        )
                    unknown = [pid for pid in item.disebut_khusus_patterns if pid not in disebut_ids]
                    if unknown:
                        raise ValueError(
                            f"rule set {rs.version}, item '{item.id}': pola disebut_khusus tidak dikenal {unknown}"
                        )
        for status in ("approved", "draft"):
            same = [rs for rs in self.rule_sets if rs.status == status]
            for i, a in enumerate(same):
                for b in same[i + 1 :]:
                    shared = a.manifest.normalized_applicable_rules & b.manifest.normalized_applicable_rules
                    if shared and _ranges_overlap(a.manifest, b.manifest):
                        raise ValueError(
                            f"rule set {a.version} dan {b.version} (keduanya {status}) tumpang tindih "
                            f"untuk 40E {sorted(shared)}; atur valid_from/valid_to atau ubah status"
                        )
        return self

    @property
    def rule_set_versions(self) -> tuple[str, ...]:
        return tuple(rs.version for rs in self.rule_sets)

    def rule_set(self, version: str) -> RuleSet | None:
        for rs in self.rule_sets:
            if rs.version == version:
                return rs
        return None

    def select_rule_set(self, issue_date: date, applicable_rules: str) -> RuleSet:
        """Pilih rule set untuk 31C (``issue_date``) dan 40E (``applicable_rules``).

        Kandidat: status approved atau draft, rentang tanggal mencakup 31C, dan 40E
        tercakup. Approved diutamakan di atas draft. Status versi terpilih tersedia di
        ``RuleSet.status`` / ``RuleSet.stamp``. Tanpa kandidat: ``RuleSetSelectionError``.
        """
        from lc_core.kb.errors import RuleSetSelectionError

        matches = [
            rs
            for rs in self.rule_sets
            if rs.status != "retired"
            and rs.manifest.covers_date(issue_date)
            and rs.manifest.covers_rules(applicable_rules)
        ]
        for status in ("approved", "draft"):
            tier = [rs for rs in matches if rs.status == status]
            if tier:
                # Validasi tumpang tindih menjamin paling banyak satu per status.
                return tier[0]
        raise RuleSetSelectionError(issue_date, applicable_rules, self.rule_set_versions)


def _ranges_overlap(a: RuleSetManifest, b: RuleSetManifest) -> bool:
    a_from, a_to = a.valid_from or date.min, a.valid_to or date.max
    b_from, b_to = b.valid_from or date.min, b.valid_to or date.max
    return a_from <= b_to and b_from <= a_to
