"""書き出しで、z 順に連続する同色の小さな塗り矩形を 1 本の <path> にまとめる。

1 セルずつ別の塗りで描かれた QR は、セルごとの <rect> だとブラウザ・Office が図形ごとに
アンチエイリアスを掛け、隣り合うセルの境目が白く透ける。1 本のパスなら境目が輪郭に
ならない。対象は各辺 MERGE_MAX_CELL 以下が MERGE_MIN_RUN 個以上続く並びだけで、
帯・棒グラフ・表の罫線は個別の図形のまま残す。編集画面 (annotate=True) はセルごとの
<rect data-el> を保つ。
"""

from __future__ import annotations

import re

from engine.pdf_engine import load_document
from export.svg_exporter import MERGE_MAX_CELL, MERGE_MIN_RUN, page_to_svg
from model.document import Page
from model.elements import Rect, RectElement, TextElement


def _cell(
    x: float, y: float, z: int, fill: str = "#231f20", stroke=None, size: float = 2
) -> RectElement:
    r = Rect(x, y, size, size)
    return RectElement(bbox=r, rect=r, fill=fill, stroke=stroke, z=z)


def _row(n: int, y: float = 10, z0: int = 0, **kw) -> list:
    """y の行に 2pt 角のセルを x=10 から隙間なく n 個並べる。z は z0 から連番。"""
    return [_cell(10 + 2 * i, y, z0 + i, **kw) for i in range(n)]


def _d(cells) -> str:
    return " ".join(
        f"M{c.rect.x:g},{c.rect.y:g}H{c.rect.x1:g}V{c.rect.y1:g}H{c.rect.x:g}Z"
        for c in cells
    )


def _page(*els) -> Page:
    pg = Page(index=0, width_pt=100, height_pt=100)
    pg.elements = list(els)
    return pg


def test_thresholds_are_as_decided():
    assert MERGE_MIN_RUN == 16
    assert MERGE_MAX_CELL == 5.0


def test_long_run_of_small_cells_becomes_one_path():
    cells = _row(16)
    svg = page_to_svg(_page(*cells))
    assert "<rect" not in svg
    paths = re.findall(r"<path [^>]*/>", svg)
    assert len(paths) == 1
    assert f'd="{_d(cells)}"' in paths[0]
    assert 'fill="#231f20"' in paths[0]
    assert 'stroke="none"' in paths[0]


def test_run_threshold():
    assert "<path" not in page_to_svg(_page(*_row(15)))
    assert page_to_svg(_page(*_row(15))).count("<rect") == 15
    assert page_to_svg(_page(*_row(16))).count("<path") == 1


def test_cell_size_threshold():
    at_limit = [_cell(10 + 5.5 * i, 10, i, size=5.0) for i in range(16)]
    over = [_cell(10 + 5.5 * i, 10, i, size=5.01) for i in range(16)]
    assert page_to_svg(_page(*at_limit)).count("<path") == 1
    assert page_to_svg(_page(*over)).count("<rect") == 16


def test_short_run_is_unchanged():
    svg = page_to_svg(_page(_cell(10, 10, 0)))
    assert (
        '<rect x="10" y="10" width="2" height="2" fill="#231f20" stroke="none" stroke-width="1"/>'
        in svg
    )
    assert "<path" not in svg


def test_different_fill_breaks_run():
    cells = _row(10) + _row(10, z0=10, fill="#ff0000")
    svg = page_to_svg(_page(*cells))
    assert svg.count("<rect") == 20
    assert "<path" not in svg


def test_large_rect_breaks_run():
    big = RectElement(
        bbox=Rect(0, 0, 40, 40),
        rect=Rect(0, 0, 40, 40),
        fill="#231f20",
        stroke=None,
        z=10,
    )
    cells = _row(10) + [big] + _row(10, y=20, z0=11)
    svg = page_to_svg(_page(*cells))
    assert svg.count("<rect") == 21
    assert "<path" not in svg


def test_text_between_breaks_run_and_keeps_order():
    t = TextElement(
        bbox=Rect(30, 30, 20, 10), text="MID", origin_x=30, origin_y=38, z=10
    )
    head, tail = _row(10), _row(10, y=20, z0=11)
    svg = page_to_svg(_page(*head, t, *tail))
    assert svg.count("<rect") == 20
    assert (
        svg.index('<rect x="10" y="10"')
        < svg.index("MID")
        < svg.index('<rect x="10" y="20"')
    )


def test_invisible_text_between_breaks_run():
    t = TextElement(
        bbox=Rect(30, 30, 20, 10),
        text="OCR",
        origin_x=30,
        origin_y=38,
        z=10,
        invisible=True,
    )
    svg = page_to_svg(_page(*_row(10), t, *_row(10, y=20, z0=11)))
    assert "OCR" not in svg
    assert svg.count("<rect") == 20


