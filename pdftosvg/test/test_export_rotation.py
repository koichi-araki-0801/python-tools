"""向きのある文字 (``TextElement.rotation``) の書き出し (``export/svg_exporter.py``)。

90/270 の文字は表示上の bbox が縦長になる。そのまま横書きで幅を合わせると細い幅へ潰れる
ので、「回転前の箱」(``local_box``) で今の組み方をして ``<text>`` 全体を回す。
"""
from __future__ import annotations

import re

from export import cover, svg_exporter
from export.svg_exporter import _fmt
from model import text_wrap
from model.elements import Rect, TextElement, local_box


def _el(rotation, **kw):
    # 表示上 縦長の箱 (幅 16.5 × 高さ 98.7) に横書きの文字列、origin は箱の左下
    base = dict(bbox=Rect(100, 601.3, 16.5, 98.7), text="Hello World 12345",
                font_size=12, origin_x=113, origin_y=700, rotation=rotation)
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


def test_overflow_uses_local_box():
    el = _el(90, text="とても長い置換語とても長い置換語", original_text="x")
    # 縦長の bbox の幅 16.5 ではなく、回転前の箱の幅 98.7 で判定する
    assert text_wrap.element_overflow(el) == text_wrap.element_overflow(
        _el(0, bbox=local_box(el.bbox, 90), text=el.text, original_text="x"))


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
    el = _el(90, text="一行目\n二行目\n三行目\n四行目", original_text="x",
             manual_cover=True, invisible=True)
    svg = svg_exporter._cover_svg(el, cover.CoverColors("#ffffff", "#000000", False))
    m = re.search(r'<rect x="([\d.]+)" y="([\d.]+)" width="([\d.]+)" height="([\d.]+)"', svg)
    x, y, w, h = map(float, m.groups())
    assert (y, h) == (601.3, 98.7)
    assert x < 100 and w > 16.5
