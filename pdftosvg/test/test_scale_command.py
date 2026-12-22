"""`ScaleCommand` と `scaleElements`: 選んだ要素を座標ごと拡大縮小する (Undo 可)。"""

import copy
import math
import re

import pytest
from dictionary.store import DictionaryStore
from export import svg_exporter
from model import text_wrap
from model.document import Document, Page
from model.elements import (
    DictMatch,
    ImageElement,
    LineElement,
    ManualStyle,
    PathElement,
    Rect,
    RectElement,
)
from model.geometry_ops import AxisMap, map_path_d
from web import rpc_methods
from web.commands import (
    ReplaceTextCommand,
    RevertDictMatchCommand,
    ScaleCommand,
    UpdateCoverCommand,
    clone_for_paste,
)
from web.rpc_methods import WebSession
from web.undo_stack import UndoStack

from .test_export_stretch import _KINDS, _el


def _page(*els, w=500.0, h=500.0):
    return Page(index=0, width_pt=w, height_pt=h, elements=list(els))


def _scale(page, els, ox, oy, sx, sy):
    cmd = ScaleCommand(page, els, ox, oy, sx, sy)
    cmd.redo()
    return cmd


def _near(r, x, y, w, h):
    assert (r.x, r.y, r.w, r.h) == pytest.approx((x, y, w, h))


def test_map_path_d_scales_about_a_point():
    m = AxisMap.scale_about(10, 10, 2, 3)
    assert map_path_d("M10,10 L20,10 H30 V40 Z", m) == ("M10,10 L30,10 H50 V100 Z")
    with pytest.raises(ValueError):
        map_path_d("M0,0 l1,1", m)


def test_scale_each_kind_keeps_line_widths():
    ln = LineElement(bbox=Rect(10, 10, 20, 0), x0=10, y0=10, x1=30, y1=10, width=1.5)
    rc = RectElement(bbox=Rect(10, 10, 20, 10), rect=Rect(10, 10, 20, 10))
    pa = PathElement(bbox=Rect(10, 10, 10, 10), d="M10,10 L20,20 Z", stroke_width=2)
    im = ImageElement(
        bbox=Rect(20, 20, 10, 10), rect=Rect(20, 20, 10, 10), clip_d="M20,20 L30,30 Z"
    )
    _scale(_page(ln, rc, pa, im), [ln, rc, pa, im], 10, 10, 2, 3)
    assert (ln.x0, ln.y0, ln.x1, ln.y1, ln.width) == (10, 10, 50, 10, 1.5)
    _near(rc.rect, 10, 10, 40, 30)
    _near(rc.bbox, 10, 10, 40, 30)
    assert rc.stroke_width == 1.0
    assert pa.d == "M10,10 L30,40 Z" and pa.stroke_width == 2
    _near(im.rect, 30, 40, 20, 30)
    assert im.clip_d == "M30,40 L50,70 Z" and im.stretched


def test_uniform_scale_does_not_mark_image_stretched():
    im = ImageElement(bbox=Rect(0, 0, 10, 10), rect=Rect(0, 0, 10, 10))
    _scale(_page(im), [im], 0, 0, 2, 2)
    assert not im.stretched


def test_scale_keeps_z():
    a, b = _el("raw", z=1), _el("raw", z=5)
    _scale(_page(a, b), [a], 0, 0, 2, 2)
    assert (a.z, b.z) == (1, 5)


@pytest.mark.parametrize(
    "rect,size",
    [
        (Rect(10, 20, 100, 0.5), (200, 0.5)),  # 横罫
        (Rect(10, 20, 0.5, 100), (0.5, 200)),  # 縦罫
        (Rect(10, 20, 3, 3), (6, 6)),  # QR のセル
        (Rect(10, 20, 100, 5), (200, 10)),  # 帯
    ],
)
def test_thin_filled_rect_keeps_its_thickness(rect, size):
    """塗りだけの細い矩形は罫線なので、線と同じく太さを変えず中心だけ動かす。"""
    rc = RectElement(bbox=rect, rect=rect, stroke=None, fill="#000000")
    _scale(_page(rc), [rc], 10, 10, 2, 2)
    cx, cy = rect.x + rect.w / 2, rect.y + rect.h / 2
    assert rc.rect.x + rc.rect.w / 2 == pytest.approx(10 + (cx - 10) * 2)
    assert rc.rect.y + rc.rect.h / 2 == pytest.approx(10 + (cy - 10) * 2)
    assert (rc.rect.w, rc.rect.h) == pytest.approx(size)
    assert rc.bbox == rc.rect


