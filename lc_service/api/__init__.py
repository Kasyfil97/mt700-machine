"""Endpoint HTTP service (U12): Tahap 1, Tahap 2, gabungan, dan admin.

- ``POST /v1/tahap1`` (role ``LcService.Tahap1``): multipart ``files`` (PDF) + ``status_amandemen``
  → kontrak LC efektif bertanda tangan + ``audit``.
- ``POST /v1/tahap2`` (role ``LcService.Tahap2``): JSON kontrak → ``RequirementsResult`` + ``audit``.
- ``POST /v1/gabungan`` (role ``LcService.Gabungan``): multipart seperti Tahap 1 →
  ``{"tahap1", "tahap2", "stage2_error", "audit"}``.
- ``POST /v1/admin/kb/reload`` (role ``LcService.Admin``): reload KB → versi lama dan baru.

Detail autentikasi ada di :mod:`lc_service.security.auth`, batas upload di
:mod:`lc_service.security.limits`, dan cap audit di :mod:`lc_service.audit`.
"""

from lc_service.api import admin, combined, stage1, stage2

ROUTERS = (stage1.router, stage2.router, combined.router, admin.router)

__all__ = ["ROUTERS"]
