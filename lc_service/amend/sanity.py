"""Sanity check ringan per kandidat (origin R16): peringatan, bukan penolakan.

Peringatan yang dihasilkan:

- :data:`WARN_KEDALUWARSA_SEBELUM_PENGAPALAN` — tanggal 31D lebih awal dari 44C.
- :data:`WARN_KEDALUWARSA_SEBELUM_TERBIT` — tanggal 31D lebih awal dari 31C.
- :data:`WARN_PENGAPALAN_SEBELUM_TERBIT` — tanggal 44C lebih awal dari 31C.
- :data:`WARN_NILAI_LC_TIDAK_POSITIF` — nilai 32B ≤ 0 (misalnya setelah 33B).
- :data:`WARN_FIELD_WAJIB_TIDAK_ADA` — 31D atau 32B tidak ada.
- :data:`WARN_NILAI_TIDAK_TERNORMALISASI` — 31C/31D/32B/44C ada tetapi gagal dinormalisasi.
- :data:`WARN_TOLERANSI_TIDAK_WAJAR` — toleransi 39A minus ≥ 100%.

Pesan peringatan tidak memuat nilai dari LC.
"""

from __future__ import annotations

import datetime as dt

from lc_service.amend.model import Candidate, SanityWarning
from lc_service.swift import Amount, Expiry, Tolerance

WARN_KEDALUWARSA_SEBELUM_PENGAPALAN = "kedaluwarsa_sebelum_pengapalan_terakhir"
WARN_KEDALUWARSA_SEBELUM_TERBIT = "kedaluwarsa_sebelum_tanggal_terbit"
WARN_PENGAPALAN_SEBELUM_TERBIT = "pengapalan_terakhir_sebelum_tanggal_terbit"
WARN_NILAI_LC_TIDAK_POSITIF = "nilai_lc_tidak_positif"
WARN_FIELD_WAJIB_TIDAK_ADA = "field_wajib_tidak_ada"
WARN_NILAI_TIDAK_TERNORMALISASI = "nilai_tidak_ternormalisasi"
WARN_TOLERANSI_TIDAK_WAJAR = "toleransi_tidak_wajar"

_MANDATORY = ("31D", "32B")
_NORMALIZED = ("31C", "31D", "32B", "44C")


def check_sanity(candidate: Candidate) -> tuple[SanityWarning, ...]:
    warnings: list[SanityWarning] = []

    for tag in _MANDATORY:
        if candidate.field(tag) is None:
            warnings.append(SanityWarning(WARN_FIELD_WAJIB_TIDAK_ADA, (tag,), f"Field {tag} tidak ada di LC efektif."))
    for tag in _NORMALIZED:
        f = candidate.field(tag)
        if f is not None and f.value is None:
            warnings.append(
                SanityWarning(WARN_NILAI_TIDAK_TERNORMALISASI, (tag,), f"Nilai {tag} tidak bisa dinormalisasi.")
            )

    issue = _date(candidate, "31C")
    expiry_field = candidate.field("31D")
    expiry = expiry_field.value.date if expiry_field is not None and isinstance(expiry_field.value, Expiry) else None
    shipment = _date(candidate, "44C")

    if expiry is not None and shipment is not None and expiry < shipment:
        warnings.append(
            SanityWarning(
                WARN_KEDALUWARSA_SEBELUM_PENGAPALAN,
                ("31D", "44C"),
                "Tanggal kedaluwarsa (31D) lebih awal dari tanggal pengapalan terakhir (44C).",
            )
        )
    if expiry is not None and issue is not None and expiry < issue:
        warnings.append(
            SanityWarning(
                WARN_KEDALUWARSA_SEBELUM_TERBIT,
                ("31D", "31C"),
                "Tanggal kedaluwarsa (31D) lebih awal dari tanggal terbit (31C).",
            )
        )
    if shipment is not None and issue is not None and shipment < issue:
        warnings.append(
            SanityWarning(
                WARN_PENGAPALAN_SEBELUM_TERBIT,
                ("44C", "31C"),
                "Tanggal pengapalan terakhir (44C) lebih awal dari tanggal terbit (31C).",
            )
        )

    amount_field = candidate.field("32B")
    if amount_field is not None and isinstance(amount_field.value, Amount) and amount_field.value.value <= 0:
        warnings.append(SanityWarning(WARN_NILAI_LC_TIDAK_POSITIF, ("32B",), "Nilai LC (32B) tidak positif."))

    tolerance_field = candidate.field("39A")
    if (
        tolerance_field is not None
        and isinstance(tolerance_field.value, Tolerance)
        and tolerance_field.value.minus >= 100
    ):
        warnings.append(
            SanityWarning(WARN_TOLERANSI_TIDAK_WAJAR, ("39A",), "Toleransi minus 39A 100% atau lebih.")
        )
    return tuple(warnings)


def _date(candidate: Candidate, tag: str) -> dt.date | None:
    f = candidate.field(tag)
    return f.value if f is not None and isinstance(f.value, dt.date) else None