def _bars(xs, w=1.0, h=30.0):
    boxes = [Rect(x, 10, w, h) for x in xs]
    return [RectElement(bbox=r, rect=r, stroke=None, fill="#000000") for r in boxes]


def test_packed_thin_rects_scale_as_one_picture():
    """バーコードや帯を積んだ塗りは罫線ではないので、幅と間隔を同じ比で伸ばす。"""
    bars = _bars([10, 12, 14, 16, 18])
    _scale(_page(*bars), bars, 10, 10, 3, 1)
    assert [b.rect.x for b in bars] == pytest.approx([10, 16, 22, 28, 34])
    assert [b.rect.w for b in bars] == pytest.approx([3] * 5)


def test_table_rules_keep_their_thickness():
    """行の間隔をあけて並ぶ罫線と、端をつないだ短い罫線は、並んでいても罫線のまま。"""
    rows = [Rect(10, y, 100, 0.5) for y in (10, 18, 26, 34, 42)]
    joined = [Rect(x, 60, 20, 0.5) for x in (10, 30, 50, 70, 90)]
    els = [
        RectElement(bbox=r, rect=r, stroke=None, fill="#000000") for r in rows + joined
    ]
    _scale(_page(*els), els, 0, 0, 2, 3)
    assert [e.rect.h for e in els] == pytest.approx([0.5] * 10)
    assert els[0].rect.w == pytest.approx(200)


def test_scaling_back_restores_the_plain_drawing():
    t = _el("short")
    before = svg_exporter._text_to_svg(t)
    page = _page(t)
    for sx, sy in ((3, 7), (0.1, 0.3), (1 / 3 / 0.1, 1 / 7 / 0.3)):
        _scale(page, [t], 0, 0, sx, sy)
    assert t.stretch_x == 1.0
    assert svg_exporter._text_to_svg(t) == before


def test_uniform_scale_scales_every_text_size():
    t = _el("wrap", manual_style=ManualStyle(size=9.0))
    _scale(_page(t), [t], 0, 0, 1.5, 1.5)
    assert t.stretch_x == 1.0
    assert t.font_size == pytest.approx(15)
    assert t.line_pitch == pytest.approx(18)
    assert t.manual_style.size == pytest.approx(13.5)
    assert (t.origin_x, t.origin_y) == pytest.approx((60, 111))
    assert t.wrap_first_baseline == pytest.approx(75)


def test_free_scale_keeps_the_ratio_in_stretch():
    t = _el("short")
    _scale(_page(t), [t], 0, 0, 3, 2)
    assert t.font_size == pytest.approx(20) and t.stretch_x == pytest.approx(1.5)
    r = _el("short", rotation=90)  # 縦に進む文字は、画面の横が字の縦
    _scale(_page(r), [r], 0, 0, 3, 2)
    assert r.font_size == pytest.approx(30) and r.stretch_x == pytest.approx(2 / 3)


def _drawn_xy(el):
    """SVG に書いた x / y へ行列を当てた、実際に描かれる位置 (横書き)。"""
    svg = svg_exporter._text_to_svg(el)
    x, y = (float(re.search(rf' {a}="([^"]+)"', svg).group(1)) for a in "xy")
    m = re.search(r"matrix\(([^)]*)\)", svg)
    if m:
        k, _, _, _, e, _ = map(float, m.group(1).split())
        x = x * k + e
    return x, y


def _drawn_length(el):
    """`textLength` で幅を決めた文字の、行列を当てた後の幅。幅を決めていなければ None。"""
    svg = svg_exporter._text_to_svg(el)
    m = re.search(r'textLength="([^"]+)"', svg)
    k = re.search(r"matrix\((\S+)", svg)
    return m and float(m.group(1)) * (float(k.group(1)) if k else 1)


@pytest.mark.parametrize("kind", _KINDS)
@pytest.mark.parametrize("sx,sy", [(2, 2), (3, 1), (1, 2.5), (0.7, 0.9)])
def test_drawn_text_follows_the_scaled_point(kind, sx, sy):
    """どの描き方でも、描く位置は元の位置を拡大縮小した点になり、行分けは変わらない。"""
    el = _el(kind)
    x, y = _drawn_xy(el)
    rows = text_wrap.element_lines(el)
    length = _drawn_length(el)
    _scale(_page(el), [el], 20, 30, sx, sy)
    assert _drawn_xy(el) == pytest.approx(
        (20 + (x - 20) * sx, 30 + (y - 30) * sy), abs=0.01
    )
    assert text_wrap.element_lines(el) == rows
    if length is None:
        assert _drawn_length(el) is None
    else:
        assert _drawn_length(el) == pytest.approx(length * sx, abs=0.01)


