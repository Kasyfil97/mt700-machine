"""Validasi vertikal: setiap dokumen terhadap check point rule plan (LC + UCP/ISBP).

Sebagian aturan dievaluasi deterministik (mata uang, toleransi amount, nomor LC, tanggal
pengiriman, pelabuhan, periode presentasi). Sisanya oleh LLM judge dengan teks pasal dari
knowledge base (sitasi rule + pencarian vektor) dan tool kalkulator.
"""

from __future__ import annotations

import asyncio
import json
from datetime import date
from decimal import Decimal
from typing import Any

from tm_common.normalize import norm_text, parse_date, parse_number, port_info, tolerance_from_39a
from tm_common.schemas import Evidence, Finding, FindingStatus

from validator.context import JobContext, save_findings
from validator.judge import coerce_status, doc_text, format_fields, format_knowledge, judge, knowledge_for

Result = tuple[FindingStatus, str, Any, Any] | None  # (status, pesan, nilai dokumen, nilai LC)
VISUAL_CHECKS = {"tanda_tangan"}
# Jenis cek yang butuh data dokumen lain (mis. consignee CoO dibandingkan dengan B/L).
CROSS_DOC_CHECKS = {"konsistensi_antar_dokumen", "consignee", "notify_party", "pihak"}


def _has_visual(doc: dict[str, Any]) -> bool:
    """True bila ada hasil VLM (OCRIA-1) yang bisa melihat elemen visual halaman."""
    return "ocria" in (doc.get("text_source") or "")


def _field(doc: dict[str, Any], name: str) -> Any:
    return ((doc.get("fields") or {}).get(name) or {}).get("value")


def _grounded(doc: dict[str, Any], name: str) -> bool:
    return bool(((doc.get("fields") or {}).get(name) or {}).get("grounded"))


# ---- evaluator deterministik -------------------------------------------------------------------


def _currency(ctx: JobContext, doc: dict[str, Any], cp: dict[str, Any]) -> Result:
    lc_cur, doc_cur = ctx.facts.get("currency"), _field(doc, "currency")
    if not doc_cur:
        doc_cur = next((c for c in ["USD", "EUR", "IDR", "CNY", "JPY", "SGD"] if c in norm_text(_field(doc, "total_amount"))), None)
    if not lc_cur or not doc_cur:
        return None
    if norm_text(doc_cur) == norm_text(lc_cur):
        return FindingStatus.COMPLIANT, f"Mata uang invoice {doc_cur} sama dengan mata uang LC (32B).", doc_cur, lc_cur
    return FindingStatus.DISCREPANT, f"Mata uang invoice {doc_cur} berbeda dengan mata uang LC {lc_cur} (UCP 18(a)(iii)).", doc_cur, lc_cur


def _amount_tolerance(ctx: JobContext, doc: dict[str, Any], cp: dict[str, Any]) -> Result:
    lc_amount = parse_number(ctx.facts.get("amount"))
    inv_amount = parse_number(_field(doc, "total_amount"))
    if lc_amount is None or inv_amount is None or not _grounded(doc, "total_amount"):
        return None
    tol = tolerance_from_39a(ctx.facts.get("tolerance_39a"))
    about = "ABOUT" in norm_text(ctx.facts.get("fields", {}).get("32B", {}).get("raw")) or "APPROXIMATELY" in norm_text(
        ctx.facts.get("goods_45a"))
    upper = tol[0] if tol else (Decimal("0.10") if about else Decimal("0"))
    limit = lc_amount * (1 + upper)
    basis = f"toleransi +{upper * 100:.0f}%" + (" (39A)" if tol else " ('about', UCP 30(a))" if about else "")
    if inv_amount <= limit:
        return (FindingStatus.COMPLIANT,
                f"Nilai invoice {inv_amount:,} tidak melebihi batas {limit:,.2f} ({basis}).", str(inv_amount), str(lc_amount))
    return (FindingStatus.DISCREPANT,
            f"Nilai invoice {inv_amount:,} melebihi batas LC {limit:,.2f} ({basis}); UCP 18(b).", str(inv_amount), str(lc_amount))


