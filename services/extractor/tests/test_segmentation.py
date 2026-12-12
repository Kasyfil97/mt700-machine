from extractor.docs import DEFAULT_TITLES, is_terms_page, segment_pages
from tm_common.schemas import OcrLine, OcrPage


def page(n: int, *lines: str) -> OcrPage:
    return OcrPage(page=n, width=1000, height=1400, source="paddle",
                   lines=[OcrLine(text=t, bbox=[0, i * 20, 500, i * 20 + 15], score=0.99) for i, t in enumerate(lines)])


def test_multi_document_pdf_is_split_by_title():
    pages = [page(1, "PT ABC", "COMMERCIAL INVOICE", "No. 1"), page(2, "lanjutan item"),
             page(3, "BILL OF LADING", "Shipper"), page(4, "CERTIFICATE OF ORIGIN")]
    segs = segment_pages(pages, None, DEFAULT_TITLES)
    assert [(s["document_type"], s["pages"]) for s in segs] == [
        ("INVOICE", [1, 2]), ("BILL_OF_LADING", [3]), ("CERTIFICATE_OF_ORIGIN", [4])]


def test_repeated_title_stays_one_document_and_user_type_wins():
    pages = [page(1, "BILL OF LADING", "ORIGINAL"), page(2, "BILL OF LADING", "DUPLICATE")]
    assert [s["pages"] for s in segment_pages(pages, None, DEFAULT_TITLES)] == [[1, 2]]
    assert segment_pages(pages, "INVOICE", DEFAULT_TITLES)[0]["document_type"] == "INVOICE"


def test_proforma_is_not_commercial_invoice():
    segs = segment_pages([page(1, "PROFORMA INVOICE")], None, DEFAULT_TITLES)
    assert segs[0]["document_type"] is None


def test_terms_page_detection():
    terms = page(2, '(1) "Carriage" means the whole ...', '(2) "Carrier" means Sinokor ...', "Hague Rules")
    front = page(1, "Shipper", "PT FORTUNE FOREST", '"Carrier" means')
    assert is_terms_page(terms) and not is_terms_page(front)


def test_far_apart_tokens_get_column_marker():
    from tm_common.clients.paddle import group_lines

    def tok(text, x0, x1, y=100):
        return {"text": text, "score": 0.99, "poly": [[x0, y], [x1, y], [x1, y + 20], [x0, y + 20]]}

    line = group_lines([tok("TO ORDER", 50, 150), tok("SKR", 900, 960), tok("LINE", 970, 1040)])[0]
    assert line.text == "TO ORDER  |  SKR   LINE"
    assert [s.text for s in line.spans] == ["TO ORDER", "SKR", "LINE"]