def _replaced_pair():
    a, b = _el("raw", dict_match=None), _el("raw", dict_match=None)
    b.bbox, b.origin_y = Rect(40, 72, 80, 12), 82
    page = _page(a, b)
    ReplaceTextCommand(
        a,
        "訳語",
        DictMatch("Abc Abc", "訳語"),
        extras=[b],
        new_bbox=Rect(40, 60, 80, 24),
        wrap_align="left",
        baseline_y=82,
    ).redo()
    return page, a, b


def test_revert_after_scale_restores_the_scaled_original():
    page, a, b = _replaced_pair()
    _scale(page, [a], 0, 0, 2, 3)
    RevertDictMatchCommand(a, [b]).redo()
    assert a.text == "Abc" and not b.deleted
    _near(a.bbox, 80, 180, 160, 36)
    _near(b.bbox, 80, 216, 160, 36)
    assert (a.origin_y, b.origin_y) == pytest.approx((210, 246))
    assert a.stretch_x == b.stretch_x == pytest.approx(2 / 3)
    assert a.font_size == b.font_size == pytest.approx(30)


def test_undo_restores_everything():
    page, a, _b = _replaced_pair()
    im = ImageElement(bbox=Rect(0, 0, 9, 9), rect=Rect(0, 0, 9, 9))
    cover = _el("cover", manual_style=ManualStyle(size=8.0))
    page.elements += [im, cover]
    before = copy.deepcopy(page.elements)
    stack = UndoStack()
    stack.push(ScaleCommand(page, [a, im, cover], 5, 5, 2, 3))
    assert page.elements != before
    stack.undo()
    assert page.elements == before


def test_clone_keeps_the_scaled_size():
    t = _el("short")
    _scale(_page(t), [t], 0, 0, 3, 2)
    [c] = clone_for_paste([t], 0, 0, 0)
    assert (c.font_size, c.stretch_x, c.bbox) == (t.font_size, t.stretch_x, t.bbox)


def test_redrawing_a_cover_drops_the_stretch():
    t = _el("cover")
    _scale(_page(t), [t], 0, 0, 3, 1)
    cmd = UpdateCoverCommand(t, Rect(0, 0, 50, 20), None, 14.0)
    cmd.redo()
    assert t.stretch_x == 1.0
    cmd.undo()
    assert t.stretch_x == pytest.approx(3)


# ---- RPC ----


def _session(tmp_path, *els, **kw):
    s = WebSession(DictionaryStore(tmp_path / "d.json"), UndoStack())
    s.docs = [Document(source_path="a.pdf", pages=[_page(*els, **kw)])]
    return s


def _call(s, els, ox, oy, sx, sy):
    args = dict(fileIndex=0, pageInFile=0, ox=ox, oy=oy, sx=sx, sy=sy)
    args["elIds"] = [e.id for e in els]
    return rpc_methods.dispatch(s, "scaleElements", args)


def _box(x, y, w, h):
    return RectElement(bbox=Rect(x, y, w, h), rect=Rect(x, y, w, h))


# (箱, 基準点, 比) -> 200 x 100 のページで実際に当たる比。JS の `scaleLimit` と同じ表
SCALE_LIMIT_CASES = [
    ((20, 10, 40, 20), (20, 10), (2, 2), (2, 2)),
    ((20, 10, 40, 20), (20, 10), (9, 9), (4.5, 4.5)),  # 同じ比は、きつい方で揃える
    ((20, 10, 40, 20), (20, 10), (9, 2), (4.5, 2)),  # 別々なら軸ごと
    ((20, 10, 40, 20), (60, 30), (9, 9), (1.5, 1.5)),  # 右下が基準: 左と上の端
    ((20, 10, 40, 20), (20, 10), (0.01, 0.01), (0.1, 0.1)),  # 長い辺が 4pt
    ((20, 10, 40, 20), (20, 10), (0.01, 0.01001), (0.1, 0.2)),
    ((20, 10, 40, 0), (20, 10), (3, 3), (3, 3)),  # 水平線
    ((20, 10, 40, 0), (20, 10), (3, 0.5), (3, 1)),
    ((20, 10, 3, 2), (20, 10), (0.5, 0.5), (1, 1)),  # もう小さい
    (
        (-10, 10, 40, 20),
        (30, 30),
        (1.2, 1.2),
        (1.2, 1.2),
    ),  # もとからはみ出した左は数えない
    ((20, 10, 40, 20), (30, 15), (9, 9), (3, 3)),  # 基準点が箱の中: 左と上で止まる
    ((20, 10, 40, 20), (10, 5), (9, 9), (3.8, 3.8)),  # 基準点が箱の外
]