def _lc_number(ctx: JobContext, doc: dict[str, Any], cp: dict[str, Any]) -> Result:
    lc_no, doc_no = ctx.facts.get("lc_number"), _field(doc, "lc_number")
    if lc_no and doc_no and norm_text(lc_no).replace(" ", "") == norm_text(doc_no).replace(" ", ""):
        return FindingStatus.COMPLIANT, f"Nomor LC di dokumen ({doc_no}) sesuai field 20.", doc_no, lc_no
    return None  # beda/tidak ada: biarkan LLM menilai apakah memang diwajibkan (47A) & kemungkinan salah OCR


def _shipment_date(ctx: JobContext, doc: dict[str, Any], cp: dict[str, Any]) -> Result:
    latest = parse_date(ctx.facts.get("latest_shipment_date"))
    raw = _field(doc, "on_board_date") or _field(doc, "issue_date")
    shipped = parse_date(raw)
    if not latest or not shipped:
        return None
    if shipped <= latest:
        return FindingStatus.COMPLIANT, f"Tanggal pengiriman {shipped:%d-%m-%Y} tidak melewati 44C {latest:%d-%m-%Y}.", raw, str(latest)
    return FindingStatus.DISCREPANT, f"Tanggal pengiriman {shipped:%d-%m-%Y} melewati batas 44C {latest:%d-%m-%Y}.", raw, str(latest)


def _port(field: str, lc_key: str) -> Any:
    def check(ctx: JobContext, doc: dict[str, Any], cp: dict[str, Any]) -> Result:
        lc_val, doc_val = ctx.facts.get(lc_key), _field(doc, field)
        if not lc_val or not doc_val:
            return None
        lc_port, lc_country = port_info(lc_val, ctx.master_data)
        doc_port, doc_country = port_info(doc_val, ctx.master_data)
        if lc_port and doc_port and lc_port == doc_port:
            return FindingStatus.COMPLIANT, f"{doc_val} sesuai dengan LC ({lc_val}).", doc_val, lc_val
        if not lc_port and lc_country and "ANY" in norm_text(lc_val) and doc_country == lc_country:
            return FindingStatus.COMPLIANT, f"{doc_val} adalah pelabuhan di negara yang disyaratkan LC ({lc_val}).", doc_val, lc_val
        return None  # tidak yakin → LLM
    return check


# Field dokumen yang menjadi bukti tiap evaluator deterministik (untuk sorotan halaman di UI).
EVIDENCE_FIELD = {
    "INV-CURRENCY": "currency", "INV-AMOUNT-TOLERANCE": "total_amount", "INV-LC-NUMBER": "lc_number",
    "BL-SHIPMENT-DATE": "on_board_date", "BL-PORT-OF-LOADING": "port_of_loading",
    "BL-PORT-OF-DISCHARGE": "port_of_discharge", "PRESENTATION-PERIOD": "on_board_date",
}


def _field_evidence(doc: dict[str, Any], rule_code: str) -> Evidence:
    entry = (doc.get("fields") or {}).get(EVIDENCE_FIELD.get(rule_code, ""), {}) or {}
    page = entry.get("page") or (doc.get("page_numbers") or [None])[0]
    quote = entry.get("quote") or (str(entry["value"]) if entry.get("value") is not None else None)
    return Evidence(file_id=doc["file_id"], document_type=doc["document_type"], page=page, quote=quote)


DETERMINISTIC = {
    "INV-CURRENCY": _currency,
    "INV-AMOUNT-TOLERANCE": _amount_tolerance,
    "INV-LC-NUMBER": _lc_number,
    "BL-SHIPMENT-DATE": _shipment_date,
    "BL-PORT-OF-LOADING": _port("port_of_loading", "port_of_loading"),
    "BL-PORT-OF-DISCHARGE": _port("port_of_discharge", "port_of_discharge"),
}


