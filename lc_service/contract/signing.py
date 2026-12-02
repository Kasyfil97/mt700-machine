"""Penandatanganan dan verifikasi kontrak LC efektif (origin R37, R38).

- Bentuk kanonik: :func:`canonical_json` — satu-satunya serializer yang dipakai untuk
  menandatangani (Tahap 1) maupun memverifikasi (Tahap 2): kunci terurut, tanpa spasi, UTF-8,
  tanpa NaN. Input selalu ``model_dump(mode="json")`` kontrak yang sudah divalidasi, sehingga
  desimal dan tanggal sudah dalam bentuk string kanoniknya (lihat
  :mod:`lc_service.contract.effective_lc`).
- Payload yang ditandatangani: seluruh kontrak tanpa blok ``signature`` dan ``koreksi_manual``.
- MAC: HMAC-SHA256 (hex) dengan kunci ber-``kid``. Verifikasi memilih kunci menurut ``kid``
  dari kunci saat ini dan kunci sebelumnya (masa rotasi) dan membandingkan dengan
  :func:`hmac.compare_digest`.

Hasil verifikasi (:class:`VerificationResult`):

- ``parser_output`` — tanda tangan cocok; input adalah output parser.
- ``koreksi_manual`` — tanda tangan tidak cocok, tetapi cocok setelah setiap path di
  ``koreksi_manual`` dikembalikan ke nilai semulanya dan provenance ``koreksi_manual`` dibuang
  dari pemiliknya. Hanya path tersebut yang dianggap koreksi.
- ``belum_terverifikasi`` — selain itu (termasuk tanpa tanda tangan dan ``kid`` tidak dikenal).
  Tahap 2 tetap berjalan, memberi flag, dan status level atas "belum lengkap".
"""

from __future__ import annotations

import copy
import hashlib
import hmac
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal

from lc_service.config import HmacKey, Settings
from lc_service.contract.effective_lc import (
    KOREKSI_MANUAL,
    SIGNATURE_ALG,
    EffectiveLcContract,
    Signature,
)

VerificationStatus = Literal["parser_output", "koreksi_manual", "belum_terverifikasi"]
STATUS_PARSER_OUTPUT: VerificationStatus = "parser_output"
STATUS_KOREKSI_MANUAL: VerificationStatus = "koreksi_manual"
STATUS_BELUM_TERVERIFIKASI: VerificationStatus = "belum_terverifikasi"

#: Flag yang dipasang Tahap 2 jika input belum terverifikasi.
FLAG_BELUM_TERVERIFIKASI = "belum_terverifikasi"

# Alasan (hanya untuk hasil belum_terverifikasi; aman untuk log dan respons).
REASON_TANPA_TANDA_TANGAN = "tanpa_tanda_tangan"
REASON_KID_TIDAK_DIKENAL = "kid_tidak_dikenal"
REASON_TANDA_TANGAN_TIDAK_COCOK = "tanda_tangan_tidak_cocok"
REASON_KOREKSI_TANPA_PROVENANCE = "koreksi_tanpa_provenance"
REASON_PATH_KOREKSI_TIDAK_ADA = "path_koreksi_tidak_ada"
REASON_KOREKSI_TIDAK_COCOK = "koreksi_tidak_cocok"

_EXCLUDED_FROM_MAC = frozenset({"signature", "koreksi_manual"})


class SigningKeyMissingError(RuntimeError):
    """Tidak ada kunci HMAC saat ini untuk menandatangani."""


@dataclass(frozen=True)
class VerificationResult:
    status: VerificationStatus
    #: ``kid`` kunci yang cocok (None jika tidak ada kunci yang cocok).
    kid: str | None = None
    #: Path yang diterima sebagai koreksi manual (hanya untuk status ``koreksi_manual``).
    corrected_paths: tuple[str, ...] = ()
    reason: str | None = None
    #: ``azp`` pemanggil Tahap 2, pengirim koreksi (diisi U12 lewat :meth:`with_caller`).
    submitted_by: str | None = None

    @property
    def verified(self) -> bool:
        return self.status != STATUS_BELUM_TERVERIFIKASI

    @property
    def corrected(self) -> bool:
        return self.status == STATUS_KOREKSI_MANUAL

    @property
    def flags(self) -> tuple[str, ...]:
        return () if self.verified else (FLAG_BELUM_TERVERIFIKASI,)

    def with_caller(self, azp: str | None) -> VerificationResult:
        return replace(self, submitted_by=azp)


# --- bentuk kanonik ------------------------------------------------------------------