@pytest.mark.parametrize("box,origin,want,got", SCALE_LIMIT_CASES)
def test_scale_is_limited_to_the_page(tmp_path, box, origin, want, got):
    el = _box(*box)
    s = _session(tmp_path, el, w=200.0, h=100.0)
    r = _call(s, [el], *origin, *want)
    assert (r["sx"], r["sy"]) == pytest.approx(got)
    assert el.bbox.w == pytest.approx(box[2] * got[0])


def _fill(x, y, w, h):
    r = Rect(x, y, w, h)
    return RectElement(bbox=r, rect=r, stroke=None, fill="#000000")


@pytest.mark.parametrize(
    "rule,across,along",
    [
        (_fill(20, 10, 0.5, 40), (61, 1), (1, 2)),  # 縦罫
        (_fill(20, 10, 40, 0.5), (1, 21), (2, 1)),  # 横罫
    ],
)
def test_single_rule_does_not_shift_across_its_thickness(tmp_path, rule, across, along):
    """罫線は太さを変えないので、太さの向きに伸ばしても位置がずれず、Undo も積まれない。"""
    s = _session(tmp_path, rule)
    before = rule.rect
    assert _call(s, [rule], 20, 10, *across) == {"sx": 1, "sy": 1}
    assert rule.rect == before and not s.undo.canUndo()
    r = _call(s, [rule], 20, 10, *(a * b for a, b in zip(across, along)))
    assert (r["sx"], r["sy"]) == pytest.approx(along)
    assert (rule.rect.x, rule.rect.y) == (before.x, before.y)


def test_thin_elements_other_than_a_single_rule_scale_both_ways(tmp_path):
    """細い枠・細い画像と、離れた罫線の組は、細い向きにも伸びる。"""
    r = Rect(20, 10, 1.5, 40)
    framed = RectElement(bbox=r, rect=r, stroke="#000000", fill=None)
    image = ImageElement(bbox=r, rect=r)
    for el in (framed, image):
        s = _session(tmp_path, el)
        assert _call(s, [el], 20, 10, 3, 1)["sx"] == 3
        assert el.bbox.w == pytest.approx(4.5)
    pair = [_fill(20, 10, 0.5, 40), _fill(60, 10, 0.5, 40)]
    s = _session(tmp_path, *pair)
    assert _call(s, pair, 20, 10, 2, 1)["sx"] == 2
    assert pair[1].rect.x == pytest.approx(100.25)


def test_scale_that_changes_nothing_is_not_undoable(tmp_path):
    el = _box(20, 10, 180, 20)
    s = _session(tmp_path, el, w=200.0, h=100.0)
    assert _call(s, [el], 20, 10, 2, 2) == {"sx": 1, "sy": 1}
    assert not s.undo.canUndo()


@pytest.mark.parametrize("bad", [0, -1, math.nan, math.inf, "2", None, True])
def test_scale_rejects_bad_ratio(tmp_path, bad):
    el = _box(20, 10, 40, 20)
    s = _session(tmp_path, el)
    with pytest.raises(ValueError):
        _call(s, [el], 20, 10, bad, 1)
    with pytest.raises(ValueError):
        _call(s, [el], 20, 10, 1, bad)


def test_scale_rejects_unknown_elements_and_blocked_page(tmp_path):
    el = _box(20, 10, 40, 20)
    s = _session(tmp_path, el)
    with pytest.raises(ValueError):
        _call(s, [], 20, 10, 2, 2)
    with pytest.raises(ValueError):
        _call(s, [_box(0, 0, 1, 1)], 20, 10, 2, 2)
    s.docs[0].pages[0].is_scanned = True
    with pytest.raises(ValueError, match="スキャン"):
        _call(s, [el], 20, 10, 2, 2)