def presentation_period(ctx: JobContext, doc: dict[str, Any]) -> Finding | None:
    """UCP 14(c)/29: presentasi paling lambat N hari setelah shipment dan tidak melewati expiry."""
    shipped = parse_date(_field(doc, "on_board_date") or _field(doc, "issue_date"))
    presented: date | None = ctx.job.get("presentation_date")
    if not shipped or not presented:
        return None
    days = ctx.facts.get("presentation_days") or 21
    expiry = parse_date(ctx.facts.get("expiry_date"))
    elapsed = (presented - shipped).days
    problems = []
    if elapsed > days:
        problems.append(f"presentasi {elapsed} hari setelah pengiriman (> {days} hari)")
    if expiry and presented > expiry:
        problems.append(f"tanggal presentasi {presented:%d-%m-%Y} melewati expiry {expiry:%d-%m-%Y}")
    status = FindingStatus.DISCREPANT if problems else FindingStatus.COMPLIANT
    msg = "; ".join(problems) if problems else (
        f"Presentasi {presented:%d-%m-%Y}: {elapsed} hari setelah pengiriman {shipped:%d-%m-%Y} (batas {days} hari)"
        f"{f', sebelum expiry {expiry:%d-%m-%Y}' if expiry else ''}.")
    return Finding(job_id=ctx.job_id, category="vertical", document_type=doc["document_type"], document_key=doc["_id"],
                   rule_code="PRESENTATION-PERIOD", item="Periode presentasi", status=status,
                   severity="high" if problems else "medium", message=msg[0].upper() + msg[1:],
                   lc_value={"48": days, "31D": str(expiry) if expiry else None},
                   document_value={"tanggal_pengiriman": str(shipped), "tanggal_presentasi": str(presented)},
                   citation="UCP 600 art. 14(c), 29(a)", evaluator="deterministic",
                   evidence=[_field_evidence(doc, "PRESENTATION-PERIOD")])


# ---- LLM judge ---------------------------------------------------------------------------------


def _lc_block(ctx: JobContext, cp: dict[str, Any]) -> str:
    facts = ctx.facts
    core = {k: facts.get(k) for k in ("lc_number", "issue_date", "currency", "amount", "tolerance_39a",
                                      "partial_shipments", "transhipment", "port_of_loading", "port_of_discharge",
                                      "latest_shipment_date", "presentation_days", "expiry_date")}
    core["applicant"] = facts.get("applicant")
    core["beneficiary"] = facts.get("beneficiary")
    return (f"Nilai LC terkait aturan ini:\n{json.dumps(cp.get('nilai_lc'), ensure_ascii=False)[:5000]}\n"
            f"Fakta utama LC:\n{json.dumps(core, ensure_ascii=False, default=str)}\n"
            f"45A (barang):\n{(facts.get('goods_45a') or '')[:1500]}")


def _other_docs_block(ctx: JobContext, doc: dict[str, Any]) -> str:
    parts = []
    for other in ctx.documents:
        if other["_id"] == doc["_id"]:
            continue
        parts.append(f"## {other['document_type']} ({other['file_name']})\n{format_fields(other.get('fields') or {})}")
    return "\n".join(parts)[:5000]


