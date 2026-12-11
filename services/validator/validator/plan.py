"""Rule plan per job + pemeriksaan kelengkapan dokumen (46A vs dokumen yang dipresentasikan)."""

from __future__ import annotations

from typing import Any

from tm_common.db import Jsonb, pg
from tm_common.kb.refs import citation_refs
from tm_common.schemas import SUPPORTED_DOC_TYPES, Evidence, Finding, FindingStatus

from validator.context import JobContext, save_findings

# Aturan yang dievaluasi deterministik (sisanya oleh LLM judge).
DETERMINISTIC = {"INV-CURRENCY", "INV-AMOUNT-TOLERANCE", "INV-LC-NUMBER", "BL-SHIPMENT-DATE",
                 "BL-PORT-OF-LOADING", "BL-PORT-OF-DISCHARGE"}
TOOL_CHECK_TYPES = {"nilai", "harga_satuan", "toleransi", "potongan", "biaya_tambahan", "konsistensi_antar_dokumen"}


def _resolve_lc_values(ctx: JobContext, nilai_lc: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for entry in nilai_lc or []:
        item = {"tag": entry.get("tag"), "jenis": entry.get("jenis"), "ada": entry.get("ada")}
        if entry.get("jenis") == "klausul":
            item["klausul"] = [{"id": cid, "teks": ctx.clause_text(cid)} for cid in entry.get("klausul_ids") or []]
        else:
            item["nilai"] = entry.get("nilai")
        out.append(item)
    return out


def _originals_detected(doc: dict[str, Any]) -> int:
    count = 0
    for page in doc.get("marks") or []:
        marks = set(page.get("marks") or [])
        if marks & {"ORIGINAL", "DUPLICATE", "TRIPLICATE"} and not marks & {"COPY", "NON-NEGOTIABLE"}:
            count += 1
    return count


def build_rule_plan(ctx: JobContext) -> dict[str, Any]:
    findings: list[Finding] = []
    instances: list[dict[str, Any]] = []
    completeness: list[dict[str, Any]] = []
    candidate = ctx.active_candidate
    used_docs: set[str] = set()

    if not ctx.lc or not candidate:
        reason = "hasil ekstraksi LC tidak tersedia" if not ctx.lc else "tidak ada kandidat LC aktif"
        for doc in ctx.documents:
            findings.append(Finding(job_id=ctx.job_id, category="completeness", document_type=doc["document_type"],
                                    document_key=doc["_id"], rule_code="REQ-LC", item="Requirement LC",
                                    status=FindingStatus.NOT_CHECKED, severity="high",
                                    message=f"Dokumen tidak bisa divalidasi karena {reason}."))
        plan = {"instances": [], "completeness": [], "note": reason}
        _store(ctx, plan, findings)
        return {"instances": 0, "note": reason}

    for inst in candidate.get("instances", []):
        doc_type = inst["document_type"]
        presented = [d for d in ctx.documents_of(doc_type) if d["_id"] not in used_docs]
        used_docs.update(d["_id"] for d in presented)
        counts = inst.get("jumlah_dokumen") or {}
        required_originals = counts.get("originals") or 1
        detected = sum(_originals_detected(d) for d in presented)

        if not presented:
            status, msg = FindingStatus.DISCREPANT, f"Dokumen {inst.get('document_name') or doc_type} diminta 46A tetapi tidak ditemukan dalam presentasi."
        elif doc_type == "BILL_OF_LADING" and (counts.get("full_set") or required_originals > 1) and 0 < detected < required_originals:
            status, msg = FindingStatus.NEEDS_REVIEW, (f"Terdeteksi {detected} lembar bertanda original dari {required_originals}"
                                                       f"{' (full set)' if counts.get('full_set') else ''} yang diminta; cek fisik.")
        else:
            status, msg = FindingStatus.COMPLIANT, f"Dokumen ditemukan ({len(presented)} dokumen, {sum(d['page_count'] for d in presented)} halaman)."
        clause = inst.get("klausul_46a") or {}
        completeness.append({"key": inst["key"], "document_type": doc_type, "document_name": inst.get("document_name"),
                             "required": counts, "presented": [d["_id"] for d in presented],
                             "originals_detected": detected, "status": status.value, "message": msg})
        findings.append(Finding(
            job_id=ctx.job_id, category="completeness", document_type=doc_type, document_key=inst["key"],
            rule_code="REQ-PRESENTED", item=f"Kelengkapan {inst.get('document_name') or doc_type}", status=status,
            severity="high" if status == FindingStatus.DISCREPANT else "medium", message=msg,
            lc_value={"klausul_46a": clause.get("body") if isinstance(clause, dict) else clause, "jumlah": counts},
            document_value={"dokumen": [d["file_name"] for d in presented], "original_terdeteksi": detected},
            citation="UCP 600 art. 14(a), 17",
            evidence=[Evidence(file_id=d["file_id"], document_type=doc_type, page=(d.get("page_numbers") or [None])[0])
                      for d in presented],
            evaluator="deterministic",
        ))

        checks = []
        for cp in inst.get("check_points", []):
            checks.append({
                "item_id": cp["item_id"], "item": cp["item"], "check_type": cp["check_type"],
                "mandatory": cp.get("mandatory"), "kasus": cp.get("kasus"),
                "teks_aturan": cp.get("teks_aturan"), "reject_condition": cp.get("reject_condition"),
                "citation": cp.get("citation"), "citation_refs": citation_refs(cp.get("citation")),
                "source_tags": cp.get("source_tags"), "status_lc": cp.get("status"),
                "perlu_review": cp.get("perlu_review"),
                "nilai_lc": _resolve_lc_values(ctx, cp.get("nilai_lc") or []),
                "evaluator": "deterministic" if cp["item_id"] in DETERMINISTIC else "llm",
                "use_tools": cp["check_type"] in TOOL_CHECK_TYPES,
            })
        instances.append({"key": inst["key"], "document_type": doc_type, "document_name": inst.get("document_name"),
                          "presented": [d["_id"] for d in presented], "klausul_47a": inst.get("klausul_47a"),
                          "check_points": checks})

    # Dokumen yang tidak diminta LC (UCP 14(g): diabaikan) dan dokumen yang diminta tapi belum didukung.
    for doc in ctx.documents:
        if doc["_id"] in used_docs:
            continue
        findings.append(Finding(
            job_id=ctx.job_id, category="completeness", document_type=doc["document_type"], document_key=doc["_id"],
            rule_code="REQ-EXTRA", item="Dokumen tidak diminta LC", status=FindingStatus.NOT_CHECKED, severity="low",
            message=(f"{doc['file_name']} ({doc['document_type']}) tidak cocok dengan dokumen yang diminta 46A; "
                     "menurut UCP 14(g) dokumen yang tidak diminta diabaikan. Periksa apakah klasifikasinya benar."),
            citation="UCP 600 art. 14(g)", evaluator="deterministic"))
    for unsupported in candidate.get("unsupported", []):
        types = unsupported.get("document_types") or []
        name = ", ".join(types) or unsupported.get("matched") or "dokumen lain"
        findings.append(Finding(
            job_id=ctx.job_id, category="completeness", document_type=types[0] if types else None,
            document_key=unsupported.get("clause_id"), rule_code="REQ-UNSUPPORTED", item=f"Kelengkapan {name}",
            status=FindingStatus.NOT_CHECKED, severity="medium",
            message=f"Klausul {unsupported.get('tag')} meminta {name} yang belum didukung validasi otomatis; periksa manual.",
            lc_value=ctx.clause_text(unsupported.get("clause_id", "")), evaluator="none"))

    plan = {"bundle_version": ctx.job.get("bundle_version"), "candidate_id": candidate.get("candidate_id"),
            "instances": instances, "completeness": completeness,
            "supported_types": list(SUPPORTED_DOC_TYPES)}
    _store(ctx, plan, findings)
    return {"instances": len(instances), "check_points": sum(len(i["check_points"]) for i in instances),
            "missing": sum(1 for c in completeness if c["status"] == "DISCREPANT")}


def _store(ctx: JobContext, plan: dict[str, Any], findings: list[Finding]) -> None:
    with pg() as conn:
        conn.execute(
            "INSERT INTO app.rule_plan (job_id, bundle_version, plan) VALUES (%s, %s, %s) "
            "ON CONFLICT (job_id) DO UPDATE SET plan = EXCLUDED.plan, bundle_version = EXCLUDED.bundle_version, "
            "created_at = now()",
            (ctx.job_id, ctx.job.get("bundle_version") or "-", Jsonb(plan)))
    save_findings(ctx.job_id, "completeness", findings)
