"""Exception knowledge base."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date

from lc_service.errors import ServiceError


class KBLoadError(ServiceError):
    """Knowledge base tidak bisa dimuat atau tidak lolos validasi.

    ``issues`` berisi satu baris per masalah, masing-masing menyebut file dan lokasinya.
    Isinya berasal dari file KB di server (bukan input pemanggil), jadi aman dilaporkan.
    """

    status = 500
    code = "kb_tidak_valid"
    title = "Knowledge base tidak valid"

    def __init__(self, issues: Iterable[str]) -> None:
        self.issues: tuple[str, ...] = tuple(issues) or ("knowledge base tidak valid",)
        super().__init__("; ".join(self.issues), extra={"issues": list(self.issues)})


class RuleSetSelectionError(ServiceError):
    """Tidak ada rule set yang cocok untuk 31C/40E LC (tanpa fallback diam-diam).

    Tanggal dan 40E disimpan sebagai atribut untuk dipakai internal, tetapi tidak
    dimasukkan ke ``detail`` karena berasal dari input.
    """

    status = 422
    code = "rule_set_tidak_ditemukan"
    title = "Rule set tidak ditemukan"

    def __init__(self, issue_date: date, applicable_rules: str, available_versions: Iterable[str]) -> None:
        self.issue_date = issue_date
        self.applicable_rules = applicable_rules
        self.available_versions: tuple[str, ...] = tuple(available_versions)
        super().__init__(
            "Tidak ada rule set berstatus approved atau draft yang mencakup tanggal terbit (31C) "
            "dan applicable rules (40E) LC ini.",
            extra={"available_versions": list(self.available_versions)},
        )
