from validator.context import JobContext
from validator.horizontal import compare

MD = {"port_alias": {"SHANGHAI": {"country": "CN", "aliases": ["SHANGHAI PORT"]}},
      "company_suffix": {}}
CTX = JobContext(job_id="j", job={}, lc=None, documents=[], master_data=MD, source_versions={})


def test_compare_kinds():
    assert compare("date", "SEPTEMBER 17, 2026", "17-Sep-2026", CTX) is True
    assert compare("date", "SEPTEMBER 17, 2026", "18-Sep-2026", CTX) is False
    assert compare("port", "SHANGHAI PORT, CHINA", "Shanghai", CTX) is True
    assert compare("number", "60.000,00 KGS", "60000 KGS", CTX) is True
    assert compare("number", "60000 KGS", "60 MT", CTX) is None  # beda satuan → LLM
    assert compare("party", "PT. FORTUNE FOREST", "FORTUNE FOREST PT", CTX) is True
    assert compare("set", ["SKHU9600870", "SKHU9201020"], "SKHU9201020, SKHU9600870", CTX) is True
    assert compare("id", "08/INV/FF/IX/2026", "08/INV/FF/IX/2026 ", CTX) is True
    assert compare("vessel", "HEUNG-A BANGKOK", "HEUNG-A BANGKOK 2611N", CTX) is True
    assert compare("vessel", "HEUNG-A BANGKOK", "MSC ANNA", CTX) is None
