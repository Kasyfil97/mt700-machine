"""Error domain lc_core (tanpa ketergantungan web framework)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

_SAFE_LOC_PART = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
_REDACTED = "<disamarkan>"


class ServiceError(Exception):
    """Error domain yang dipetakan ke problem+json.

    Subkelas cukup mengganti ``status``, ``code``, dan ``title``. ``detail`` dan
    ``extra`` harus aman untuk dikirim ke pemanggil (tanpa isi LC).
    """

    status: int = 422
    code: str = "kesalahan_layanan"
    title: str = "Kesalahan layanan"

    def __init__(
        self,
        detail: str | None = None,
        *,
        code: str | None = None,
        status: int | None = None,
        title: str | None = None,
        extra: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        if code is not None:
            self.code = code
        if status is not None:
            self.status = status
        if title is not None:
            self.title = title
        self.detail = detail
        self.extra: dict[str, Any] = dict(extra or {})
        #: Header respons tambahan (mis. ``WWW-Authenticate``); nilainya harus buatan developer.
        self.headers: dict[str, str] = dict(headers or {})
        super().__init__(detail or self.title)




def safe_loc(loc: tuple[Any, ...] | list[Any]) -> list[str | int]:
    """Lokasi error validasi, dengan bagian yang tidak berbentuk identifier disamarkan.

    Nama key bisa berasal dari input pemanggil, sehingga hanya bentuk aman yang dibiarkan.
    """
    out: list[str | int] = []
    for part in loc:
        if isinstance(part, int) and not isinstance(part, bool):
            out.append(part)
        elif isinstance(part, str) and _SAFE_LOC_PART.match(part):
            out.append(part)
        else:
            out.append(_REDACTED)
    return out


