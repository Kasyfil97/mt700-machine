"""Pemilihan rule set untuk Tahap 2 dari identitas kontrak LC efektif (origin R17, R45).

Rule set dipilih dari 31C (tanggal terbit) dan 40E (applicable rules) memakai snapshot KB
milik request, sehingga kedua tahap memakai pasangan KB yang sama. Tidak ada fallback diam-diam
ke versi terbaru: jika tidak ada rule set yang cocok, atau 31C/40E tidak ada di kontrak,
:class:`~lc_service.kb.RuleSetSelectionError` (422) diteruskan ke pemanggil sebagai error Tahap 2.
"""

from __future__ import annotations

from lc_service.contract import EffectiveLcContract
from lc_service.kb import KBSnapshot, RuleSet, RuleSetSelectionError


def select_rule_set(contract: EffectiveLcContract, kb_snapshot: KBSnapshot) -> RuleSet:
    """Rule set untuk kontrak ini. Melempar :class:`RuleSetSelectionError` jika tidak ada.

    Status rule set terpilih (``draft``/``approved``) dibawa :attr:`RuleSet.stamp` dan dicatat di
    cap output. 31C yang lebih awal dari tanggal pembuatan rule set tidak menjadi masalah selama
    manifest tidak membatasi ``valid_from``.
    """
    identity = contract.identity
    if identity.date_of_issue is None or not identity.applicable_rules:
        # 31C tidak terbaca atau 40E kosong: pemilihan tidak mungkin dan tidak ditebak.
        raise RuleSetSelectionError(
            identity.date_of_issue,  # type: ignore[arg-type]
            identity.applicable_rules or "",
            kb_snapshot.rule_set_versions,
        )
    return kb_snapshot.select_rule_set(identity.date_of_issue, identity.applicable_rules)