def canonical_json(value: Any) -> bytes:
    """Serializer kanonik bersama: kunci terurut, tanpa spasi, UTF-8, tanpa NaN/Infinity."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def contract_json(contract: EffectiveLcContract) -> dict[str, Any]:
    """Bentuk JSON (dict) kontrak, lengkap dengan tanda tangan dan koreksi."""
    return contract.model_dump(mode="json")


def contract_bytes(contract: EffectiveLcContract) -> bytes:
    """Kontrak lengkap dalam bentuk kanonik (untuk dikirim/disimpan)."""
    return canonical_json(contract_json(contract))


def signing_payload(data: EffectiveLcContract | Mapping[str, Any]) -> dict[str, Any]:
    """Bagian kontrak yang ditandatangani: semua kecuali ``signature`` dan ``koreksi_manual``."""
    dumped = contract_json(data) if isinstance(data, EffectiveLcContract) else data
    return {k: v for k, v in dumped.items() if k not in _EXCLUDED_FROM_MAC}


def compute_mac(payload: Mapping[str, Any], key: HmacKey) -> str:
    secret = key.secret.get_secret_value().encode("utf-8")
    return hmac.new(secret, canonical_json(payload), hashlib.sha256).hexdigest()


def _mac_matches(payload: Mapping[str, Any], key: HmacKey, mac: str) -> bool:
    return hmac.compare_digest(compute_mac(payload, key), mac)


# --- tanda tangan --------------------------------------------------------------------


def sign_contract(contract: EffectiveLcContract, key: HmacKey) -> EffectiveLcContract:
    """Tandatangani kontrak Tahap 1. Kontrak yang membawa ``koreksi_manual`` ditolak."""
    if contract.koreksi_manual:
        raise ValueError("kontrak dengan koreksi_manual tidak boleh ditandatangani ulang")
    mac = compute_mac(signing_payload(contract), key)
    return contract.model_copy(update={"signature": Signature(kid=key.kid, alg=SIGNATURE_ALG, mac=mac)})


def sign_with_settings(contract: EffectiveLcContract, settings: Settings) -> EffectiveLcContract:
    if settings.hmac_current_key is None:
        raise SigningKeyMissingError("kunci HMAC saat ini tidak dikonfigurasi")
    return sign_contract(contract, settings.hmac_current_key)


# --- verifikasi ----------------------------------------------------------------------


class _Unresolvable(Exception):
    pass


def _resolve(root: Any, pointer: Sequence[str | int]) -> tuple[Any, str | int]:
    """Kontainer induk dan token terakhir untuk ``pointer``; nilainya harus sudah ada."""
    node = root
    for token in pointer[:-1]:
        node = _step(node, token)
    last = pointer[-1]
    _step(node, last)
    return node, last


def _step(node: Any, token: str | int) -> Any:
    if isinstance(node, list) and isinstance(token, int) and 0 <= token < len(node):
        return node[token]
    if isinstance(node, dict) and isinstance(token, str) and token in node:
        return node[token]
    raise _Unresolvable


def _unverified(reason: str, kid: str | None = None) -> VerificationResult:
    return VerificationResult(status=STATUS_BELUM_TERVERIFIKASI, kid=kid, reason=reason)


def verify_contract(contract: EffectiveLcContract, keys: Sequence[HmacKey]) -> VerificationResult:
    """Verifikasi kontrak Tahap 2 terhadap kunci saat ini dan kunci sebelumnya."""
    signature = contract.signature
    if signature is None:
        return _unverified(REASON_TANPA_TANDA_TANGAN)
    key = next((k for k in keys if k.kid == signature.kid), None)
    if key is None:
        return _unverified(REASON_KID_TIDAK_DIKENAL)

    payload = signing_payload(contract)
    if _mac_matches(payload, key, signature.mac):
        return VerificationResult(status=STATUS_PARSER_OUTPUT, kid=key.kid)
    if not contract.koreksi_manual:
        return _unverified(REASON_TANDA_TANGAN_TIDAK_COCOK, key.kid)

    restored = copy.deepcopy(payload)
    owners: dict[tuple[str | int, ...], dict[str, Any]] = {}
    try:
        for koreksi in contract.koreksi_manual:
            owner_parent, owner_token = _resolve(restored, koreksi.owner_pointer)
            owner = owner_parent[owner_token]
            if not isinstance(owner, dict) or KOREKSI_MANUAL not in owner.get("provenance", ()):
                return _unverified(REASON_KOREKSI_TANPA_PROVENANCE, key.kid)
            owners[koreksi.owner_pointer] = owner
            parent, token = _resolve(restored, koreksi.value_pointer)
            parent[token] = copy.deepcopy(koreksi.original)
    except _Unresolvable:
        return _unverified(REASON_PATH_KOREKSI_TIDAK_ADA, key.kid)
    for owner in owners.values():
        owner["provenance"] = [p for p in owner["provenance"] if p != KOREKSI_MANUAL]

    if _mac_matches(restored, key, signature.mac):
        return VerificationResult(status=STATUS_KOREKSI_MANUAL, kid=key.kid, corrected_paths=contract.corrected_paths)
    return _unverified(REASON_KOREKSI_TIDAK_COCOK, key.kid)


def verify_with_settings(contract: EffectiveLcContract, settings: Settings) -> VerificationResult:
    return verify_contract(contract, settings.hmac_keys)
