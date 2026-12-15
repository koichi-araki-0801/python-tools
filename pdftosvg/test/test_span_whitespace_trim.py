"""前後に空白を詰めた span の抽出テスト。

財務諸表の PDF では、金額を空白で右寄せにした span がある
(例: ``"         360,165 "``)。span の bbox は空白の分まで広いが、SVG は描画時に前後の
空白を落とすので、その bbox の幅で ``textLength`` を掛けると数字だけが横に数倍に
引き伸ばされていた。抽出で前後の空白を外し、bbox と基準位置を残った文字に縮める。
"""

from __future__ import annotations

import pymupdf
import pytest
from engine.pdf_engine import load_document
from export.svg_exporter import page_to_svg
from model.elements import TextElement

_SIZE = 8.21
_PADDED = "         360,165 "


@pytest.fixture
def padded_pdf(tmp_path):
    path = tmp_path / "padded.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((450.63, 174), _PADDED, fontsize=_SIZE)
    page.insert_text((60, 174), "Interest income", fontsize=_SIZE)
    doc.save(str(path))
    doc.close()
    return path


def _texts(path):
    pg = load_document(str(path)).pages[0]
    return {e.text: e for e in pg.elements if isinstance(e, TextElement)}


def _digit_left(path) -> float:
    """PyMuPDF が返す、空白を除いた最初の文字 "3" の左端。"""
    with pymupdf.open(str(path)) as doc:
        for b in doc[0].get_text("rawdict")["blocks"]:
            for ln in b.get("lines", []):
                for s in ln["spans"]:
                    for c in s["chars"]:
                        if c["c"] == "3":
                            return c["bbox"][0]
    raise AssertionError("digit not found")


def test_padded_span_is_trimmed_to_glyphs(padded_pdf):
    texts = _texts(padded_pdf)
    assert "360,165" in texts, list(texts)
    el = texts["360,165"]
    left = _digit_left(padded_pdf)
    assert el.bbox.x == pytest.approx(left, abs=0.01)
    assert el.origin_x == pytest.approx(left, abs=0.01)
    # 数字 7 文字ぶん (Helvetica で 1 文字 0.556em 前後)。空白込みの幅 (約 52pt) ではない。
    assert el.bbox.w < _SIZE * 0.6 * 7


def test_unpadded_span_keeps_original_box(padded_pdf):
    el = _texts(padded_pdf)["Interest income"]
    assert el.bbox.x == pytest.approx(60.0, abs=0.01)
    assert el.origin_x == pytest.approx(60.0, abs=0.01)


def test_padded_number_is_not_stretched_in_svg(padded_pdf):
    pg = load_document(str(padded_pdf)).pages[0]
    svg = page_to_svg(pg)
    line = next(ln for ln in svg.splitlines() if "360,165" in ln)
    assert ">360,165</text>" in line
    width = float(line.split('textLength="')[1].split('"')[0])
    assert width < _SIZE * 0.6 * 7


# 1 つの span の中で、列の間を連続した空白で埋めて揃えた行 (財務諸表の
# 「5,624,978 - - 5,624,978」の行など)。SVG は連続した空白を 1 つに詰めて描くので、
# 1 要素のままだと詰まった文字列が span の幅いっぱいに横へ引き伸ばされる。
_COLUMNS = "5,624,978          -          -          5,624,978"


@pytest.fixture
def columns_pdf(tmp_path):
    path = tmp_path / "columns.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((300, 200), _COLUMNS, fontsize=_SIZE)
    page.insert_text((60, 200), "Income from investments", fontsize=_SIZE)
    doc.save(str(path))
    doc.close()
    return path


def _char_lefts(path, ch: str) -> "list[float]":
    with pymupdf.open(str(path)) as doc:
        return [
            c["bbox"][0]
            for b in doc[0].get_text("rawdict")["blocks"]
            for ln in b.get("lines", [])
            for s in ln["spans"]
            for c in s["chars"]
            if c["c"] == ch
        ]


def test_span_is_split_at_space_runs(columns_pdf):
    pg = load_document(str(columns_pdf)).pages[0]
    els = sorted(
        (e for e in pg.elements if isinstance(e, TextElement) and e.origin_x >= 300),
        key=lambda e: e.origin_x,
    )
    assert [e.text for e in els] == ["5,624,978", "-", "-", "5,624,978"]
    dashes = _char_lefts(columns_pdf, "-")
    assert [e.origin_x for e in els[1:3]] == pytest.approx(dashes, abs=0.01)
    for e in (els[0], els[3]):
        assert e.bbox.w < _SIZE * 0.6 * 9


def test_single_spaces_stay_in_one_element(columns_pdf):
    texts = _texts(columns_pdf)
    assert "Income from investments" in texts
