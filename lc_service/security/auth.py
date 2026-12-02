"""Autentikasi JWT Entra ID v2 (client credentials) dan app role per alur (origin R39).

Pemanggil adalah aplikasi (service principal) yang meminta access token untuk resource API ini
dengan grant client credentials. Prasyarat di Entra ID (lihat System-Wide Impact plan):

- app registration service memakai access token versi 2 (``requestedAccessTokenVersion: 2``);
- klaim opsional ``idtyp`` ditambahkan ke access token;
- app role berikut didefinisikan pada app registration service dan diberikan langsung ke
  service principal pemanggil (``allowedMemberTypes: Application``):

  =====================  ====================================
  Nilai role             Alur
  =====================  ====================================
  ``LcService.Tahap1``   ``POST /v1/tahap1``
  ``LcService.Tahap2``   ``POST /v1/tahap2``
  ``LcService.Gabungan`` ``POST /v1/gabungan``
  ``LcService.Admin``    ``POST /v1/admin/kb/reload``
  =====================  ====================================

  Setiap alur hanya menerima role-nya sendiri; role Tahap1 + Tahap2 tidak otomatis memberi
  akses ke alur gabungan.

Validasi token (gagal → 401, kecuali disebut lain):

1. Header: ``alg`` harus RS256 dan ``kid`` ada.
2. Kunci publik diambil dari JWKS tenant v2 (``/discovery/v2.0/keys``) lewat ``PyJWKClient``
   yang di-cache; pengambilan (blocking) berjalan di thread. JWKS tidak bisa diambil atau
   di-refresh → 401 ``jwks_tidak_tersedia`` (fail closed).
3. Tanda tangan diverifikasi. Token berbentuk v1 (issuer ``sts.windows.net``, ``ver`` 1.0, atau
   ``appid`` tanpa ``azp``) ditolak dengan kode ``token_v1_tidak_didukung``.
4. Klaim ``exp``, ``iat``, ``nbf``, ``aud``, ``iss`` wajib; audience = ``LC_ENTRA_AUDIENCE``;
   issuer = ``https://login.microsoftonline.com/{tid}/v2.0``; ``tid`` (jika ada) = tenant.
5. ``idtyp`` harus ``app`` (token aplikasi, bukan token pengguna).
6. ``azp`` harus ada di ``LC_ENTRA_ALLOWED_AZP`` → selain itu 403 ``pemanggil_tidak_diizinkan``.
7. ``roles`` harus memuat role alur → selain itu 403 ``peran_tidak_dimiliki``.

Setiap kegagalan 401/403 dicatat di log audit dengan kode alasan, path, trace ID, dan
``azp``/``appid`` jika ada (pada 401 ditandai belum terverifikasi). Token tidak pernah dicatat.

``LC_AUTH_DISABLED=true`` (hanya diizinkan di lingkungan lokal oleh :mod:`lc_service.config`)
mengganti semua ini dengan principal lokal tetap yang memiliki semua role.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import PyJWKClient
from jwt.exceptions import (
    DecodeError,
    ExpiredSignatureError,
    ImmatureSignatureError,
    InvalidAudienceError,
    InvalidIssuerError,
    InvalidTokenError,
    MissingRequiredClaimError,
    PyJWKClientConnectionError,
    PyJWKClientError,
    PyJWKError,
    PyJWKSetError,
)

from lc_service.audit import log_event
from lc_service.config import Settings
from lc_service.errors import ServiceError, trace_id_for

logger = logging.getLogger(__name__)

ROLE_TAHAP1 = "LcService.Tahap1"
ROLE_TAHAP2 = "LcService.Tahap2"
ROLE_GABUNGAN = "LcService.Gabungan"
ROLE_ADMIN = "LcService.Admin"
ALL_ROLES: frozenset[str] = frozenset({ROLE_TAHAP1, ROLE_TAHAP2, ROLE_GABUNGAN, ROLE_ADMIN})

LOCAL_PRINCIPAL_AZP = "local-dev"
ALGORITHM = "RS256"
REQUIRED_CLAIMS = ("exp", "iat", "nbf", "aud", "iss")
CLOCK_SKEW_SECONDS = 60
JWKS_CACHE_SECONDS = 300
JWKS_TIMEOUT_SECONDS = 10
V1_ISSUER_PREFIX = "https://sts.windows.net/"

_SAFE_ID = re.compile(r"^[A-Za-z0-9._:\-]{1,128}$")


def issuer_for(tenant_id: str) -> str:
    return f"https://login.microsoftonline.com/{tenant_id}/v2.0"


def jwks_uri_for(tenant_id: str) -> str:
    return f"https://login.microsoftonline.com/{tenant_id}/discovery/v2.0/keys"


# --------------------------------------------------------------------------------------
# Error
# --------------------------------------------------------------------------------------


class AuthenticationError(ServiceError):
    """Token tidak ada atau tidak valid (401)."""

    status = 401
    code = "tidak_terautentikasi"
    title = "Tidak terautentikasi"

    def __init__(self, code: str, detail: str, *, claims: Mapping[str, Any] | None = None) -> None:
        # RFC 6750: tanpa token cukup "Bearer"; token ditolak → error="invalid_token".
        challenge = "Bearer" if code == "token_tidak_ada" else 'Bearer error="invalid_token"'
        super().__init__(detail, code=code, headers={"WWW-Authenticate": challenge})
        #: Klaim token (bisa belum terverifikasi); hanya untuk log audit, tidak pernah ke respons.
        self.claims = claims or {}


class AuthorizationError(ServiceError):
    """Token valid tetapi pemanggil tidak diizinkan (403)."""

    status = 403
    code = "tidak_diizinkan"
    title = "Tidak diizinkan"

    def __init__(self, code: str, detail: str, *, principal: Principal | None = None) -> None:
        super().__init__(detail, code=code)
        self.principal = principal


class AuthNotConfiguredError(ServiceError):
    status = 503
    code = "autentikasi_tidak_dikonfigurasi"
    title = "Autentikasi tidak dikonfigurasi"


# --------------------------------------------------------------------------------------
# Principal dan validator
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Principal:
    """Pemanggil yang sudah diautentikasi."""

    azp: str
    roles: frozenset[str] = field(default_factory=frozenset)
    tenant_id: str | None = None
    object_id: str | None = None
    auth_disabled: bool = False

    def has_role(self, role: str) -> bool:
        return role in self.roles


def local_principal() -> Principal:
    return Principal(azp=LOCAL_PRINCIPAL_AZP, roles=ALL_ROLES, auth_disabled=True)


class SigningKeySource(Protocol):
    """Bagian ``PyJWKClient`` yang dipakai (bisa diganti stub di test)."""

    def get_signing_key_from_jwt(self, token: str) -> Any: ...


class EntraTokenValidator:
    """Validasi access token Entra ID v2 untuk resource API ini."""

    def __init__(self, settings: Settings, *, jwks_client: SigningKeySource | None = None) -> None:
        if not settings.entra_tenant_id or not settings.entra_audience or not settings.entra_allowed_azp:
            raise ValueError("konfigurasi Entra ID (tenant, audience, allowed azp) belum lengkap")
        self.tenant_id = settings.entra_tenant_id
        self.audience = settings.entra_audience
        self.allowed_azp = frozenset(settings.entra_allowed_azp)
        self.issuer = issuer_for(self.tenant_id)
        self.jwks_client: SigningKeySource = jwks_client or PyJWKClient(
            jwks_uri_for(self.tenant_id),
            cache_keys=True,
            cache_jwk_set=True,
            lifespan=JWKS_CACHE_SECONDS,
            timeout=JWKS_TIMEOUT_SECONDS,
        )

    @classmethod
    def from_settings(cls, settings: Settings) -> EntraTokenValidator | None:
        """Validator untuk ``settings``; ``None`` jika auth dimatikan atau Entra belum diisi."""
        if settings.auth_disabled:
            return None
        try:
            return cls(settings)
        except ValueError:
            return None

    async def authenticate(self, token: str) -> Principal:
        """Validasi token (langkah 1–6). Melempar :class:`AuthenticationError` / ``AuthorizationError``."""
        try:
            header = jwt.get_unverified_header(token)
        except (DecodeError, InvalidTokenError):
            raise AuthenticationError("token_tidak_valid", "Token bukan JWT yang valid.") from None
        unverified = _unverified_claims(token)
        if header.get("alg") != ALGORITHM or not header.get("kid"):
            raise AuthenticationError("token_tidak_valid", "Algoritma atau kid token tidak didukung.", claims=unverified)

        key = await self._signing_key(token, unverified)
        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=[ALGORITHM],
                options={
                    "verify_signature": True,
                    "verify_aud": False,
                    "verify_iss": False,
                    "verify_exp": False,
                    "verify_nbf": False,
                    "verify_iat": False,
                },
            )
        except InvalidTokenError:
            raise AuthenticationError("token_tidak_valid", "Tanda tangan token tidak valid.", claims=unverified) from None

        if _looks_v1(claims):
            raise AuthenticationError(
                "token_v1_tidak_didukung",
                "Token Entra ID v1 tidak diterima; app registration service harus memakai access token v2.",
                claims=claims,
            )

        try:
            jwt.decode(
                token,
                key,
                algorithms=[ALGORITHM],
                audience=self.audience,
                issuer=self.issuer,
                leeway=CLOCK_SKEW_SECONDS,
                options={"require": list(REQUIRED_CLAIMS)},
            )
        except ExpiredSignatureError:
            raise AuthenticationError("token_kedaluwarsa", "Token sudah kedaluwarsa.", claims=claims) from None
        except ImmatureSignatureError:
            raise AuthenticationError("token_belum_berlaku", "Token belum berlaku (nbf).", claims=claims) from None
        except InvalidAudienceError:
            raise AuthenticationError("audience_tidak_valid", "Audience token tidak sesuai.", claims=claims) from None
        except InvalidIssuerError:
            raise AuthenticationError("issuer_tidak_valid", "Issuer token tidak sesuai.", claims=claims) from None
        except MissingRequiredClaimError:
            raise AuthenticationError(
                "klaim_wajib_tidak_ada", "Token tidak memuat klaim wajib (exp, iat, nbf, aud, iss).", claims=claims
            ) from None
        except InvalidTokenError:
            raise AuthenticationError("token_tidak_valid", "Token tidak valid.", claims=claims) from None

        if claims.get("tid") is not None and claims.get("tid") != self.tenant_id:
            raise AuthenticationError("issuer_tidak_valid", "Tenant token tidak sesuai.", claims=claims)
        if claims.get("idtyp") != "app":
            raise AuthenticationError(
                "bukan_token_aplikasi",
                "Hanya token aplikasi (idtyp=app) yang diterima; pastikan klaim opsional idtyp aktif.",
                claims=claims,
            )
        azp = claims.get("azp")
        roles = claims.get("roles") or []
        principal = Principal(
            azp=azp if isinstance(azp, str) else "",
            roles=frozenset(r for r in roles if isinstance(r, str)) if isinstance(roles, list) else frozenset(),
            tenant_id=claims.get("tid"),
            object_id=claims.get("oid"),
        )
        if not principal.azp or principal.azp not in self.allowed_azp:
            raise AuthorizationError(
                "pemanggil_tidak_diizinkan", "Aplikasi pemanggil tidak terdaftar di allowlist.", principal=principal
            )
        return principal

    async def _signing_key(self, token: str, unverified: Mapping[str, Any]) -> Any:
        try:
            signing_key = await asyncio.to_thread(self.jwks_client.get_signing_key_from_jwt, token)
        except PyJWKClientConnectionError:
            raise AuthenticationError(
                "jwks_tidak_tersedia", "Kunci publik Entra ID (JWKS) tidak bisa diambil.", claims=unverified
            ) from None
        except PyJWKSetError:
            raise AuthenticationError(
                "jwks_tidak_tersedia", "Kunci publik Entra ID (JWKS) tidak valid.", claims=unverified
            ) from None
        except (PyJWKClientError, PyJWKError):
            raise AuthenticationError(
                "kunci_tanda_tangan_tidak_dikenal", "Kunci penanda tangan token tidak dikenal.", claims=unverified
            ) from None
        except (DecodeError, InvalidTokenError):
            raise AuthenticationError("token_tidak_valid", "Token bukan JWT yang valid.", claims=unverified) from None
        except Exception:  # noqa: BLE001 - kegagalan apa pun saat mengambil kunci → fail closed
            logger.warning("pengambilan JWKS gagal tanpa jenis yang dikenal")
            raise AuthenticationError(
                "jwks_tidak_tersedia", "Kunci publik Entra ID (JWKS) tidak bisa diambil.", claims=unverified
            ) from None
        return getattr(signing_key, "key", signing_key)


def _unverified_claims(token: str) -> dict[str, Any]:
    try:
        claims = jwt.decode(token, options={"verify_signature": False})
    except Exception:  # noqa: BLE001 - hanya untuk log
        return {}
    return claims if isinstance(claims, dict) else {}


def _looks_v1(claims: Mapping[str, Any]) -> bool:
    iss = claims.get("iss")
    return (
        (isinstance(iss, str) and iss.startswith(V1_ISSUER_PREFIX))
        or claims.get("ver") == "1.0"
        or ("appid" in claims and "azp" not in claims)
    )


def _safe_id(value: Any) -> str | None:
    if value is None:
        return None
    return value if isinstance(value, str) and _SAFE_ID.match(value) else "<tidak_valid>"


# --------------------------------------------------------------------------------------
# Dependency FastAPI
# --------------------------------------------------------------------------------------

_bearer = HTTPBearer(auto_error=False, description="Access token Entra ID v2 (client credentials).")


def _log_denied(request: Request, exc: AuthenticationError | AuthorizationError, role: str) -> None:
    fields: dict[str, Any] = {
        "status": exc.status,
        "alasan": exc.code,
        "role_dibutuhkan": role,
        "metode": request.method,
        "path": request.url.path,
        "trace_id": trace_id_for(request),
    }
    if isinstance(exc, AuthenticationError):
        fields["azp"] = _safe_id(exc.claims.get("azp"))
        fields["appid"] = _safe_id(exc.claims.get("appid"))
        fields["klaim_terverifikasi"] = False
    elif exc.principal is not None:
        fields["azp"] = _safe_id(exc.principal.azp)
        fields["roles"] = sorted(r for r in exc.principal.roles if _SAFE_ID.match(r))
        fields["klaim_terverifikasi"] = True
    event = "autentikasi_gagal" if exc.status == 401 else "otorisasi_gagal"
    log_event(event, level=logging.WARNING, **fields)


def require_role(role: str) -> Callable[..., Awaitable[Principal]]:
    """Dependency: autentikasi token lalu pastikan ``roles`` memuat ``role``."""
    if role not in ALL_ROLES:
        raise ValueError(f"role tidak dikenal: {role}")

    async def dependency(
        request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(_bearer)
    ) -> Principal:
        settings: Settings = request.app.state.settings
        if settings.auth_disabled:
            principal = local_principal()
            request.state.principal = principal
            return principal
        validator: EntraTokenValidator | None = getattr(request.app.state, "token_validator", None)
        if validator is None:
            raise AuthNotConfiguredError("Konfigurasi Entra ID belum lengkap; semua request ditolak.")
        try:
            if credentials is None or not credentials.credentials:
                raise AuthenticationError("token_tidak_ada", "Header Authorization: Bearer <token> wajib diisi.")
            principal = await validator.authenticate(credentials.credentials)
            if not principal.has_role(role):
                raise AuthorizationError(
                    "peran_tidak_dimiliki", f"Pemanggil tidak memiliki role {role}.", principal=principal
                )
        except (AuthenticationError, AuthorizationError) as exc:
            _log_denied(request, exc, role)
            raise
        request.state.principal = principal
        return principal

    dependency.__name__ = f"require_{role.split('.')[-1].lower()}"
    return dependency

