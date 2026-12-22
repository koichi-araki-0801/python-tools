"""向きのある文字 (``TextElement.rotation``) の書き出し (``export/svg_exporter.py``)。

90/270 の文字は表示上の bbox が縦長になる。そのまま横書きで幅を合わせると細い幅へ潰れる
ので、「回転前の箱」(``local_box``) で今の組み方をして ``<text>`` 全体を回す。
"""

from __future__ import annotations

import re

import pytest
from dictionary import apply as dict_apply
from dictionary.store import DictionaryStore
from export import cover, svg_exporter
from export.svg_exporter import _fmt
from model import text_wrap
from model.document import Page
from model.elements import Rect, TextElement


def _el(rotation, **kw):
    # 表示上 縦長の箱 (幅 16.5 × 高さ 98.7) に横書きの文字列、origin は箱の左下
    base = dict(
        bbox=Rect(100, 601.3, 16.5, 98.7),
        text="Hello World 12345",
        font_size=12,
        origin_x=113,
        origin_y=700,
        rotation=rotation,
    )
    base.update(kw)
    return TextElement(**base)


def test_unedited_rotated_text_uses_run_length():
    svg = svg_exporter._text_to_svg(_el(270))
    assert 'transform="rotate(270 113 700)"' in svg
    assert 'textLength="98.7"' in svg


def test_horizontal_text_unchanged():
    el = _el(0, bbox=Rect(72, 87.1, 98.7, 16.5), origin_x=72, origin_y=100)
    assert "transform" not in svg_exporter._text_to_svg(el)


def test_replaced_rotated_text_rotates_about_center():
    el = _el(90, text="置換語", original_text="Hello World 12345")
    svg = svg_exporter._text_to_svg(el)
    cx, cy = 100 + 16.5 / 2, 601.3 + 98.7 / 2
    assert f'transform="rotate(90 {_fmt(cx)} {_fmt(cy)})"' in svg


def test_short_word_fits_local_box():
    # 3 文字 (約 36pt) は縦長の bbox の幅 16.5 には収まらないが、回転前の幅 98.7 には収まる
    assert text_wrap.element_overflow(_el(90, text="置換語", original_text="x")) is None


def test_multiline_rotated_cover_transforms_outer_text():
    el = _el(90, text="一行目\n二行目", original_text="x", manual_cover=True)
    svg = svg_exporter._text_to_svg(el, edited=True)
    assert svg.startswith("<text transform=")
    assert svg.count("transform") == 1


def test_rotated_cover_rect_widens_across_lines():
    # 90 の上書きで行が増えると、行は表示上の横へ並ぶ。矩形は縦でなく横へ広がる。
    el = _el(
        90,
        text="一行目\n二行目\n三行目\n四行目",
        original_text="x",
        manual_cover=True,
        invisible=True,
    )
    colors = cover.CoverColors("#ffffff", "#000000", False)
    svg = svg_exporter._cover_svg(el, colors, colors.foreground)
    m = re.search(
        r'<rect x="([\d.]+)" y="([\d.]+)" width="([\d.]+)" height="([\d.]+)"', svg
    )
    x, y, w, h = map(float, m.groups())
    assert (y, h) == (601.3, 98.7)
    assert x < 100 and w > 16.5


# 全角約物 1 文字の未編集の文字。表示上の bbox (100, 600)-(112, 612) の 12pt 角に置き、
# 角度ごとに origin を「字の進む向きの手前の端・ベースライン側」に取る。
# 期待値は、回した後の字面の寄せ先 (end は進む先の端の中央、middle は bbox の中心)。
_PUNCT_BOX = Rect(100, 600, 12, 12)
_PUNCT_CASES = [
    # rotation, origin, end の点, middle の点
    (90, (100, 600), (100, 612), (100, 606)),
    (180, (112, 600), (100, 600), (106, 600)),
    (270, (112, 612), (112, 600), (112, 606)),
]


def _rotate_point(x, y, rotation, cx, cy):
    """SVG の rotate(rotation cx cy) で点 (x, y) を写す。"""
    turn = {
        90: lambda dx, dy: (-dy, dx),
        180: lambda dx, dy: (-dx, -dy),
        270: lambda dx, dy: (dy, -dx),
    }[rotation]
    dx, dy = turn(x - cx, y - cy)
    return cx + dx, cy + dy


def _drawn_point(svg):
    m = re.search(
        r'transform="rotate\((\d+) ([\d.]+) ([\d.]+)\)" x="([\d.]+)" y="([\d.]+)"', svg
    )
    rotation, cx, cy, x, y = m.groups()
    return _rotate_point(float(x), float(y), int(rotation), float(cx), float(cy))


@pytest.mark.parametrize("rotation, origin, end, middle", _PUNCT_CASES)
def test_rotated_punct_end_lands_on_far_edge(rotation, origin, end, middle):
    el = TextElement(
        bbox=_PUNCT_BOX,
        text="（",
        font_size=12,
        origin_x=origin[0],
        origin_y=origin[1],
        rotation=rotation,
    )
    svg = svg_exporter._text_to_svg(el)
    assert 'text-anchor="end"' in svg
    assert _drawn_point(svg) == pytest.approx(end)


@pytest.mark.parametrize("rotation, origin, end, middle", _PUNCT_CASES)
def test_rotated_punct_middle_lands_on_center(rotation, origin, end, middle):
    el = TextElement(
        bbox=_PUNCT_BOX,
        text="・",
        font_size=12,
        origin_x=origin[0],
        origin_y=origin[1],
        rotation=rotation,
    )
    svg = svg_exporter._text_to_svg(el)
    assert 'text-anchor="middle"' in svg
    assert _drawn_point(svg) == pytest.approx(middle)


def test_rotated_candidate_warning_uses_local_box(tmp_path):
    # 置換前の候補も、置換後 (element_overflow) と同じ「回転前の箱」の幅で判定する
    el = _el(90)
    pg = Page(index=0, width_pt=300.0, height_pt=800.0)
    pg.elements.append(el)
    store = DictionaryStore(tmp_path / "d.json")
    store.add("Hello World 12345", "置換語")
    plans = dict_apply.plan_replacements(pg, store)
    store.close()
    assert len(plans) == 1 and plans[0].warning is None
