"""Validasi horizontal: konsistensi data antar dokumen (UCP 600 art. 14(d)).

Field kanonik dibandingkan antar dokumen: exact → ternormalisasi (angka/tanggal/pelabuhan/
nama pihak) → bila masih berbeda, LLM judge menilai apakah perbedaannya "bertentangan"
(UCP 14(d)) atau hanya variasi penulisan yang wajar.
"""

from __future__ import annotations

import asyncio
import itertools
from typing import Any

from tm_common.normalize import norm_text, parse_date, parse_number, party_similar, port_info
from tm_common.schemas import Evidence, Finding, FindingStatus

from validator.context import JobContext, save_findings
from validator.judge import coerce_status, format_knowledge, judge, knowledge_for

# (nama kanonik, label, jenis pembanding, {tipe dokumen: field})
CANONICAL: list[tuple[str, str, str, dict[str, str]]] = [
    ("lc_number", "Nomor LC", "id", {"INVOICE": "lc_number", "BILL_OF_LADING": "lc_number",
                                     "CERTIFICATE_OF_ORIGIN": "lc_number"}),
    ("invoice_number", "Nomor invoice", "id", {"INVOICE": "invoice_number", "CERTIFICATE_OF_ORIGIN": "invoice_number"}),
    ("invoice_date", "Tanggal invoice", "date", {"INVOICE": "invoice_date", "CERTIFICATE_OF_ORIGIN": "invoice_date"}),
    ("seller", "Penjual / shipper / eksportir", "party", {"INVOICE": "issuer_name", "BILL_OF_LADING": "shipper",
                                                          "CERTIFICATE_OF_ORIGIN": "exporter"}),
    ("vessel", "Nama kapal", "vessel", {"INVOICE": "vessel", "BILL_OF_LADING": "vessel",
                                      "CERTIFICATE_OF_ORIGIN": "vessel"}),
    ("port_of_loading", "Pelabuhan muat", "port", {"INVOICE": "port_of_loading", "BILL_OF_LADING": "port_of_loading",
                                                   "CERTIFICATE_OF_ORIGIN": "port_of_loading"}),
    ("port_of_discharge", "Pelabuhan tujuan", "port", {"INVOICE": "port_of_discharge",
                                                       "BILL_OF_LADING": "port_of_discharge",
                                                       "CERTIFICATE_OF_ORIGIN": "port_of_discharge"}),
    ("gross_weight", "Berat kotor", "number", {"INVOICE": "gross_weight", "BILL_OF_LADING": "gross_weight",
                                               "CERTIFICATE_OF_ORIGIN": "gross_weight"}),
    ("quantity", "Kuantitas", "number", {"INVOICE": "quantity", "CERTIFICATE_OF_ORIGIN": "quantity"}),
    ("packages", "Jumlah kemasan", "number", {"INVOICE": "packages", "BILL_OF_LADING": "packages"}),
    ("container_numbers", "Nomor kontainer", "set", {"INVOICE": "container_numbers",
                                                     "BILL_OF_LADING": "container_numbers"}),
    ("marks", "Shipping marks", "text", {"INVOICE": "marks", "BILL_OF_LADING": "marks",
                                         "CERTIFICATE_OF_ORIGIN": "marks"}),
    ("goods_description", "Deskripsi barang", "goods", {"INVOICE": "goods_description",
                                                        "BILL_OF_LADING": "goods_description",
                                                        "CERTIFICATE_OF_ORIGIN": "goods_description"}),
]


def _evidence(doc: dict[str, Any], mapping: dict[str, str]) -> Evidence:
    entry = (doc.get("fields") or {}).get(mapping[doc["document_type"]]) or {}
    return Evidence(file_id=doc["file_id"], document_type=doc["document_type"],
                    page=entry.get("page") or (doc.get("page_numbers") or [None])[0],
                    quote=entry.get("quote") or (_as_text(entry["value"]) if entry.get("value") is not None else None))


def _as_text(value: Any) -> str:
    if isinstance(value, list):
        return ", ".join(str(v) for v in value)
    return str(value)


def compare(kind: str, a: Any, b: Any, ctx: JobContext) -> bool | None:
    """True = konsisten, False = jelas berbeda, None = tidak pasti (serahkan ke LLM)."""
    ta, tb = norm_text(_as_text(a)), norm_text(_as_text(b))
    if ta == tb:
        return True
    if kind == "id":
        return ta.replace(" ", "") == tb.replace(" ", "") or None
    if kind == "date":
        da, db = parse_date(a), parse_date(b)
        return (da == db) if da and db else None
    if kind == "number":
        na, nb = parse_number(_as_text(a)), parse_number(_as_text(b))
        if na is None or nb is None:
            return None
        return True if na == nb else None  # beda satuan (KGS vs MT) → LLM
    if kind == "port":
        pa, pb = port_info(a, ctx.master_data)[0], port_info(b, ctx.master_data)[0]
        if pa and pb:
            return pa == pb
        return None
    if kind == "party":
        score = party_similar(a, b, ctx.master_data)
        return True if score >= 0.92 else None
    if kind == "vessel":
        # nomor voyage sering ditulis menyatu dengan nama kapal (HEUNG-A BANGKOK vs HEUNG-A BANGKOK 2611N)
        if ta and tb and (ta.startswith(tb) or tb.startswith(ta)):
            return True
        return None
    if kind == "set":
        sa = {norm_text(x).replace(" ", "") for x in (a if isinstance(a, list) else str(a).replace(";", ",").split(","))}
        sb = {norm_text(x).replace(" ", "") for x in (b if isinstance(b, list) else str(b).replace(";", ",").split(","))}
        sa.discard("")
        sb.discard("")
        return (sa == sb) if sa and sb else None
    return None