def test_stroked_rect_not_merged():
    svg = page_to_svg(_page(*_row(16, stroke="#000000")))
    assert svg.count("<rect") == 16
    assert "<path" not in svg


def test_translucent_fill_not_merged():
    svg = page_to_svg(_page(*_row(16, fill="#231f2080")))
    assert svg.count("<rect") == 16


def test_annotate_keeps_one_rect_per_cell():
    cells = _row(16)
    svg = page_to_svg(_page(*cells), annotate=True)
    assert svg.count("<rect") == 16
    assert all(f'data-el="{c.id}"' in svg for c in cells)


def test_grayscale_merged_fill_is_gray():
    svg = page_to_svg(_page(*_row(16, fill="#ff0000")), grayscale=True)
    # #ff0000 → (255*19595 + 0x8000) >> 16 = 76 = 0x4c
    assert re.search(r'<path [^>]*fill="#4c4c4c"', svg)


def test_clip_excludes_outside_rect_from_run():
    inside = _row(16)
    outside = _cell(90, 90, 16)
    svg = page_to_svg(_page(*inside, outside), clip=Rect(5, 5, 40, 20))
    assert f'd="{_d(inside)}"' in svg
    assert "M90,90" not in svg


def test_deleted_rect_is_skipped_and_neighbors_merge():
    cells = _row(17)
    cells[8].deleted = True
    svg = page_to_svg(_page(*cells))
    kept = cells[:8] + cells[9:]
    assert f'd="{_d(kept)}"' in svg


def test_output_is_deterministic():
    pg = _page(*_row(16))
    assert page_to_svg(pg) == page_to_svg(pg)


def test_qr_cells_pdf_exports_as_one_path(qr_cells_pdf):
    pg = load_document(str(qr_cells_pdf)).pages[0]
    assert sum(1 for e in pg.elements if e.kind == "rect") == 25
    svg = page_to_svg(pg)
    assert "<rect" not in svg
    paths = re.findall(r'<path d="([^"]+)"', svg)
    assert len(paths) == 1
    assert paths[0].count("M") == 25


def test_clip_counts_only_cells_inside_export():
    # 範囲内 15 個 + 範囲外 1 個。範囲外を数えに入れる実装なら 16 個でまとまってしまう。
    inside = _row(15)
    outside = _cell(90, 90, 15)
    svg = page_to_svg(_page(*inside, outside), clip=Rect(5, 5, 40, 20))
    assert "<path" not in svg
    assert svg.count("<rect") == 15 + 1  # セル 15 個 + clipPath の <rect>


def test_fill_switch_after_long_run_emits_two_paths_in_order():
    black = _row(16)
    red = _row(16, y=20, z0=16, fill="#ff0000")
    t = TextElement(
        bbox=Rect(60, 60, 20, 10), text="AFTER", origin_x=60, origin_y=68, z=32
    )
    svg = page_to_svg(_page(*black, *red, t))
    assert f'd="{_d(black)}"' in svg and f'd="{_d(red)}"' in svg
    assert (
        svg.index(f'd="{_d(black)}"') < svg.index(f'd="{_d(red)}"') < svg.index("AFTER")
    )


def test_height_only_over_limit_not_merged():
    tall = [_cell(10 + 2 * i, 10, i) for i in range(16)]
    for c in tall:
        c.rect = Rect(c.rect.x, c.rect.y, 2, 6)
        c.bbox = c.rect
    svg = page_to_svg(_page(*tall))
    assert svg.count("<rect") == 16


def test_short_hex_translucent_fill_not_merged():
    svg = page_to_svg(_page(*_row(16, fill="#0008")))
    assert svg.count("<rect") == 16


def test_negative_size_rect_not_merged():
    # 負の幅は <rect> なら描かれないが、<path> にすると逆向きのサブパスとして描かれ、
    # nonzero で重なる矩形に穴を開ける。
    cells = _row(16)
    for c in cells:
        c.rect = Rect(c.rect.x + 2, c.rect.y, -2, 2)
    svg = page_to_svg(_page(*cells))
    assert "<path" not in svg


def test_translucent_fill_with_whitespace_not_merged():
    # sanitize_color は前後の空白を落としてから受け付けるので、判定も同じ値で行う。
    svg = page_to_svg(_page(*_row(16, fill=" #231f2080 ")))
    assert "<path" not in svg


def test_out_of_clip_element_between_does_not_break_run():
    # 並びは書き出し対象の要素の中で数える。範囲外の要素が z 順で間に挟まっても途切れない。
    head, tail = _row(8), _row(8, y=12, z0=9)
    far = RectElement(
        bbox=Rect(80, 80, 10, 10),
        rect=Rect(80, 80, 10, 10),
        fill="#ff0000",
        stroke=None,
        z=8,
    )
    svg = page_to_svg(_page(*head, far, *tail), clip=Rect(5, 5, 40, 20))
    assert f'd="{_d(head + tail)}"' in svg
