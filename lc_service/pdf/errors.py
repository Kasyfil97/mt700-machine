"""Error gerbang dan ekstraksi PDF.

Setiap alasan penolakan punya subkelas dan ``code`` sendiri supaya pemanggil bisa
membedakannya. ``detail`` hanya berisi teks buatan developer: isi PDF, teks LC, dan
pesan exception library tidak pernah ikut (pesan library bisa memuat potongan isi).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from lc_service.errors import ServiceError


class PdfError(ServiceError):
    """Dasar semua error PDF. Default 422."""

    status = 422
    code = "pdf_tidak_valid"
    title = "PDF tidak valid"
    default_detail: str | None = None

    def __init__(self, detail: str | None = None, *, extra: Mapping[str, Any] | None = None) -> None:
        super().__init__(detail or self.default_detail, extra=extra)


# --- Diperiksa di proses API -------------------------------------------------------


class NotAPdfError(PdfError):
    code = "bukan_pdf"
    title = "File bukan PDF"
    default_detail = "File tidak diawali magic byte %PDF-."


class PdfTooLargeError(PdfError):
    status = 413
    code = "pdf_terlalu_besar"
    title = "PDF terlalu besar"
    default_detail = "Ukuran file melebihi batas yang dikonfigurasi."


# --- Diperiksa di worker (pypdf) ---------------------------------------------------


class PdfMalformedError(PdfError):
    code = "pdf_rusak"
    title = "PDF rusak"
    default_detail = "Struktur PDF tidak bisa dibaca."


class PdfEncryptedError(PdfError):
    code = "pdf_terenkripsi"
    title = "PDF terenkripsi"
    default_detail = "PDF terenkripsi tidak diterima."


class PdfTooManyPagesError(PdfError):
    code = "pdf_terlalu_banyak_halaman"
    title = "PDF terlalu banyak halaman"
    default_detail = "Jumlah halaman PDF melebihi batas yang dikonfigurasi."


class PdfOpenActionError(PdfError):
    code = "pdf_berisi_openaction"
    title = "PDF berisi OpenAction"
    default_detail = "PDF dengan aksi otomatis saat dibuka (/OpenAction) tidak diterima."


class PdfAdditionalActionsError(PdfError):
    code = "pdf_berisi_aksi_tambahan"
    title = "PDF berisi aksi tambahan"
    default_detail = "PDF dengan aksi pemicu (/AA) tidak diterima."


class PdfJavaScriptError(PdfError):
    code = "pdf_berisi_javascript"
    title = "PDF berisi JavaScript"
    default_detail = "PDF yang memuat JavaScript tidak diterima."


class PdfEmbeddedFilesError(PdfError):
    code = "pdf_berisi_berkas_sisipan"
    title = "PDF berisi berkas sisipan"
    default_detail = "PDF yang memuat berkas sisipan tidak diterima."


class PdfXfaError(PdfError):
    code = "pdf_berisi_xfa"
    title = "PDF berisi formulir XFA"
    default_detail = "PDF dengan formulir XFA tidak diterima."


# --- Ekstraksi (pdfplumber) --------------------------------------------------------


class PdfNoTextLayerError(PdfError):
    code = "pdf_tanpa_text_layer"
    title = "PDF tanpa text layer"
    default_detail = "PDF tidak memuat teks yang bisa diekstrak (kemungkinan hasil scan). OCR tidak didukung."


# --- Worker ------------------------------------------------------------------------


class PdfParsingTimeoutError(PdfError):
    status = 504
    code = "parsing_timeout"
    title = "Parsing PDF melewati batas waktu"
    default_detail = "Parsing PDF melewati batas waktu yang dikonfigurasi."


class PdfMemoryLimitError(PdfError):
    code = "pdf_melebihi_batas_memori"
    title = "PDF melebihi batas memori"
    default_detail = "Parsing PDF melewati batas memori worker."


class PdfWorkerCrashedError(PdfError):
    code = "pdf_tidak_bisa_diproses"
    title = "PDF tidak bisa diproses"
    default_detail = "Worker parsing PDF berhenti tidak normal saat memproses file ini."


class PdfWorkerUnavailableError(PdfError):
    status = 503
    code = "pdf_worker_tidak_tersedia"
    title = "Worker PDF tidak tersedia"
    default_detail = "Worker parsing PDF tidak bisa dijalankan."


# --- Layout ------------------------------------------------------------------------


class SwiftMessageNotFoundError(PdfError):
    code = "pesan_swift_tidak_ditemukan"
    title = "Pesan SWIFT tidak ditemukan"
    default_detail = "PDF tidak memuat pesan SWIFT yang bisa dikenali (jenis pesan atau field tidak ditemukan)."


def caused_by_memory_error(exc: BaseException) -> bool:
    """True jika ``exc`` adalah atau dibungkus dari ``MemoryError``.

    pdfplumber membungkus exception pdfminer (termasuk ``MemoryError`` dari dekompresi
    stream) menjadi ``PdfminerException``, jadi rantai ``__cause__``/``__context__`` dan
    argumen exception ikut diperiksa.
    """
    seen: set[int] = set()
    stack: list[BaseException] = [exc]
    while stack:
        current = stack.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, MemoryError):
            return True
        for linked in (current.__cause__, current.__context__, *current.args):
            if isinstance(linked, BaseException):
                stack.append(linked)
    return False


#: Error yang boleh dilempar fungsi di dalam worker, diindeks dengan ``code`` untuk
#: direkonstruksi di proses API (exception tidak dipickle apa adanya).
WORKER_ERROR_TYPES: dict[str, type[PdfError]] = {
    cls.code: cls
    for cls in (
        NotAPdfError,
        PdfTooLargeError,
        PdfMalformedError,
        PdfEncryptedError,
        PdfTooManyPagesError,
        PdfOpenActionError,
        PdfAdditionalActionsError,
        PdfJavaScriptError,
        PdfEmbeddedFilesError,
        PdfXfaError,
        PdfNoTextLayerError,
        SwiftMessageNotFoundError,
    )
}
