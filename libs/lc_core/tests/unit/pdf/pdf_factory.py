"""Pembuat PDF sintetis kecil untuk test (tanpa data nasabah).

PDF teks ditulis tangan (PDF 1.4, Helvetica, satu baris per ``Tj``) supaya isinya
terkendali penuh; variasi berbahaya (enkripsi, OpenAction, JavaScript, …) dibuat dengan
mengkloning PDF itu lewat pypdf lalu menambah entri ke katalog atau halaman.
"""

from __future__ import annotations

import io
from collections.abc import Callable, Mapping, Sequence

from pypdf import PdfWriter
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    TextStringObject,
)

_PAGE_HEIGHT = 842
_LEADING = 14


def raw_pdf(objects: Mapping[int, bytes], *, root: int = 1) -> bytes:
    """Susun PDF dari objek bernomor (isi tanpa ``obj``/``endobj``) dan hitung xref-nya."""
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: dict[int, int] = {}
    for number in sorted(objects):
        offsets[number] = len(out)
        out += b"%d 0 obj\n" % number + objects[number] + b"\nendobj\n"
    size = max(objects) + 1
    xref_at = len(out)
    out += b"xref\n0 %d\n" % size
    out += b"0000000000 65535 f \n"
    for number in range(1, size):
        if number in offsets:
            out += b"%010d 00000 n \n" % offsets[number]
        else:
            out += b"0000000000 65535 f \n"
    out += b"trailer\n<< /Size %d /Root %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (size, root, xref_at)
    return bytes(out)


def _stream(content: bytes) -> bytes:
    return b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream"


def _escape(text: str) -> bytes:
    raw = text.encode("cp1252")
    return raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


def _pages_pdf(page_contents: Sequence[bytes], *, extra_objects: Mapping[int, bytes] | None = None,
               resources: bytes) -> bytes:
    page_ids = [10 + 2 * i for i in range(len(page_contents))]
    objects: dict[int, bytes] = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: b"<< /Type /Pages /Kids [" + b" ".join(b"%d 0 R" % p for p in page_ids) + b"] /Count %d >>"
        % len(page_ids),
        3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    }
    objects.update(extra_objects or {})
    for page_id, content in zip(page_ids, page_contents):
        objects[page_id] = (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 %d] /Resources %s /Contents %d 0 R >>"
            % (_PAGE_HEIGHT, resources, page_id + 1)
        )
        objects[page_id + 1] = _stream(content)
    return raw_pdf(objects)


def text_pdf(pages: Sequence[Sequence[str]]) -> bytes:
    """PDF dengan satu baris teks per elemen, satu halaman per daftar baris."""
    contents = []
    for lines in pages:
        ops = [b"BT /F1 10 Tf %d TL 40 %d Td" % (_LEADING, _PAGE_HEIGHT - 50)]
        for line in lines:
            ops.append(b"(" + _escape(line) + b") Tj T*")
        ops.append(b"ET")
        contents.append(b"\n".join(ops))
    return _pages_pdf(contents, resources=b"<< /Font << /F1 3 0 R >> >>")


def image_only_pdf(page_count: int = 1) -> bytes:
    """PDF yang setiap halamannya hanya berisi gambar (seperti hasil scan)."""
    image = (
        b"<< /Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace /DeviceGray "
        b"/BitsPerComponent 8 /Length 4 >>\nstream\n\x00\xff\xff\x00\nendstream"
    )
    content = b"q 300 0 0 300 100 400 cm /Im1 Do Q"
    return _pages_pdf(
        [content] * page_count,
        extra_objects={5: image},
        resources=b"<< /XObject << /Im1 5 0 R >> >>",
    )


def mutate(data: bytes, change: Callable[[PdfWriter], None]) -> bytes:
    """Kloning PDF dengan pypdf, terapkan ``change``, lalu tulis ulang."""
    writer = PdfWriter(clone_from=io.BytesIO(data))
    change(writer)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _js_action() -> DictionaryObject:
    return DictionaryObject(
        {NameObject("/S"): NameObject("/JavaScript"), NameObject("/JS"): TextStringObject("app.alert(1);")}
    )


def encrypted(data: bytes) -> bytes:
    return mutate(data, lambda w: w.encrypt("rahasia"))


def with_open_action(data: bytes) -> bytes:
    def change(w: PdfWriter) -> None:
        w.root_object[NameObject("/OpenAction")] = ArrayObject(
            [w.pages[0].indirect_reference, NameObject("/Fit")]
        )

    return mutate(data, change)


def with_catalog_aa(data: bytes) -> bytes:
    def change(w: PdfWriter) -> None:
        w.root_object[NameObject("/AA")] = DictionaryObject({NameObject("/WC"): _js_action()})

    return mutate(data, change)


def with_page_aa(data: bytes) -> bytes:
    def change(w: PdfWriter) -> None:
        w.pages[0][NameObject("/AA")] = DictionaryObject({NameObject("/O"): _js_action()})

    return mutate(data, change)


def with_names_javascript(data: bytes) -> bytes:
    def change(w: PdfWriter) -> None:
        js_tree = DictionaryObject(
            {NameObject("/Names"): ArrayObject([TextStringObject("x"), _js_action()])}
        )
        w.root_object[NameObject("/Names")] = DictionaryObject({NameObject("/JavaScript"): js_tree})

    return mutate(data, change)


def with_annotation_javascript(data: bytes) -> bytes:
    def change(w: PdfWriter) -> None:
        annot = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Annot"),
                NameObject("/Subtype"): NameObject("/Link"),
                NameObject("/Rect"): ArrayObject([FloatObject(0), FloatObject(0), FloatObject(10), FloatObject(10)]),
                NameObject("/A"): _js_action(),
            }
        )
        w.pages[0][NameObject("/Annots")] = ArrayObject([annot])

    return mutate(data, change)


def with_embedded_file(data: bytes) -> bytes:
    return mutate(data, lambda w: w.add_attachment("lampiran.txt", b"isi"))


def with_xfa(data: bytes) -> bytes:
    def change(w: PdfWriter) -> None:
        w.root_object[NameObject("/AcroForm")] = DictionaryObject(
            {NameObject("/Fields"): ArrayObject(), NameObject("/XFA"): TextStringObject("<xdp:xdp/>")}
        )

    return mutate(data, change)


def flate_bomb_pdf(decompressed_mb: int) -> bytes:
    """PDF satu halaman yang content stream-nya mengembang menjadi ``decompressed_mb`` MB spasi.

    Ukuran file kecil (rasio kompresi ~1000:1); dekompresinya memicu batas memori worker.
    """
    import zlib

    compressor = zlib.compressobj(9)
    chunk = b" " * (1024 * 1024)
    data = b"".join([*(compressor.compress(chunk) for _ in range(decompressed_mb)), compressor.flush()])
    content = b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(data) + data + b"\nendstream"
    return raw_pdf(
        {
            1: b"<< /Type /Catalog /Pages 2 0 R >>",
            2: b"<< /Type /Pages /Kids [10 0 R] /Count 1 >>",
            3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            10: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            b"/Resources << /Font << /F1 3 0 R >> >> /Contents 11 0 R >>",
            11: content,
        }
    )