async def _judge_check(ctx: JobContext, doc: dict[str, Any], cp: dict[str, Any]) -> Finding:
    rule_block = (f"Kode: {cp['item_id']} | jenis cek: {cp['check_type']} | wajib: {cp.get('mandatory')}\n"
                  f"Kasus: {cp.get('kasus')} (disebut = LC menyebut syarat khusus; tidak_disebut = berlaku default UCP/ISBP)\n"
                  f"Teks aturan:\n{cp.get('teks_aturan')}\n"
                  f"Kondisi ditolak: {cp.get('reject_condition') or '-'}\nSitasi: {cp.get('citation') or '-'}")
    doc_block = (f"Tipe: {doc['document_type']} | file: {doc['file_name']} | halaman: {doc.get('page_numbers')}\n"
                 f"Field terekstrak:\n{format_fields(doc.get('fields') or {})}\n"
                 f"Penanda original/copy per halaman: {json.dumps(doc.get('marks'), ensure_ascii=False)}\n"
                 f"Teks OCR:\n{doc_text(doc)}")
    if cp["check_type"] in CROSS_DOC_CHECKS:
        doc_block += f"\n\nDOKUMEN LAIN DALAM PRESENTASI:\n{_other_docs_block(ctx, doc)}"
    chunks = await asyncio.to_thread(knowledge_for, cp.get("citation"),
                                     f"{cp['item']} {cp.get('teks_aturan') or ''}"[:1000], ctx.source_versions)
    result = await judge(title=cp["item"], rule_block=rule_block, lc_block=_lc_block(ctx, cp), doc_block=doc_block,
                         knowledge=format_knowledge(chunks), use_tools=bool(cp.get("use_tools")))
    base = dict(job_id=ctx.job_id, category="vertical", document_type=doc["document_type"], document_key=doc["_id"],
                rule_code=cp["item_id"], item=cp["item"], citation=cp.get("citation"))
    if result is None:
        return Finding(**base, status=FindingStatus.NOT_CHECKED, severity="medium", evaluator="none",
                       message="LLM tidak tersedia atau jawabannya tidak valid; periksa manual.")
    status = coerce_status(result.get("status")) or FindingStatus.NEEDS_REVIEW
    confidence = result.get("confidence") if isinstance(result.get("confidence"), (int, float)) else None
    message = str(result.get("reason") or "").strip() or "(tanpa alasan)"
    if status == FindingStatus.DISCREPANT and confidence is not None and confidence < 0.6:
        status = FindingStatus.NEEDS_REVIEW
    if status == FindingStatus.DISCREPANT and cp["check_type"] in VISUAL_CHECKS and not _has_visual(doc):
        # tanda tangan/stempel tidak terlihat oleh OCR teks → jangan dinyatakan discrepancy tanpa cek visual
        status = FindingStatus.NEEDS_REVIEW
        message += " (Perlu cek visual: OCR teks tidak dapat memastikan ada/tidaknya tanda tangan atau stempel.)"
    return Finding(
        **base, status=status, evaluator="llm", confidence=confidence,
        severity="high" if status == FindingStatus.DISCREPANT and cp.get("mandatory") else "medium",
        message=message,
        lc_value=result.get("lc_value"), document_value=result.get("document_value"),
        evidence=[Evidence(file_id=doc["file_id"], document_type=doc["document_type"],
                           page=result.get("page") if isinstance(result.get("page"), int) else None,  # UI mencari kutipan bila None
                           quote=result.get("evidence_quote"))],
    )


async def _check(ctx: JobContext, doc: dict[str, Any], cp: dict[str, Any]) -> Finding:
    fn = DETERMINISTIC.get(cp["item_id"])
    if fn is not None:
        outcome = fn(ctx, doc, cp)
        if outcome is not None:
            status, msg, doc_val, lc_val = outcome
            return Finding(job_id=ctx.job_id, category="vertical", document_type=doc["document_type"],
                           document_key=doc["_id"], rule_code=cp["item_id"], item=cp["item"], status=status,
                           severity="high" if status == FindingStatus.DISCREPANT else "medium", message=msg,
                           lc_value=lc_val, document_value=doc_val, citation=cp.get("citation"),
                           evaluator="deterministic", confidence=1.0, evidence=[_field_evidence(doc, cp["item_id"])])
    return await _judge_check(ctx, doc, cp)


async def validate_vertical(ctx: JobContext) -> dict[str, Any]:
    if not ctx.plan or not ctx.plan.get("instances"):
        save_findings(ctx.job_id, "vertical", [])
        return {"skipped": True, "reason": "rule plan kosong"}
    docs = {d["_id"]: d for d in ctx.documents}
    tasks = []
    extra: list[Finding] = []
    for inst in ctx.plan["instances"]:
        for doc_id in inst["presented"]:
            doc = docs.get(doc_id)
            if not doc:
                continue
            tasks += [_check(ctx, doc, cp) for cp in inst["check_points"]]
            if doc["document_type"] == "BILL_OF_LADING":
                finding = presentation_period(ctx, doc)
                if finding:
                    extra.append(finding)
    findings = list(await asyncio.gather(*tasks)) + extra
    save_findings(ctx.job_id, "vertical", findings)
    counts: dict[str, int] = {}
    for f in findings:
        counts[f.status.value] = counts.get(f.status.value, 0) + 1
    return {"checks": len(findings), **counts}