async def _judge_pair(ctx: JobContext, label: str, kind: str, a: tuple[dict, Any], b: tuple[dict, Any]) -> dict | None:
    (doc_a, val_a), (doc_b, val_b) = a, b
    chunks = await asyncio.to_thread(knowledge_for, "UCP 600 art. 14(d); ISBP 745 A23",
                                     f"data in documents must not conflict {label}", ctx.source_versions)
    rule = ("Data dalam satu dokumen tidak harus identik dengan dokumen lain, tetapi TIDAK BOLEH bertentangan "
            "(UCP 600 art. 14(d)). Deskripsi barang selain di invoice boleh umum asal tidak bertentangan (14(e)). "
            "Perbedaan ejaan/singkatan/satuan yang setara bukan discrepancy. Jika nilai jelas berbeda → DISCREPANT. "
            "Jika kemungkinan salah baca OCR → NEEDS_REVIEW.")
    doc_block = (f"{doc_a['document_type']} ({doc_a['file_name']}): {label} = {val_a!r}\n"
                 f"{doc_b['document_type']} ({doc_b['file_name']}): {label} = {val_b!r}")
    return await judge(title=f"Konsistensi {label}", rule_block=rule,
                       lc_block="(perbandingan antar dokumen; gunakan lc_value untuk nilai dokumen pertama)",
                       doc_block=doc_block, knowledge=format_knowledge(chunks), use_tools=kind == "number")


async def _check_field(ctx: JobContext, name: str, label: str, kind: str, mapping: dict[str, str]) -> list[Finding]:
    values: list[tuple[dict[str, Any], Any]] = []
    for doc in ctx.documents:
        field = mapping.get(doc.get("document_type"))
        entry = ((doc.get("fields") or {}).get(field) or {}) if field else {}
        if entry.get("value") not in (None, "", []):
            values.append((doc, entry.get("value")))
    if len(values) < 2:
        return []
    findings = []
    for a, b in itertools.combinations(values, 2):
        if a[0]["document_type"] == b[0]["document_type"]:
            continue
        same = compare(kind, a[1], b[1], ctx)
        base = dict(job_id=ctx.job_id, category="horizontal", document_type=f"{a[0]['document_type']}~{b[0]['document_type']}",
                    document_key=f"{a[0]['_id']}~{b[0]['_id']}", rule_code=f"HZ-{name.upper()}", item=f"Konsistensi {label}",
                    lc_value={a[0]["document_type"]: a[1]}, document_value={b[0]["document_type"]: b[1]},
                    citation="UCP 600 art. 14(d)",
                    evidence=[_evidence(a[0], mapping), _evidence(b[0], mapping)])
        if same is True:
            findings.append(Finding(**base, status=FindingStatus.COMPLIANT, severity="low", evaluator="deterministic",
                                    confidence=1.0, message=f"{label} konsisten: {_as_text(a[1])[:80]}."))
            continue
        if same is False and kind in ("date", "port"):
            findings.append(Finding(**base, status=FindingStatus.DISCREPANT, severity="high", evaluator="deterministic",
                                    confidence=0.9, message=f"{label} berbeda: {_as_text(a[1])[:80]} vs {_as_text(b[1])[:80]}."))
            continue
        result = await _judge_pair(ctx, label, kind, a, b)
        if result is None:
            findings.append(Finding(**base, status=FindingStatus.NEEDS_REVIEW, severity="medium", evaluator="none",
                                    message=f"{label} berbeda ({_as_text(a[1])[:60]} vs {_as_text(b[1])[:60]}); LLM tidak tersedia, periksa manual."))
            continue
        status = coerce_status(result.get("status")) or FindingStatus.NEEDS_REVIEW
        conf = result.get("confidence") if isinstance(result.get("confidence"), (int, float)) else None
        if status == FindingStatus.DISCREPANT and conf is not None and conf < 0.6:
            status = FindingStatus.NEEDS_REVIEW
        findings.append(Finding(**base, status=status, evaluator="llm", confidence=conf,
                                severity="high" if status == FindingStatus.DISCREPANT else "medium",
                                message=str(result.get("reason") or "").strip() or "(tanpa alasan)"))
    return findings


async def validate_horizontal(ctx: JobContext) -> dict[str, Any]:
    types = {d.get("document_type") for d in ctx.documents}
    if len(types - {"OTHER", None}) < 2:
        save_findings(ctx.job_id, "horizontal", [])
        return {"skipped": True, "reason": "kurang dari dua jenis dokumen"}
    results = await asyncio.gather(*[_check_field(ctx, *spec) for spec in CANONICAL])
    findings = [f for group in results for f in group]
    save_findings(ctx.job_id, "horizontal", findings)
    counts: dict[str, int] = {}
    for f in findings:
        counts[f.status.value] = counts.get(f.status.value, 0) + 1
    return {"comparisons": len(findings), **counts}
