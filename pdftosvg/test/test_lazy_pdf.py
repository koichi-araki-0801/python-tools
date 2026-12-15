"""開いたままの PDF から 1 ページずつ解析する `_LazyPdf` のテスト。

大きな PDF を開くときに全ページを解析せず、ページ数だけ数えて返し、ページは必要に
なったときに解析する。解析結果は全ページ一括の `load_document` と同じでなければならない。
"""

from __future__ import annotations

import pymupdf
import pytest
from engine import pdf_engine
from engine.pdf_engine import (
    ElementBudget,
    PdfOpenError,
    RasterBudget,
    load_document,
    open_lazy,
)
from model.document import Page


def _pdf_bytes(pages: int) -> bytes:
    doc = pymupdf.open()
    for i in range(pages):
        page = doc.new_page(width=300, height=200)
        page.insert_text((40, 60), f"Page {i + 1} text", fontsize=12)
    data = doc.tobytes()
    doc.close()
    return data


def _signature(page: Page) -> list:
    return [
        (
            type(e).__name__,
            getattr(e, "text", None),
            (e.bbox.x, e.bbox.y, e.bbox.w, e.bbox.h),
            e.z,
        )
        for e in page.elements
    ]


def test_open_lazy_counts_pages_without_parsing():
    lazy = open_lazy(_pdf_bytes(3))
    try:
        assert lazy.page_count == 3
    finally:
        lazy.close()


def test_parse_matches_load_document(vector_pdf):
    eager = load_document(str(vector_pdf))
    lazy = open_lazy(vector_pdf.read_bytes())
    try:
        for i, page in enumerate(eager.pages):
            parsed = lazy.parse(i, RasterBudget(), ElementBudget())
            assert _signature(parsed) == _signature(page)
            assert parsed.parsed is True
    finally:
        lazy.close()


def test_open_lazy_rejects_over_max_pages(monkeypatch):
    monkeypatch.setattr(pdf_engine, "_MAX_PAGES", 2)
    with pytest.raises(ValueError) as exc:
        open_lazy(_pdf_bytes(3))
    assert "読み込める上限（2 ページ）" in str(exc.value)


def test_max_pages_is_2500():
    assert pdf_engine._MAX_PAGES == 2_500


def test_open_lazy_rejects_broken_bytes():
    with pytest.raises(PdfOpenError):
        open_lazy(b"not a pdf")


def test_budget_give_back():
    budget = ElementBudget(total=5)
    assert budget.take(3)
    budget.give_back(3)
    assert budget.remaining == 5
    budget.give_back(10)
    assert budget.remaining == 5


def test_raster_budget_give_back():
    budget = RasterBudget(total=100)
    assert budget.take(60)
    budget.give_back(200)
    assert budget.remaining == 100


def test_close_twice_is_safe():
    lazy = open_lazy(_pdf_bytes(1))
    lazy.close()
    lazy.close()


def test_page_parsed_default_true():
    assert Page(index=0, width_pt=1, height_pt=1).parsed is True
