"""手順 3 の RPC のうち、選択・削除・移動・拡大縮小・切り取りと貼り付け。

操作の取り消しとやり直しは `test_commands.py` が表で確かめる。
"""

from __future__ import annotations

import math
import time

import pytest
from engine import pdf_engine
from model import cell_frame
from model.document import Document, Page
from model.elements import (
    Dash,
    DictMatch,
    ImageElement,
    LineElement,
    PathElement,
    Rect,
    RectElement,
)
from model.geometry_ops import path_contains, path_outlines

from .builders import by_id, call, open_session, remove_file, sample_page, text


@pytest.fixture
def s():
    return open_session(sample_page())


@pytest.fixture
def body(s):
    """1 ページ目の本文「A-1042」。箱は (10, 40, 60, 12)。"""
    return s.docs[0].pages[0].elements[1]


def _add_page(s, *els, w=200, h=300) -> Page:
    pg = Page(1, w, h, elements=list(els))
    s.docs[0].pages.append(pg)
    return pg


def _ocr():
    """画像の上の透明な文字。これがあるページでは、文字や線を動かせない。"""
    return text("OCR", 10, 22, invisible=True)


def _xy(el):
    return el.bbox.x, el.bbox.y


# ---- 削除と、1 件ずつ戻す ----


def test_restore_elements_restores_only_the_requested_element(s, body):
    header = s.docs[0].pages[0].elements[0]
    for el in (header, body):  # 2 回に分けて削除し、古い方だけを戻す
        call(s, "applyDelete", elIds=[el.id])
    assert header.deleted and body.deleted
    call(s, "restoreElements", elIds=[header.id])
    assert not header.deleted and body.deleted
    assert [r["elId"] for r in call(s, "removedList")["removed"]] == [body.id]


def test_restore_elements_ignores_live_or_unknown_ids(s, body):
    call(s, "restoreElements", elIds=[body.id, 99999])
    assert not body.deleted and not s.undo.canUndo()


_CELL = {"x": 5, "y": 98, "w": 80, "h": 20}


@pytest.mark.parametrize(
    "args,deleted",
    [
        ({"rect": _CELL}, ["cell"]),  # 表の罫線は残す
        # 丸ごと入るものは、種類を問わず消す
        (
            {"rect": {"x": 0, "y": 0, "w": 200, "h": 300}, "textOnly": False},
            ["cell", "line", "bar", "path", "image", "cover", "border"],
        ),
        # 手で置いた文字は消し、手で置いた枠線は残す
        ({"rect": {"x": 0, "y": 140, "w": 100, "h": 40}}, ["cover"]),
        ({"rect": {"x": 28, "y": 120, "w": 20, "h": 4}}, []),  # 罫線しか無い
        ({"rect": {"x": 150, "y": 150, "w": 10, "h": 10}}, []),
        ({"rect": {"x": 150, "y": 250, "w": 200, "h": 200}}, []),  # ページの外まで
    ],
    ids="default all placed rules-only empty past-the-edge".split(),
)
def test_delete_region(args, deleted):
    cover = text("上書き", 10, 162, invisible=True, manual_cover=True)
    cover.dict_match = DictMatch(source="", target="上書き")
    bar, border = Rect(30, 95, 1, 30), Rect(8, 148, 50, 16)
    els = {
        "cell": text("セル", 10, 112),
        "line": LineElement(bbox=Rect(0, 105, 100, 0), x0=0, y0=105, x1=100, y1=105),
        "bar": RectElement(bbox=bar, rect=bar, fill="#000"),
        "path": PathElement(bbox=Rect(40, 95, 0, 30), d="M40 95 L40 125"),
        "image": ImageElement(bbox=Rect(150, 200, 20, 20), rect=Rect(150, 200, 20, 20)),
        "cover": cover,
        "border": RectElement(bbox=border, rect=border, manual_border=True),
    }
    s = open_session(Page(0, 200, 300, elements=list(els.values())))
    assert call(s, "deleteRegion", **args) == {"deleted": len(deleted), "kept": 0}
    assert [name for name, el in els.items() if el.deleted] == deleted
    assert s.undo.canUndo() == bool(deleted)


_AREA = {"x": 80, "y": 90, "w": 40, "h": 40}  # x 80..120、y 90..130


def _segment(x0, y0, x1, y1, **kw):
    box = Rect.from_xyxy(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
    return LineElement(bbox=box, x0=x0, y0=y0, x1=x1, y1=y1, **kw)


def _box(x0, y0, x1, y1, **kw):
    box = Rect.from_xyxy(x0, y0, x1, y1)
    return RectElement(bbox=box, rect=box, **kw)


def _drawn(d, x0, y0, x1, y1, **kw):
    return PathElement(bbox=Rect.from_xyxy(x0, y0, x1, y1), d=d, **kw)


def _drawn_at(els):
    """描く所を、線は通る点、ほかは箱の角の並びで返す (パスは、ひと続きの線ごとに分ける)。"""
    out = []
    for e in els:
        if isinstance(e, LineElement):
            lines = [[(e.x0, e.y0), (e.x1, e.y1)]]
        elif isinstance(e, PathElement):
            lines = [[step[-1] for step in line] for line in path_outlines(e.d)]
        else:
            lines = [[(e.bbox.x, e.bbox.y), (e.bbox.x1, e.bbox.y1)]]
        out += [tuple(round(v, 2) for p in line for v in p) for line in lines]
    return sorted(out)


_TWO_RULES = "M20 100 L180 100 M20 120 L180 120"
_ROUNDED = "M20 100 L170 100 C180 100 180 110 180 120"
_CIRCLE = "M20 110 C20 0 180 0 180 110 C180 220 20 220 20 110 Z"
# 罫線・罫線の角の小さな四角・見出しの塗りを、1 つのパスで塗ったもの
_FILLED_TABLE = "M20,100H180V100.5H20Z M100,100H100.5V100.5H100Z M20,140H180V170H20Z"
_HEADING = (20, 140, 180, 140, 180, 170, 20, 170, 20, 140)
_FILL = {"stroke": None, "fill": "#ccc"}


@pytest.mark.parametrize(
    "el,left",
    [
        # 範囲からはみ出す線は、囲んだ分だけ消える
        (_segment(20, 100, 180, 100), [(20, 100, 80, 100), (120, 100, 180, 100)]),
        (_segment(100, 180, 100, 20), [(100, 90, 100, 20), (100, 180, 100, 130)]),
        (_segment(20, 90, 180, 130), [(20, 90, 80, 105), (120, 115, 180, 130)]),
        (
            _box(20, 100, 180, 102.5, **_FILL),
            [(20, 100, 80, 102.5), (120, 100, 180, 102.5)],
        ),
        (
            _drawn(_TWO_RULES, 20, 100, 180, 120),
            [
                (20, 100, 80, 100),
                (20, 120, 80, 120),
                (120, 100, 180, 100),
                (120, 120, 180, 120),
            ],
        ),
        (
            _box(100, 60, 180, 110),  # 左の辺と下の辺が範囲にかかる枠
            [(100, 90, 100, 60, 180, 60, 180, 110, 120, 110)],
        ),
        (
            _drawn(_ROUNDED, 20, 100, 180, 120),
            [(20, 100, 80, 100), (120, 100, 170, 100, 180, 120)],
        ),
        (
            _drawn(_FILLED_TABLE, 20, 100, 180, 170, **_FILL),
            [
                (20, 100, 80, 100, 80, 100.5, 20, 100.5, 20, 100),
                _HEADING,
                (120, 100, 180, 100, 180, 100.5, 120, 100.5, 120, 100),
            ],
        ),
        (_segment(90, 100, 110, 100), []),  # 丸ごと入る
        # 線が範囲に入らなければ、元の要素のまま
        (_box(20, 20, 180, 180), None),
        (_box(20, 20, 180, 180, manual_border=True), None),
        (_drawn(_CIRCLE, 20, 27.5, 180, 192.5), None),
        (_segment(20, 100, 80.05, 100), None),
        (_box(20, 128, 180, 131, **_FILL), [(20, 128, 80, 131), (120, 128, 180, 131)]),
        (_box(20, 129, 180, 132, **_FILL), None),  # 太さの中心が範囲の外
        # 太い塗りと画像は残す (背景やスキャン画像を失わない)
        (_box(20, 95, 180, 125, **_FILL), None),
        (ImageElement(bbox=Rect(0, 0, 200, 300), rect=Rect(0, 0, 200, 300)), None),
    ],
    ids="rule vertical slanted thin-fill path frame rounded filled-table inside"
    " around around-manual around-circle graze center-in center-out band image".split(),
)
def test_delete_region_cuts_lines(el, left):
    """「線や図形も消す」では囲んだ中だけが消え、外は変わらない。取り消しで元の要素に戻る。"""
    s = open_session(Page(0, 200, 300, elements=[el]))
    pg = s.docs[0].pages[0]
    before = _drawn_at([el])
    out = call(s, "deleteRegion", rect=_AREA, textOnly=False)
    if left is None:
        assert pg.elements == [el] and not s.undo.canUndo()
        assert out == {"deleted": 0, "kept": 0}
        return
    assert _drawn_at(pg.live_elements()) == sorted(left)
    assert out["deleted"] and not out["kept"]
    s.undo.undo()
    assert pg.elements == [el] and not el.deleted and _drawn_at([el]) == before


def test_delete_region_keeps_dash_positions():
    """破線は、切った後も模様の位置がずれない。"""
    dash = Dash((3, 2), offset=1)
    rule = _segment(20, 100, 180, 100, dash=dash)
    path = _drawn("M20 120 L180 120", 20, 120, 180, 120, dash=dash)
    s = open_session(Page(0, 200, 300, elements=[rule, path]))
    call(s, "deleteRegion", rect=_AREA, textOnly=False)
    live = s.docs[0].pages[0].live_elements()
    assert sorted(e.dash.offset for e in live) == pytest.approx([1, 1, 101, 101])


def test_delete_region_cuts_curves_at_the_edge():
    path = _drawn("M20 110 C60 60 140 160 180 110", 20, 60, 180, 160)
    s = open_session(Page(0, 200, 300, elements=[path]))
    call(s, "deleteRegion", rect=_AREA, textOnly=False)
    left, right = _drawn_at(s.docs[0].pages[0].live_elements())
    assert left[:2] == (20, 110) and left[-2] == 80
    assert right[0] == 120 and right[-2:] == (180, 110)


def test_delete_region_separates_the_fill_from_a_cut_border():
    """塗りのある枠では、枠線だけを切って塗りは残す。"""
    box = _box(20, 100, 180, 180, fill="#ccc")
    s = open_session(Page(0, 200, 300, elements=[box]))
    call(s, "deleteRegion", rect=_AREA, textOnly=False)
    fill, border = s.docs[0].pages[0].live_elements()
    assert (fill.fill, fill.stroke, fill.rect) == ("#ccc", None, box.rect)
    assert (border.fill, border.stroke) == (None, box.stroke)


def test_moving_a_cut_box_keeps_the_border_over_its_fill():
    """切った枠の塗りと枠線は同じ重なり順なので、選んだ順でなくページの並びの順に動かす。"""
    s = open_session(Page(0, 200, 300, elements=[_box(20, 100, 180, 180, fill="#ccc")]))
    call(s, "deleteRegion", rect=_AREA, textOnly=False)
    pg = s.docs[0].pages[0]
    for _ in range(8):  # id が進むと集合の並びが替わる
        ids = [e.id for e in pg.live_elements()]
        call(s, "copyElements", elIds=ids)
        call(s, "applyDelete", elIds=ids)
        call(s, "pasteElements")
        call(s, "moveElements", elIds=[e.id for e in pg.live_elements()], dx=1, dy=1)
        assert [bool(e.fill) for e in pg.live_elements()] == [True, False]


def test_delete_region_cuts_a_thin_box_with_its_fill():
    box = _box(20, 100, 180, 100.5, fill="#000")
    s = open_session(Page(0, 200, 300, elements=[box]))
    call(s, "deleteRegion", rect=_AREA, textOnly=False)
    for x0, x1 in (
        (line[0], line[-2]) for line in _drawn_at(s.docs[0].pages[0].live_elements())
    ):
        assert max(x0, x1) <= 80 or min(x0, x1) >= 120


def test_delete_region_keeps_untouched_dashes_in_one_path():
    d = "M20 100 L180 100 M20 200 L180 200 M20 220 L180 220"
    path = _drawn(d, 20, 100, 180, 220, dash=Dash((3, 2)))
    s = open_session(Page(0, 200, 300, elements=[path]))
    call(s, "deleteRegion", rect=_AREA, textOnly=False)
    assert len(s.docs[0].pages[0].live_elements()) == 2


def test_delete_region_keeps_a_hole_in_a_fill():
    """逆回りの細い矩形で開けた穴は、範囲の外では穴のまま残る。"""
    d = "M20,60H180V140H20Z M20,100V101H180V100Z"
    path = _drawn(d, 20, 60, 180, 140, **_FILL)
    s = open_session(Page(0, 200, 300, elements=[path]))
    call(s, "deleteRegion", rect=_AREA, textOnly=False)
    (left,) = s.docs[0].pages[0].live_elements()
    assert path_contains(left.d, 50, 80) and not path_contains(left.d, 50, 100.5)


def test_delete_region_reports_a_manual_border_left_behind():
    el = _box(100, 60, 180, 110, manual_border=True)
    s = open_session(Page(0, 200, 300, elements=[el]))
    out = call(s, "deleteRegion", rect=_AREA, textOnly=False)
    assert out == {"deleted": 0, "kept": 1}
    assert s.docs[0].pages[0].elements == [el]


def test_delete_region_restores_a_cut_piece_from_the_list():
    s = open_session(Page(0, 200, 300, elements=[_segment(20, 100, 180, 100)]))
    call(s, "deleteRegion", rect=_AREA, textOnly=False)
    (row,) = call(s, "removedList")["removed"]
    assert row["label"] == "罫線"
    call(s, "restoreElements", elIds=[row["elId"]])
    assert (80, 100, 120, 100) in _drawn_at(s.docs[0].pages[0].live_elements())


def test_delete_region_keeps_a_rule_waiting_to_be_pasted():
    """切り取り待ちの線は切らない (分けると id が変わり、貼り付けで見つからない)。"""
    el = _segment(20, 100, 180, 100)
    s = open_session(Page(0, 200, 300, elements=[el]))
    call(s, "cutElements", elIds=[el.id])
    out = call(s, "deleteRegion", rect=_AREA, textOnly=False)
    assert out == {"deleted": 0, "kept": 0}
    assert s.docs[0].pages[0].elements == [el]


def test_delete_region_refuses_to_pass_the_element_limit(monkeypatch):
    els = [text("セル", 90, 112), _segment(20, 100, 180, 100)]
    s = open_session(Page(0, 200, 300, elements=els))
    monkeypatch.setattr(pdf_engine, "MAX_PAGE_ELEMENTS", 3)
    with pytest.raises(ValueError, match="線が多すぎて"):
        call(s, "deleteRegion", rect=_AREA, textOnly=False)
    assert not els[0].deleted and not s.undo.canUndo()


def test_delete_region_rejects_non_bool_text_only(s):
    with pytest.raises(ValueError):
        call(s, "deleteRegion", rect=_CELL, textOnly="false")


# ---- 選択 ----


_NOTHING = {
    "elIds": [],
    "bbox": None,
    "moveBox": None,
    "textBox": None,
    "reflow": False,
}


def test_select_region_only_fully_inside(s, body):
    """範囲に完全に入る文字だけを返し、範囲をかすめる長い罫線は含めない。"""
    r = call(s, "selectRegion", rect={"x": 0, "y": 25, "w": 100, "h": 40})
    assert r["elIds"] == [body.id]
    assert r["bbox"] == {"x": 10, "y": 40, "w": 60, "h": 12}
    empty = call(s, "selectRegion", rect={"x": 150, "y": 150, "w": 5, "h": 5})
    assert empty == _NOTHING


@pytest.mark.parametrize("args", [{}, {"rect": {"x": 30, "y": 42, "w": 20, "h": 8}}])
def test_select_region_adds_drawn_ids(s, body, args):
    """画面で範囲に入って見えた要素 (`drawnIds`) は、箱が範囲に入らなくても選ぶ。"""
    args["drawnIds"] = [body.id, 999999]
    r = call(s, "selectRegion", **args)
    assert r["elIds"] == [body.id] and r["reflow"] is False
    assert r["bbox"] == {"x": 10, "y": 40, "w": 60, "h": 12}
    body.deleted = True
    r = call(s, "selectRegion", **args)
    assert r == _NOTHING


@pytest.mark.parametrize(
    "args", [{}] + [{"drawnIds": ids} for ids in ([], "12", 3, ["a"], [None])]
)
def test_select_region_rejects_bad_drawn_ids(s, args):
    with pytest.raises(ValueError):
        call(s, "selectRegion", **args)


# ---- 移動・拡大縮小・切り取り・コピーに共通の検査 ----

_MOVE = {"dx": 1, "dy": 1}
_SCALE = {"ox": 20, "oy": 10, "sx": 2, "sy": 2}


@pytest.mark.parametrize(
    "method,args",
    [
        ("moveElements", _MOVE),
        ("scaleElements", _SCALE),
        ("cutElements", {}),
        ("copyElements", {}),
    ],
)
def test_bad_targets_are_refused(s, body, method, args):
    other = text("別のページ", 10, 22)
    _add_page(s, other)
    for ids in ([], [999999], [body.id, other.id]):
        with pytest.raises(ValueError, match="対象の要素が見つかりません。"):
            call(s, method, elIds=ids, **args)
    with pytest.raises(ValueError, match="elIds"):
        call(s, method, elIds=str(body.id), **args)

    s.docs[0].pages[0].is_scanned = True
    ocr = _ocr()
    s.docs[0].pages[1].elements.append(ocr)
    for page, el in enumerate((body, ocr)):
        with pytest.raises(ValueError, match="スキャンした画像のページでは"):
            call(s, method, page=page, elIds=[el.id], **args)


def test_delete_rejects_ids_that_are_not_a_list(s, body):
    with pytest.raises(ValueError, match="elIds"):
        call(s, "applyDelete", elIds=str(body.id))


@pytest.mark.parametrize("bad", ["2", None, math.nan, math.inf, True])
def test_move_and_scale_reject_non_numbers(s, body, bad):
    for method, args in (("moveElements", _MOVE), ("scaleElements", _SCALE)):
        for key in args:
            with pytest.raises(ValueError, match="指定が正しくありません"):
                call(s, method, elIds=[body.id], **{**args, key: bad})


@pytest.mark.parametrize("bad", [0, -1])
def test_scale_rejects_a_ratio_that_is_not_positive(s, body, bad):
    for key in ("sx", "sy"):
        with pytest.raises(ValueError, match="0 より大きい"):
            call(s, "scaleElements", elIds=[body.id], **{**_SCALE, key: bad})


# ---- 移動 ----


def test_move_elements_clamps_to_page(s, body):
    r = call(s, "moveElements", elIds=[body.id], dx=10000, dy=0)
    assert (r["dx"], r["dy"], r["elIds"]) == (130, 0, [])
    assert body.bbox.x + body.bbox.w == 200
    # 動かせる量が 0 なら何も積まない
    assert call(s, "moveElements", elIds=[body.id], dx=5, dy=0) == {"dx": 0, "dy": 0}
    call(s, "undo")
    assert body.bbox.x == 10 and not s.undo.canUndo()


def test_undo_redo_always_return_pages(s, body):
    none, first = {"pages": []}, {"pages": [{"fileIndex": 0, "pageInFile": 0}]}
    assert call(s, "undo") == call(s, "redo") == none
    call(s, "moveElements", elIds=[body.id], dx=5, dy=5)
    assert call(s, "redo") == none
    assert call(s, "undo") == first
    assert call(s, "redo") == first


# ---- 文字と一緒に動くセルの枠 ----

_XS = (50, 110, 170, 230)  # 3x3 の表の列の境
_YS = (50, 80, 110, 140)  # 行の境
# 動かす前の罫線 (向き, 中心, 始まり, 終わり)。"-" は横線、"|" は縦線
_GRID = sorted([("-", y, 50, 230) for y in _YS] + [("|", x, 50, 140) for x in _XS])
# 1 セルずつの線分で描いた表 (Excel や Word の表を PDF にしたもの) の罫線
_SEGMENTS = sorted(
    [("-", y, a, b) for y in _YS for a, b in zip(_XS, _XS[1:])]
    + [("|", x, a, b) for x in _XS for a, b in zip(_YS, _YS[1:])]
)


def _line(orient, c, a, b):
    if orient == "-":
        return LineElement(bbox=Rect(a, c, b - a, 0), x0=a, y0=c, x1=b, y1=c)
    return LineElement(bbox=Rect(c, a, 0, b - a), x0=c, y0=a, x1=c, y1=b)


def _table(rules="line", cells=None):
    """400x300 のページの 3x3 の表。罫線は表をまたぐ線 (`line`)・1 セルずつの線分 (`segments`)・
    細い塗り (`thin`) で、太さは線 1pt・塗り 0.5pt。`cells` は {(行, 列): [要素]} で、省略した
    セルには文字を 1 つ置く。"""
    if rules == "thin":
        hs = [_rule(50, y - 0.25, 180, 0.5) for y in _YS]
        vs = [_rule(x - 0.25, 50, 0.5, 90) for x in _XS]
    else:
        hs = [_line(*seg) for seg in (_GRID if rules == "line" else _SEGMENTS)]
        vs = []
    content = {
        (r, c): [text(f"{r}{c}", _XS[c] + 10, _YS[r] + 20)]
        for r in range(3)
        for c in range(3)
    }
    content.update(cells or {})
    els = [*hs, *vs, *(e for v in content.values() for e in v)]
    return open_session(Page(0, 400, 300, elements=els)), content


def _segs(pg, ids=None):
    """ページの罫線を (向き, 中心, 始まり, 終わり) の組で並べる。`ids` を渡せば、その要素だけ。"""
    out = []
    for e in pg.live_elements():
        if ids is not None and e.id not in ids:
            continue
        if isinstance(e, LineElement):
            v = e.x0 == e.x1
            c = e.x0 if v else e.y0
            a, b = sorted((e.y0, e.y1) if v else (e.x0, e.x1))
        elif isinstance(e, RectElement):
            r = e.rect
            v = r.w < r.h
            c = r.x + r.w / 2 if v else r.y + r.h / 2
            a, b = (r.y, r.y1) if v else (r.x, r.x1)
        else:
            continue
        out.append(("|" if v else "-", round(c, 2), round(a, 2), round(b, 2)))
    return sorted(out)


def _center_frame(half, dx, dy=0):
    """真ん中のセルの枠を (dx, dy) 動かした 4 本。角は、直交する罫線の太さの半分 `half` だけ伸びる。"""
    return [
        ("-", 80 + dy, 110 - half + dx, 170 + half + dx),
        ("-", 110 + dy, 110 - half + dx, 170 + half + dx),
        ("|", 110 + dx, 80 - half + dy, 110 + half + dy),
        ("|", 170 + dx, 80 - half + dy, 110 + half + dy),
    ]


def _move_els(s, els, dx, dy):
    return call(s, "moveElements", elIds=[e.id for e in els], dx=dx, dy=dy)


@pytest.mark.parametrize("rules,half", [("line", 0.5), ("thin", 0.25)])
def test_move_center_cell_frame(rules, half):
    """真ん中のセルの 4 辺は隣のセルと共有なので、元の場所に残し、写しが文字と一緒に動く。"""
    s, cells = _table(rules)
    pg = s.docs[0].pages[0]
    r = _move_els(s, cells[1, 1], 100, 0)
    moved = _center_frame(half, 100)
    assert _segs(pg) == sorted(_GRID + moved)
    assert _segs(pg, set(r["elIds"])) == sorted(moved)
    lo, hi = 110 - half + 100, 170 + half + 100
    assert r["bbox"] == {"x": lo, "y": 80 - half, "w": hi - lo, "h": 30 + 2 * half}


def test_empty_color_is_no_paint_for_thin_rules():
    """色が空文字の細い四角も、色なし (`None`・"none") と同じに見分ける。"""
    rule = _rule(50, 50, 100, 0.5)
    for stroke, fill, want in [
        ("", rule.fill, True),
        ("none", rule.fill, True),
        ("#000000", rule.fill, False),
        (None, "", False),
    ]:
        rule.stroke, rule.fill = stroke, fill
        assert cell_frame.is_thin_fill(rule) is want, (stroke, fill)


def test_move_thin_rect_rules():
    """細い塗りの罫線でも、セルの分だけ切り出す (外周の辺は元の場所から消える)。"""
    s, cells = _table("thin")
    pg = s.docs[0].pages[0]
    _move_els(s, cells[0, 0], 100, 0)
    assert ("-", 50, 110.25, 230) in _segs(pg)
    assert ("|", 50, 80.25, 140) in _segs(pg)
    assert ("-", 50, 150, 210.25) in _segs(pg)


def test_move_corner_cell_frame():
    """左上のセル: 外周の上辺・左辺は元の場所から消え、右辺・下辺は隣と共有なので残る。"""
    s, cells = _table()
    pg = s.docs[0].pages[0]
    r = _move_els(s, cells[0, 0], 100, 0)
    stay = [
        ("-", 50, 110.5, 230),
        ("-", 80, 50, 230),
        ("-", 110, 50, 230),
        ("-", 140, 50, 230),
        ("|", 50, 80.5, 140),
        ("|", 110, 50, 140),
        ("|", 170, 50, 140),
        ("|", 230, 50, 140),
    ]
    moved = [
        ("-", 50, 150, 210.5),
        ("-", 80, 150, 210.5),
        ("|", 150, 50, 80.5),
        ("|", 210, 50, 80.5),
    ]
    assert _segs(pg) == sorted(stay + moved)
    assert _segs(pg, set(r["elIds"])) == moved


_OUTER = [("|", 50, 50, 140), ("|", 230, 50, 140)]  # 表の左右の縦線
_ACROSS = [("-", y, 50, 230) for y in _YS]


@pytest.mark.parametrize(
    "grid",
    [
        # 上の行が 3 列分の結合 (見出し)
        [*_ACROSS, *_OUTER, ("|", 110, 80, 140), ("|", 170, 80, 140)],
        # 下の行が 3 列分の結合 (合計)
        [*_ACROSS, *_OUTER, ("|", 110, 50, 110), ("|", 170, 50, 110)],
        # 右の列が 3 行分の結合
        [("-", 50, 50, 230), ("-", 140, 50, 230), ("-", 80, 50, 170)]
        + [("-", 110, 50, 170), *(("|", x, 50, 140) for x in _XS)],
        # 上の行の列の境が、真ん中のセルの上辺の途中に当たる
        [*_ACROSS, *_OUTER, ("|", 110, 80, 140), ("|", 170, 80, 140)]
        + [("|", 140, 50, 80)],
        # 1 セルずつの線分で描いた、上の行が結合の表
        [s for s in _SEGMENTS if s not in [("|", 110, 50, 80), ("|", 170, 50, 80)]],
        # 上の行のセルが、真ん中のセルの途中 (140) で終わる段違いの表
        [("-", 50, 50, 140), ("-", 80, 50, 170), ("-", 110, 50, 230)]
        + [("|", 50, 50, 140), ("|", 140, 50, 80), ("|", 110, 80, 110)]
        + [("|", 170, 80, 110), ("|", 230, 110, 140), ("-", 140, 50, 230)],
        # 左右に縦線の無い表で、上と下の行が全幅の結合 (間の文字で行と分かる)
        [*_ACROSS, ("|", 110, 80, 110), ("|", 170, 80, 110)],
    ],
)
def test_move_cell_beside_a_merged_cell(grid):
    """隣が結合したセルでも、共有の辺は元の場所に残し、写しが文字と一緒に動く。"""
    t = text("a", 120, 100)
    around = [text("上", 120, 72), text("下", 120, 130)]
    lines = [_line(*g) for g in grid]
    s = open_session(Page(0, 400, 300, elements=[*lines, t, *around]))
    pg = s.docs[0].pages[0]
    r = _move_els(s, [t], 200, 100)
    assert len(r["elIds"]) == 4
    stay = {e.id for e in pg.live_elements()} - set(r["elIds"])
    assert _segs(pg, stay) == sorted(grid)


@pytest.mark.parametrize(
    "beside",
    [
        [("|", 30, 10, 200), ("|", 300, 10, 200)],  # 触れていない縦線が両脇を通る
        [("-", 20, 50, 230)],  # 同じ幅の別の線が上にある
        [("|", 50, 10, 50)],  # 片側だけ、上へ続く
        [("|", 140, 10, 50)],  # 辺の途中から上へ伸びる (フローチャートのつなぎ線など)
    ],
)
def test_outer_line_moves_whatever_is_near(beside):
    """表の外側の辺は、近くに別の線があっても元の場所から抜いて動かす。"""
    s, cells = _table()
    pg = s.docs[0].pages[0]
    pg.elements += [_line(*g) for g in beside]
    _move_els(s, cells[0, 1], 200, 150)
    left = [g for g in _segs(pg) if g[:2] == ("-", 50)]
    assert left == [("-", 50, 50, 109.5), ("-", 50, 170.5, 230)]


def test_move_two_lines_one_cell():
    """1 つのセルの 2 行を選んでも、切り出すのは 1 組だけ。"""
    two = [text("上", 120, 92, size=8, w=30), text("下", 120, 104, size=8, w=30)]
    s, _cells = _table(cells={(1, 1): two})
    pg = s.docs[0].pages[0]
    r = _move_els(s, two, 100, 0)
    assert _segs(pg) == sorted(_GRID + _center_frame(0.5, 100))
    assert len(r["elIds"]) == 4


def test_move_two_adjacent_cells():
    """横に並ぶ 2 セル: 間の辺は 1 本だけ動き、元の場所には残らない。"""
    s, cells = _table()
    pg = s.docs[0].pages[0]
    _move_els(s, cells[1, 0] + cells[1, 1], 0, 100)
    stay = [("-", y, 50, 230) for y in _YS] + [
        ("|", 50, 50, 79.5),
        ("|", 50, 110.5, 140),
        ("|", 110, 50, 79.5),
        ("|", 110, 110.5, 140),
        ("|", 170, 50, 140),
        ("|", 230, 50, 140),
    ]
    moved = [
        ("-", 180, 50, 110.5),
        ("-", 180, 109.5, 170.5),
        ("-", 210, 50, 110.5),
        ("-", 210, 109.5, 170.5),
        ("|", 50, 179.5, 210.5),
        ("|", 110, 179.5, 210.5),
        ("|", 170, 179.5, 210.5),
    ]
    assert _segs(pg) == sorted(stay + moved)


@pytest.mark.parametrize("with_frame", [True, False], ids=["frame", "text-only"])
def test_move_twice_by_1pt(with_frame):
    """1pt ずつ 2 回: 2 回目は、1 回目に切り出した枠をそのまま動かす (元の場所の罫線は変えない)。

    画面は 1 回目の後に枠を選択へ足す (`frame`)。文字だけを選び直しても (`text-only`)、元の共有の辺
    より、すぐそばの短い枠を採る。
    """
    s, cells = _table()
    pg = s.docs[0].pages[0]
    r1 = _move_els(s, cells[1, 1], 1, 0)
    count = len(pg.elements)
    ids = [cells[1, 1][0].id] + (r1["elIds"] if with_frame else [])
    call(s, "moveElements", elIds=ids, dx=1, dy=0)
    assert len(pg.elements) == count
    assert _segs(pg) == sorted(_GRID + _center_frame(0.5, 2))


# 表の描き方ごとの (動かす前の罫線, 真ん中のセルの枠の角の伸び)。線分の表の枠は線分の長さで止まる
_KINDS = {"line": (_GRID, 0.5), "thin": (_GRID, 0.25), "segments": (_SEGMENTS, 0)}


@pytest.mark.parametrize(
    "rules,dx,dy,with_frame",
    [
        ("line", 5, 0, True),
        ("line", 0, 5, True),
        ("line", 5, 0, False),
        ("segments", 5, 0, False),
        ("segments", 0, 5, False),
        ("thin", 5, 0, False),
    ],
    ids=[
        "right-frame",
        "down-frame",
        "right-text-only",
        "segments-right-text-only",
        "segments-down-text-only",
        "thin-right-text-only",
    ],
)
def test_move_frame_twice_by_5pt(rules, dx, dy, with_frame):
    """5pt ずつ 2 回: 元の表の線が、動いた枠より文字に近くなっても、2 回目は動いた枠を採る
    (元の場所の罫線は 1 回目の後と同じで、本数も増えない)。文字だけを選び直しても同じ。"""
    s, cells = _table(rules)
    pg = s.docs[0].pages[0]
    base, half = _KINDS[rules]
    r1 = _move_els(s, cells[1, 1], dx, dy)
    count = len(pg.elements)
    ids = [cells[1, 1][0].id] + (r1["elIds"] if with_frame else [])
    call(s, "moveElements", elIds=ids, dx=dx, dy=dy)
    assert len(pg.elements) == count
    assert _segs(pg) == sorted(base + _center_frame(half, 2 * dx, 2 * dy))


@pytest.mark.parametrize("rules", ["line", "segments"])
@pytest.mark.parametrize("first", [(60, 0), (0, 30)], ids=["two-columns", "one-row"])
def test_move_text_only_after_moving_onto_grid(rules, first):
    """ちょうどセルの境に重なる所へ動かした後でも、文字だけを選び直して動かすと、付いてきた枠を
    そのまま持っていく (元の表の線と重なる写しを増やさない)。"""
    s, cells = _table(rules, cells={(1, 2): [], (2, 1): []})
    pg = s.docs[0].pages[0]
    t = cells[1, 1][0]
    _move_els(s, [t], *first)
    count = len(pg.elements)
    r = _move_els(s, [t], 5, 0)
    assert len(pg.elements) == count and len(r["elIds"]) == 4
    rest = _segs(pg)
    for seg in _segs(pg, set(r["elIds"])):
        rest.remove(seg)
    assert rest == _KINDS[rules][0]


def test_copied_frame_follows_copied_text():
    """コピーして貼った罫線の枠の印 (`frame_for`) は、一緒に写した文字の新しい id を指す。
    文字を写さずに罫線だけを写すと、印は無い。"""
    s, cells = _table()
    pg = s.docs[0].pages[0]
    t = cells[1, 1][0]
    frame = _move_els(s, [t], 100, 0)["elIds"]
    assert {by_id(s, i).frame_for for i in frame} == {frozenset({t.id})}
    call(s, "copyElements", elIds=[t.id, *frame])
    clones = [by_id(s, i) for i in call(s, "pasteElements")["elIds"]]
    [copied] = [c for c in clones if not isinstance(c, LineElement)]
    marks = [c.frame_for for c in clones if isinstance(c, LineElement)]
    assert marks == [frozenset({copied.id})] * 4
    call(s, "copyElements", elIds=frame)
    clones = [by_id(s, i) for i in call(s, "pasteElements")["elIds"]]
    assert [c.frame_for for c in clones] == [None] * 4
    assert len(pg.elements) == 9 + 8 + 4 + 5 + 4


def _crossing(pg, y):
    """高さ y を横切る縦線の x。"""
    return sorted(
        e.x0
        for e in pg.live_elements()
        if isinstance(e, LineElement)
        and e.x0 == e.x1
        and min(e.y0, e.y1) < y < max(e.y0, e.y1)
    )


@pytest.mark.parametrize("rules", ["line", "segments"])
@pytest.mark.parametrize(
    "alone,crossing",
    [("A", [115, 170, 175, 230]), ("B", [55, 115, 170, 230])],
    ids=["A", "B"],
)
def test_move_one_of_two_cells_moved_together(rules, alone, crossing):
    """並んだ 2 セル A・B を一緒に動かした後、片方だけを動かすと、間の辺は残るセルの側にも残る。"""
    s, cells = _table(rules)
    pg = s.docs[0].pages[0]
    a, b = cells[1, 0][0], cells[1, 1][0]
    _move_els(s, [a, b], 5, 0)
    _move_els(s, [a if alone == "A" else b], 0, 40)
    assert _crossing(pg, 95) == crossing


@pytest.mark.parametrize("alone,crossing", [("narrow", [95, 295]), ("wide", [55, 95])])
def test_move_one_of_two_cells_of_unequal_width(alone, crossing):
    """幅の違う 2 セル (50..90 と 90..290) を一緒に動かした後、片方だけを動かしても、間の辺は
    残るセルの側に残る (広いセルの文字は、間の辺から狭いセルの幅より遠くにある)。"""
    xs, ys = (50, 90, 290), (50, 80, 110)
    rules = [_line("-", y, 50, 290) for y in ys] + [_line("|", x, 50, 110) for x in xs]
    narrow = text("a", 55, 70, size=8, w=20)
    wide = text("b", 200, 70, size=8, w=40)
    s = open_session(Page(0, 400, 300, elements=[*rules, narrow, wide]))
    _move_els(s, [narrow, wide], 5, 0)
    _move_els(s, [narrow if alone == "narrow" else wide], 0, 100)
    assert _crossing(s.docs[0].pages[0], 65) == crossing


@pytest.mark.parametrize("rules", ["line", "segments"])
@pytest.mark.parametrize("gone", ["first", "second"])
@pytest.mark.parametrize("how", ["delete", "move-away", "move-beside"])
def test_move_rest_of_two_lines_in_a_cell(rules, gone, how):
    """1 つのセルの 2 行を動かした後、片方を消す・別の所へ動かす・右隣のセルへ動かしても、残った
    行だけを動かすと前の枠がその行と一緒に動く (前の枠を置き去りにせず、写しも増やさない)。"""
    two = [text("上", 120, 92, size=8, w=30), text("下", 120, 104, size=8, w=30)]
    s, _cells = _table(rules, cells={(1, 1): two})
    pg = s.docs[0].pages[0]
    _move_els(s, two, 5, 0)
    off, rest = two if gone == "first" else two[::-1]
    if how == "delete":
        call(s, "applyDelete", elIds=[off.id])
    else:
        _move_els(s, [off], *((0, 100) if how == "move-away" else (60, 0)))
    count = len(pg.elements)
    _move_els(s, [rest], 5, 0)
    assert len(pg.elements) == count
    frame = _center_frame(_KINDS[rules][1], 10)
    assert all(seg in _segs(pg) for seg in frame)
    assert _crossing(pg, 95) == sorted({50, 110, 170, 230, 120, 180})


def _gaps(spans, lo, hi):
    """区間の集まりが lo〜hi を覆わない所 (0.1pt を超える隙間) を返す。"""
    gaps, reach = [], lo
    for a, b in sorted(spans):
        if a > reach + 0.1:
            gaps.append((reach, a))
        reach = max(reach, b)
    if reach < hi - 0.1:
        gaps.append((reach, hi))
    return gaps


@pytest.mark.parametrize("rules", ["line", "segments", "thin"])
def test_move_rest_after_other_line_left_with_two_frames(rules):
    """1 セルの 2 行を一緒に動かし、片方だけを右隣のセルへ、さらにもう 1 回動かす (その行は印の
    付いた枠を 2 組持つ)。3 回目の移動で元の表の横線は欠けず、はみ出さない (前の移動で付いてきた
    枠の古い印を、枠を探す前に外す)。そのあと残った行を遠くへ動かすと、前の枠を全部持っていき、
    元の場所に辺を残さない (要素が増えない)。"""
    top, low = text("上", 120, 92, size=8, w=30), text("下", 120, 104, size=8, w=30)
    s, _cells = _table(rules, cells={(1, 1): [top, low], (2, 1): [], (1, 2): []})
    pg = s.docs[0].pages[0]
    _move_els(s, [top, low], 5, 0)
    _move_els(s, [top], 60, 0)
    moved = set(_move_els(s, [top], 3, 0)["elIds"])
    for y in (80, 110):
        row = [seg for seg in _segs(pg) if seg[0] == "-" and abs(seg[1] - y) < 0.01]
        assert _gaps([(a, b) for _v, _c, a, b in row], 50, 230) == [], y
        # 動いた枠の片は 233 まで伸びてよい。元の場所に残る片だけが、表の右端 (230) を越えない
        staying = [seg for seg in row if seg not in _segs(pg, moved)]
        assert [seg for seg in staying if seg[3] > 230.1] == [], y
    count = len(pg.live_elements())
    assert len(_move_els(s, [low], 0, 150)["elIds"]) == 4
    assert len(pg.live_elements()) == count


@pytest.mark.parametrize("rules,count", [("line", 20), ("segments", 36), ("thin", 20)])
def test_move_both_lines_after_one_left_beside(rules, count):
    """1 セルの 2 行を一緒に動かし、上の行だけを右隣のセルへ動かしてから、2 行を一緒に動かす。
    上の行のセルは、左辺だけが下の行の付いてきた枠の片で、上辺と下辺は元の表の線になる。元の表の
    横線は、上の行の側でも隣のセルと共有の辺なので、欠けずに残る。Ctrl+Z 1 回で 3 回目の前に戻る。"""
    top, low = text("上", 120, 92, size=8, w=30), text("下", 120, 104, size=8, w=30)
    s, _cells = _table(rules, cells={(1, 1): [top, low], (2, 1): [], (1, 2): []})
    pg = s.docs[0].pages[0]
    _move_els(s, [top, low], 5, 0)
    _move_els(s, [top], 60, 0)
    before = _segs(pg)
    assert len(pg.live_elements()) == count
    moved = set(_move_els(s, [top, low], 0, 20)["elIds"])
    for y in (80, 110):
        row = [seg for seg in _segs(pg) if seg[0] == "-" and abs(seg[1] - y) < 0.01]
        staying = [seg for seg in row if seg not in _segs(pg, moved)]
        assert _gaps([(a, b) for _v, _c, a, b in staying], 50, 230) == [], y
        assert [seg for seg in staying if seg[3] > 230.1] == [], y
    assert len(moved) == 7
    assert len(pg.live_elements()) == count + (2 if rules == "segments" else 4)
    call(s, "undo")
    assert _segs(pg) == before and len(pg.live_elements()) == count


def test_move_cell_of_segmented_table():
    """1 セルずつの線分で描いた表でも、隣のセルと共有する辺は元の場所に残す。"""
    s, cells = _table("segments")
    pg = s.docs[0].pages[0]
    _move_els(s, cells[1, 1], 100, 0)
    moved = [
        ("-", 80, 210, 270),
        ("-", 110, 210, 270),
        ("|", 210, 80, 110),
        ("|", 270, 80, 110),
    ]
    assert _segs(pg) == sorted(_SEGMENTS + moved)

    s, cells = _table("segments")
    pg = s.docs[0].pages[0]
    _move_els(s, cells[0, 0], 100, 0)
    gone = [("-", 50, 50, 110), ("|", 50, 50, 80)]  # 外周の上辺と左辺
    moved = [
        ("-", 50, 150, 210),
        ("-", 80, 150, 210),
        ("|", 150, 50, 80),
        ("|", 210, 50, 80),
    ]
    stay = [seg for seg in _SEGMENTS if seg not in gone]
    assert _segs(pg) == sorted(stay + moved)


def test_move_without_frame_when_page_is_full(monkeypatch):
    """片を足すとページの要素数の上限を超えるなら、枠は切らずに文字だけを動かす。"""
    s, cells = _table()
    pg = s.docs[0].pages[0]
    monkeypatch.setattr(pdf_engine, "MAX_PAGE_ELEMENTS", len(pg.elements) + 3)
    r = _move_els(s, cells[1, 1], 100, 0)
    assert r["elIds"] == [] and _segs(pg) == _GRID


@pytest.mark.parametrize(
    "extra",
    [
        text("他", 140, 104, size=8, w=10),
        ImageElement(bbox=Rect(150, 85, 10, 10), rect=Rect(150, 85, 10, 10)),
    ],
    ids=["text", "image"],
)
def test_move_skips_cell_with_other_element(extra):
    """セルに選んでいない要素があれば、枠は動かさない (残した要素が枠の外に出てしまう)。"""
    t = text("11", 120, 100)
    s, _cells = _table(cells={(1, 1): [t, extra]})
    pg = s.docs[0].pages[0]
    r = _move_els(s, [t], 100, 0)
    assert _segs(pg) == _GRID and r["elIds"] == []


def test_move_text_only_when_asked():
    """Alt を押しながらの移動 (`noFrames: true`) では、枠は付けずに文字だけ動く。"""
    s, cells = _table()
    pg = s.docs[0].pages[0]
    r = call(s, "moveElements", elIds=[cells[1, 1][0].id], dx=100, dy=0, noFrames=True)
    assert r["elIds"] == [] and _segs(pg) == _GRID


def test_move_rejects_no_frames_that_is_not_a_bool(s, body):
    with pytest.raises(ValueError):
        call(s, "moveElements", elIds=[body.id], dx=1, dy=0, noFrames="true")


@pytest.mark.parametrize(
    "box,framed",
    [
        ((10, 10, 390, 290), False),
        ((10, 100, 390, 130), False),
        ((180, 10, 220, 290), False),
        ((100, 100, 300, 130), True),
    ],
    ids=["page", "wide", "tall", "just-half"],
)
def test_move_keeps_a_frame_larger_than_half_the_page(box, framed):
    """幅か高さがページの半分を超える 4 本の囲み (ページ全体を囲む外枠など) はセルとみなさない。
    中の文字を全部選んで動かしても、囲みは動かない。ちょうど半分 (`just-half`) はセルとみなす。"""
    x0, y0, x1, y1 = box
    frame = [_line("-", y, x0, x1) for y in (y0, y1)]
    frame += [_line("|", x, y0, y1) for x in (x0, x1)]
    texts = [text("a", x0 + 5, y0 + 20, size=8, w=10)]
    s = open_session(Page(0, 400, 300, elements=[*frame, *texts]))
    before = _segs(s.docs[0].pages[0])
    assert len(_move_els(s, texts, 5, 0)["elIds"]) == (4 if framed else 0)
    assert (_segs(s.docs[0].pages[0]) == before) != framed


def test_move_no_frame_without_four_rules():
    """下線だけの文字では、罫線を変えない。"""
    under = text("下線", 20, 40)
    line = LineElement(bbox=Rect(10, 42, 70, 0), x0=10, y0=42, x1=80, y1=42)
    s = open_session(Page(0, 400, 300, elements=[under, line]))
    pg = s.docs[0].pages[0]
    assert _move_els(s, [under], 100, 0)["elIds"] == []
    assert _segs(pg) == [("-", 42, 10, 80)]


def _grid_d(extra=""):
    """3x3 の表の罫線を 1 本のパスで描く `d`。"""
    grid = "".join(f"M50 {y} L230 {y} " for y in _YS)
    grid += "".join(f"M{x} 50 L{x} 140 " for x in _XS)
    return (grid + extra).strip()


def _path_table(path=None, cells=None):
    """`_table` と同じ 3x3 の表を、罫線のパス 1 本 (`path`) で描いたページ。"""
    path = path or PathElement(bbox=Rect(50, 50, 180, 90), d=_grid_d())
    content = {
        (r, c): [text(f"{r}{c}", _XS[c] + 10, _YS[r] + 20)]
        for r in range(3)
        for c in range(3)
    }
    content.update(cells or {})
    els = [path, *(e for v in content.values() for e in v)]
    return open_session(Page(0, 400, 300, elements=els)), content, path


def _rect_cell(x, y, fill=None):
    r = Rect(x, y, 60, 30)
    return RectElement(bbox=r, rect=r, stroke="#000000", fill=fill)


def _marked(pg, el_id):
    return [
        e for e in pg.live_elements() if el_id in (getattr(e, "frame_for", None) or ())
    ]


def test_move_carries_frame_of_path_table():
    """罫線を 1 本のパスで描いた表でも、線に分けてから切り、セルの 4 辺が付いてくる。元の表の線は
    欠けない。"""
    s, cells, path = _path_table()
    pg = s.docs[0].pages[0]
    t = cells[1, 1][0]
    r = _move_els(s, [t], 100, 0)
    assert len(r["elIds"]) == 4 and len(_marked(pg, t.id)) == 4
    assert path not in pg.elements
    staying = [seg for seg in _segs(pg) if seg not in _segs(pg, set(r["elIds"]))]
    for y in _YS:
        row = [(a, b) for v, c, a, b in staying if v == "-" and c == y]
        assert _gaps(row, 50, 230) == [], y


def test_move_carries_frame_of_stroked_rects():
    """セルごとに枠線付きの矩形で描いた表でも、セルの 4 辺が付いてくる。塗りもある矩形なら、塗りも
    一緒に動く。"""
    rects = {(r, c): _rect_cell(_XS[c], _YS[r]) for r in range(3) for c in range(3)}
    rects[1, 1] = _rect_cell(110, 80, fill="#eeeeee")
    t = text("11", 120, 100)
    s = open_session(Page(0, 400, 300, elements=[*rects.values(), t]))
    pg = s.docs[0].pages[0]
    r = _move_els(s, [t], 0, 150)
    moved = [e for e in pg.live_elements() if e.id in r["elIds"]]
    assert len([e for e in moved if isinstance(e, LineElement)]) == 4
    assert [e.fill for e in moved if isinstance(e, RectElement)] == ["#eeeeee"]


def test_move_two_rect_cells_leaves_no_line():
    """並んだ 2 つの矩形のセルを一緒に動かすと、境目の線も元の場所に残らない (分けると境目に同じ線が
    2 本できるので、1 本にまとめてから切る)。"""
    a, b = _rect_cell(50, 50), _rect_cell(110, 50)
    ta, tb = text("左", 60, 70), text("右", 120, 70)
    s = open_session(Page(0, 400, 300, elements=[a, b, ta, tb]))
    pg = s.docs[0].pages[0]
    _move_els(s, [ta, tb], 0, 100)
    assert [e for e in pg.live_elements() if e.bbox.y < 100] == []


def _filled_rect_pair():
    """塗りと枠線のある矩形のセル 2 つ (左 A・右 B。B が上に描かれる) と、それぞれの中の文字。"""
    a = _rect_cell(50, 50, fill="#ffff00")
    b = _rect_cell(110, 50, fill="#00ffff")
    a.z, b.z = 1, 2
    ta, tb = text("左", 60, 70), text("右", 120, 70)
    ta.z = tb.z = 3
    return open_session(Page(0, 400, 300, elements=[a, b, ta, tb])), ta


def test_moved_cell_fill_stays_under_its_lines():
    """塗りと枠線のある矩形のセルを動かしても、塗りは自分の枠線の下のまま (線を隠さない)。"""
    s, ta = _filled_rect_pair()
    pg = s.docs[0].pages[0]
    r = _move_els(s, [ta], 0, 100)
    moved = [e for e in pg.live_elements() if e.id in r["elIds"]]
    fill = next(e for e in moved if isinstance(e, RectElement))
    assert all(fill.z < e.z for e in moved if isinstance(e, LineElement))


def test_shared_line_stays_over_upper_fill():
    """隣り合う矩形の境目に残る線は、上に描かれる側の塗りに隠れない。"""
    s, ta = _filled_rect_pair()
    pg = s.docs[0].pages[0]
    _move_els(s, [ta], 0, 100)
    order = pg.live_elements()
    border = [
        e
        for e in order
        if isinstance(e, LineElement) and e.x0 == e.x1 == 110 and e.y0 < 100
    ]
    fill_b = next(e for e in order if getattr(e, "fill", None) == "#00ffff")
    assert len(border) == 1 and border[0].z >= fill_b.z
    assert order.index(border[0]) > order.index(fill_b)


def test_far_drawn_rules_not_split(monkeypatch):
    """セルから離れたパスや枠線の矩形は、線に分けることも試さない (移動のたびに全部を分けると遅い)。"""
    far = [_rect_cell(10 + 70 * (i % 5), 200 + 35 * (i // 5)) for i in range(10)]
    s, cells, _path = _path_table()
    pg = s.docs[0].pages[0]
    pg.elements.extend(far)
    pg.height_pt = 600
    tried = []
    split = cell_frame.split_drawn
    monkeypatch.setattr(
        cell_frame, "split_drawn", lambda el: tried.append(el) or split(el)
    )
    assert len(_move_els(s, cells[1, 1], 100, 0)["elIds"]) == 4
    assert not any(el in far for el in tried)


def test_path_table_undo_restores_path():
    """Undo 1 回で、分けたパスが同じ要素 (同じ id・同じ `d`) に戻る。やり直しで、また分けて動く。"""
    s, cells, path = _path_table()
    pg = s.docs[0].pages[0]
    before = list(pg.elements)
    _move_els(s, cells[1, 1], 100, 0)
    after = _segs(pg)
    call(s, "undo")
    assert pg.elements == before and pg.elements[0] is path and path.d == _grid_d()
    call(s, "redo")
    assert _segs(pg) == after


def test_path_table_noop_move_keeps_path():
    """動かない移動では、パスを分けず、Undo の履歴も増やさない。"""
    s, cells, path = _path_table()
    pg = s.docs[0].pages[0]
    assert _move_els(s, cells[1, 1], 0, 0) == {"dx": 0, "dy": 0}
    assert pg.elements[0] is path and not s.undo.canUndo()


def test_path_table_select_all_keeps_path():
    """パスの表を文字と一緒に選んで動かすと、パスは分けずにそのまま動く。"""
    s, cells, path = _path_table()
    pg = s.docs[0].pages[0]
    r = _move_els(s, [path, *(e for v in cells.values() for e in v)], 10, 0)
    assert r["elIds"] == [] and path in pg.live_elements()


@pytest.mark.parametrize("kind,split", [("cut", False), ("copy", True)])
def test_cut_pending_path_not_split(kind, split):
    """切り取り待ちのパスは分けない (貼り付けで見つからなくなるため)。コピーしただけなら分ける。"""
    s, cells, path = _path_table()
    pg = s.docs[0].pages[0]
    call(s, f"{kind}Elements", elIds=[path.id])
    r = _move_els(s, cells[1, 1], 100, 0)
    assert (len(r["elIds"]) == 4) == split and (path in pg.elements) != split


def test_manual_border_not_split():
    """手順 3 の「枠線」で置いた枠線は、中の文字を動かしても分けない。"""
    box = Rect(50, 50, 60, 30)
    border = RectElement(bbox=box, rect=box, manual_border=True)
    t = text("枠", 60, 70)
    s = open_session(Page(0, 400, 300, elements=[border, t]))
    pg = s.docs[0].pages[0]
    assert _move_els(s, [t], 0, 100)["elIds"] == [] and pg.elements[0] is border


@pytest.mark.parametrize(
    "path",
    [
        PathElement(
            bbox=Rect(50, 50, 180, 90), d=_grid_d("M300 10 C310 10 320 20 330 20")
        ),
        PathElement(bbox=Rect(50, 50, 180, 90), d=_grid_d(), dash=Dash((3.0, 2.0))),
    ],
    ids=["curve", "dash"],
)
def test_curved_or_dashed_path_not_split(path):
    """曲線を含むパスと破線のパスは分けず、文字だけが動く。"""
    s, cells, _path = _path_table(path)
    pg = s.docs[0].pages[0]
    assert _move_els(s, cells[1, 1], 100, 0)["elIds"] == []
    assert pg.elements[0] is path


@pytest.mark.parametrize(
    "el",
    [
        # 外の矩形と内の矩形が重なる塗り (額縁)。分けると穴が埋まる
        PathElement(
            bbox=Rect(10, 10, 80, 61),
            d="M10 10 H90 V60 H10 Z M20 20 V50 H80 V20 Z M10 70 H90 V71 H10 Z",
            stroke=None,
            fill="#000000",
        ),
        PathElement(bbox=Rect(10, 10, 80, 50), d="M10 10 H90 L60 60 Z"),  # 斜めの辺
        PathElement(bbox=Rect(10, 10, 80, 50), d="M10 10 H90 V60 H10 Z", even_odd=True),
    ],
    ids=["frame", "slant", "even-odd"],
)
def test_split_drawn_refuses(el):
    assert cell_frame.split_drawn(el) is None


def test_split_drawn_rect_keeps_fill_below_lines():
    """塗りのある枠線の矩形は、塗りだけの矩形を線の前 (下) に置いて 4 本の線に分ける。"""
    r = Rect(10, 20, 60, 30)
    parts = cell_frame.split_drawn(
        RectElement(bbox=r, rect=r, stroke="#ff0000", fill="#eeeeee", stroke_width=2)
    )
    assert isinstance(parts[0], RectElement) and parts[0].stroke is None
    assert parts[0].rect == r and parts[0].fill == "#eeeeee"
    lines = parts[1:]
    assert len(lines) == 4 and {(e.color, e.width) for e in lines} == {("#ff0000", 2)}


def test_path_table_without_frame_when_page_full(monkeypatch):
    """パスを分けた分も含めて要素数の上限を超えるなら、パスは分けずに文字だけを動かす。"""
    s, cells, path = _path_table()
    pg = s.docs[0].pages[0]
    monkeypatch.setattr(pdf_engine, "MAX_PAGE_ELEMENTS", len(pg.elements) + 6)
    assert _move_els(s, cells[1, 1], 100, 0)["elIds"] == []
    assert pg.elements[0] is path


def test_path_table_cut_paste_to_other_page():
    """パスの表の文字を別のページへ切り取って貼ると、セルの枠も持っていく。Undo とやり直しも通る。"""
    s, cells, path = _path_table()
    pg = s.docs[0].pages[0]
    pg2 = _add_page(s)
    before = list(pg.elements)
    call(s, "cutElements", elIds=[cells[1, 1][0].id])
    call(s, "pasteElements", page=1)
    assert len([e for e in pg2.elements if isinstance(e, LineElement)]) == 4
    call(s, "undo")
    assert pg.elements == before and pg2.elements == []
    call(s, "redo")
    assert len([e for e in pg2.elements if isinstance(e, LineElement)]) == 4


def _curvy_path(i, steps):
    """曲線 `steps` 本の塗りのパス。罫線を探すたびに解析すると重い。"""
    x, y = 260 + i % 100, 330 + i // 100 * 5
    curves = " ".join(
        f"C{x + 1} {y + 1} {x + 2} {y - 1} {x + 3} {y}" for _ in range(steps)
    )
    return PathElement(
        bbox=Rect(x, y - 1, 3, 2), d=f"M{x} {y} {curves} Z", stroke=None, fill="#000"
    )


@pytest.mark.parametrize("pick", ["texts", "all"])
def test_move_many_texts_in_large_table_is_fast(pick):
    """40x25 の線分の表で文字を全部 (または Ctrl+A で全要素を) 動かしても、5 秒以内に終わる。
    矢印キー 1 回ごとにサーバを止めないため (文字ごとにページの全罫線を探すと 30 秒近くかかった)。
    今は 0.3 秒ほど。上限を広く取るのは、混んだ端末の pre-push でも落ちないようにするため。"""
    rows, cols, cw, ch = 40, 25, 10, 8
    rules = [
        _line("-", r * ch, c * cw, (c + 1) * cw)
        for r in range(rows + 1)
        for c in range(cols)
    ] + [
        _line("|", c * cw, r * ch, (r + 1) * ch)
        for c in range(cols + 1)
        for r in range(rows)
    ]
    texts = [
        text("x", c * cw + 2, r * ch + 6, size=4, w=6)
        for r in range(rows)
        for c in range(cols)
    ]
    s = open_session(Page(0, 400, 450, elements=rules + texts))
    moving = texts if pick == "texts" else rules + texts
    start = time.perf_counter()
    _move_els(s, moving, 1, 0)
    assert time.perf_counter() - start < 5.0


def test_move_parses_each_path_once(monkeypatch):
    """表の外にパスが 100 個あるページで文字を 10 回続けて動かしても、パスの解析は 1 個につき
    1 回だけ。移動のたびにページの全パスを解析し直すと、パスの多いページ (曲線 100 本のパス
    1,000 個) で矢印キー 10 回に約 7 秒かかった。時間でなく回数で見るのは、混んだ端末の
    pre-push でも結果が揺れないようにするため。"""
    parsed = []
    real = cell_frame.path_outlines
    monkeypatch.setattr(
        cell_frame, "path_outlines", lambda d: parsed.append(d) or real(d)
    )
    cell_frame._remembered_lines.cache_clear()
    s, cells = _table()
    pg = s.docs[0].pages[0]
    pg.elements.extend(_curvy_path(i, 20) for i in range(100))
    for _ in range(10):
        _move_els(s, [cells[0, 0][0]], 1, 0)
    assert 100 <= len(parsed) <= 100 + len(_GRID)


def test_long_path_parsed_once_per_element(monkeypatch):
    """`d` の長いパス (地図の輪郭など。数を抑えるため `lru_cache` に入れない) も、要素ごとに覚えて、
    文字を何度動かしても 1 本につき 1 回だけ解析する。"""
    parsed = []
    real = cell_frame.path_outlines
    monkeypatch.setattr(
        cell_frame, "path_outlines", lambda d: parsed.append(d) or real(d)
    )
    s, cells = _table()
    pg = s.docs[0].pages[0]
    steps = cell_frame._PATH_CACHE_MAX_CHARS // 20
    longs = [_curvy_path(i, steps) for i in range(3)]
    assert all(len(p.d) > cell_frame._PATH_CACHE_MAX_CHARS for p in longs)
    pg.elements.extend(longs)
    for _ in range(5):
        _move_els(s, [cells[0, 0][0]], 1, 0)
    assert len([d for d in parsed if len(d) > cell_frame._PATH_CACHE_MAX_CHARS]) == 3


def test_move_frame_one_undo():
    """Undo 1 回で、罫線の長さ・本数と文字の位置が全部戻る。やり直しで、また動いた先へ。"""
    s, cells = _table()
    pg = s.docs[0].pages[0]
    t = cells[0, 0][0]
    count, xy = len(pg.elements), _xy(t)
    _move_els(s, [t], 100, 0)
    after = _segs(pg)
    call(s, "undo")
    assert (_segs(pg), len(pg.elements), _xy(t)) == (_GRID, count, xy)
    call(s, "redo")
    assert _segs(pg) == after


def test_paste_cut_takes_frame():
    """別のページへの切り取りと貼り付けでも、セルの枠を持っていく。Undo 1 回で元どおり。"""
    s, cells = _table()
    pg = s.docs[0].pages[0]
    pg2 = _add_page(s)
    t = cells[1, 1][0]
    count = len(pg.elements)
    call(s, "cutElements", elIds=[t.id])
    r = call(s, "pasteElements", page=1)
    assert _segs(pg) == _GRID
    assert _segs(pg2) == sorted(_center_frame(0.5, 0))
    assert t in pg2.elements and t.id in r["elIds"] and len(r["elIds"]) == 5
    call(s, "undo")
    assert _segs(pg) == _GRID and pg2.elements == [] and len(pg.elements) == count


def _fill(x, y, w, h):
    """セルの背景の塗り (枠線なし・細くない)。"""
    r = Rect(x, y, w, h)
    return RectElement(bbox=r, rect=r, stroke=None, fill="#dddddd")


def test_move_carries_cell_fill():
    """セルとほぼ同じ大きさの塗りは、枠と一緒に動き、元の場所には残らない。Undo 1 回で戻る。"""
    fill, t = _fill(50.5, 50.5, 59, 29), text("塗", 60, 70)
    s, _cells = _table(cells={(0, 0): [fill, t]})
    pg = s.docs[0].pages[0]
    before = _segs(pg)  # 塗りの矩形もここに入る
    r = _move_els(s, [t], 0, 150)
    assert fill.id in r["elIds"] and len(r["elIds"]) == 5
    assert (fill.bbox.x, fill.bbox.y) == (50.5, 200.5)
    assert [e for e in pg.live_elements() if e.id == fill.id] == [fill]
    call(s, "undo")
    assert (fill.bbox.x, fill.bbox.y) == (50.5, 50.5) and _segs(pg) == before


def test_move_keeps_band_fill():
    """1 行全体の帯の塗り (中心が真ん中のセルにある) は動かさず、枠の追従も止めない。"""
    band, t = _fill(50, 50, 180, 30), text("帯", 120, 70)
    s, _cells = _table(cells={(0, 1): [t]})
    pg = s.docs[0].pages[0]
    pg.elements.insert(0, band)
    r = _move_els(s, [t], 0, 150)
    assert band.id not in r["elIds"] and len(r["elIds"]) == 4
    assert (band.bbox.x, band.bbox.y) == (50, 50)


def test_cut_paste_carries_cell_fill():
    """塗りのあるセルの文字を別のページへ切り取って貼ると、塗りも一緒に行く。"""
    fill, t = _fill(110.5, 80.5, 59, 29), text("塗", 120, 100)
    s, _cells = _table(cells={(1, 1): [fill, t]})
    pg = s.docs[0].pages[0]
    pg2 = _add_page(s)
    call(s, "cutElements", elIds=[t.id])
    r = call(s, "pasteElements", page=1)
    assert fill in pg2.elements and fill.id in r["elIds"]
    assert fill not in pg.live_elements()


# ---- 囲んで動かしたとき、囲んだ範囲の線も一緒に動かす ----

_OPEN_YS = (50, 64, 78, 92)  # 縦線の無い表の横線。2 行目は空の行


def _open_table(rules="line"):
    """縦線の無い、2 列の表 (横線は x 40..240)。列ごとの文字と一緒に返す。"""
    if rules == "path":
        d = " ".join(f"M 40 {y} L 240 {y}" for y in _OPEN_YS)
        box = Rect(40, 50, 200, 42)
        lines = [PathElement(bbox=box, d=d, stroke="#000000", stroke_width=1)]
    elif rules == "thin":
        lines = [_rule(40, y - 0.25, 200, 0.5) for y in _OPEN_YS]
    else:
        spans = [(40, 240)] if rules == "line" else [(40, 140), (140, 240)]
        lines = [_line("-", y, a, b) for y in _OPEN_YS for a, b in spans]
    columns = [[text("1", x, y, size=8, w=30) for y in (47, 61, 89)] for x in (90, 180)]
    s = open_session(Page(0, 400, 300, elements=[*lines, *columns[0], *columns[1]]))
    return s, columns


def _drawn_rules(els):
    """横線を (y, 左端, 右端) で並べる。パスは描く線ごとに数え、続いている線は 1 本につなぐ。"""
    rows = sorted(
        (round(r.y + r.h / 2, 2), round(r.x, 2), round(r.x1, 2))
        for e in els
        for r in cell_frame.rule_lines(e, False)
    )
    out = []
    for y, a, b in rows:
        if out and out[-1][0] == y and out[-1][2] == a:
            out[-1] = (y, out[-1][1], b)
        else:
            out.append((y, a, b))
    return out


_COLUMN_2 = {"x": 170, "y": 30, "w": 50, "h": 70}  # 2 列目の囲み


def _move_enclosed(s, els, dx, dy=0, areas=(_COLUMN_2,), **kw):
    return call(
        s,
        "moveElements",
        elIds=[e.id for e in els],
        dx=dx,
        dy=dy,
        areas=list(areas),
        **kw,
    )


@pytest.mark.parametrize("rules", ["line", "thin", "segments", "path"])
def test_enclosed_rules_move_with_a_column(rules):
    """囲みの中を通る横線は、空の行の分も、囲みの端で切って動く。右の短い切れ端 (220..240) は、横に
    文字が無いので一緒に動く。左は隣の列があるので囲みの端で切るが、1 マスずつの線なら、マスの
    端 (140) から動く。"""
    s, columns = _open_table(rules)
    pg = s.docs[0].pages[0]
    before = list(pg.elements)
    r = _move_enclosed(s, columns[1], 100)
    moved = [e for e in pg.live_elements() if e.id in r["elIds"]]
    left = 140 if rules == "segments" else 170
    assert _drawn_rules(moved) == [(y, left + 100, 340) for y in _OPEN_YS]
    stay = [e for e in pg.live_elements() if e.id not in r["elIds"]]
    assert _drawn_rules(stay) == [(y, 40, left) for y in _OPEN_YS]
    assert [e.bbox.x for e in columns[1]] == [280] * 3
    call(s, "undo")
    assert all(a is b for a, b in zip(pg.elements, before, strict=True))


@pytest.mark.parametrize(
    "kw",
    [
        {"noFrames": True},  # Alt を押しながらの移動
        {"areas": []},  # クリックで選んだ
        {"areas": [{"x": 175, "y": 53, "w": 45, "h": 9}]},  # 線に触れない囲み
        {"areas": [{"x": 45, "y": 30, "w": 30, "h": 70}]},  # 選んだ文字が無い囲み
    ],
)
def test_rules_stay_when_not_enclosed(kw):
    s, columns = _open_table()
    pg = s.docs[0].pages[0]
    r = _move_enclosed(s, columns[1], 100, **kw)
    assert r["elIds"] == []
    assert _drawn_rules(pg.live_elements()) == [(y, 40, 240) for y in _OPEN_YS]


def test_enclosed_fill_and_manual_border_stay():
    s, columns = _open_table()
    band = _fill(160, 40, 80, 60)  # 行の帯など、囲みからはみ出す塗り
    others = [band, _box(200, 30, 260, 60, manual_border=True)]
    s.docs[0].pages[0].elements += others
    r = _move_enclosed(s, columns[1], 100)
    assert len(r["elIds"]) == len(_OPEN_YS)
    assert [e.bbox.x for e in others] == [160, 200]


def test_unselected_rule_inside_the_area_stays():
    """囲みに丸ごと入る線は、選択に入っていれば動く。Ctrl+クリックで外した線は動かさない。"""
    s, columns = _open_table()
    pg = s.docs[0].pages[0]
    short = _line("-", 90, 180, 210)
    pg.elements.append(short)
    r = _move_enclosed(s, columns[1], 100)
    assert short.id not in r["elIds"] and short.x0 == 180


def test_two_overlapping_areas_cut_once():
    """囲み足した範囲が重なっていても、線は重ならずに 1 回だけ切れる。"""
    s, columns = _open_table()
    pg = s.docs[0].pages[0]
    areas = [{"x": 80, "y": 30, "w": 100, "h": 70}, _COLUMN_2]
    r = _move_enclosed(s, columns[0] + columns[1], 0, 100, areas=areas)
    moved = [e for e in pg.live_elements() if e.id in r["elIds"]]
    assert _drawn_rules(moved) == [(y + 100, 40, 240) for y in _OPEN_YS]


def test_cell_frame_wins_over_the_area():
    """四辺のあるセルでは、囲みが罫線にかかっても、今までどおりセルの枠を付ける。"""
    s, cells = _table()
    pg = s.docs[0].pages[0]
    area = {"x": 112, "y": 82, "w": 70, "h": 20}
    _move_enclosed(s, cells[1, 1], 100, areas=[area])
    assert _segs(pg) == sorted(_GRID + _center_frame(0.5, 100))


@pytest.mark.parametrize("rules", ["segments", "boxes"])
def test_enclosed_cell_leaves_its_neighbors(rules):
    """枠ごと囲んだセルを動かしても、囲みに少しかかった隣のセルの線は切らない。"""
    if rules == "segments":
        s, cells = _table("segments")
        t = cells[1, 1][0]
    else:
        t = text("a", 120, 100)
        boxes = [_box(x, y, x + 60, y + 30) for y in _YS[:3] for x in _XS[:3]]
        s = open_session(Page(0, 400, 300, elements=[*boxes, t]))
    pg = s.docs[0].pages[0]
    area = {"x": 107, "y": 77, "w": 66, "h": 36}
    ids = call(s, "selectRegion", rect=area)["elIds"]
    others = [e for e in pg.elements if e.id not in ids]
    r = call(s, "moveElements", elIds=ids, dx=200, dy=100, areas=[area])
    assert len(ids) > 1 and r["elIds"] == []
    assert [e for e in pg.live_elements() if e.id not in ids] == others


def test_enclosed_rule_at_the_page_edge_does_not_stop_the_move():
    """紙の端まで届く線は、囲んだ文字と一緒に紙の外へ出てもよい。続けて動かしても文字は止まらない。"""
    s, columns = _open_table()
    s.docs[0].pages[0].elements.append(_line("-", 40, 0, 400))
    area = {"x": 170, "y": 30, "w": 230, "h": 70}
    r = _move_enclosed(s, columns[1], 50, areas=[area])
    ids = [e.id for e in columns[1]] + r["elIds"]
    r = call(s, "moveElements", elIds=ids, dx=50, dy=0)
    assert r["dx"] == 50 and r["moveBox"]["x"] == 280


@pytest.mark.parametrize("rules", ["line", "path"])
@pytest.mark.parametrize("gap", [1, 3])
def test_boxed_number_does_not_stop_the_other_rules(rules, gap):
    """列の数字の 1 つが箱に入っていても、囲みを通る横線は全部動く。"""
    s, columns = _open_table(rules)
    pg = s.docs[0].pages[0]
    pg.elements.append(_box(178, 78 + gap, 214, 92 - gap))
    ids = call(s, "selectRegion", rect=_COLUMN_2)["elIds"]
    r = call(s, "moveElements", elIds=ids, dx=0, dy=100, areas=[_COLUMN_2])
    moved = [e for e in pg.live_elements() if e.id in r["elIds"]]
    assert _drawn_rules(moved) == [(y + 100, 170, 240) for y in _OPEN_YS]


@pytest.mark.parametrize(
    "el",
    [
        _line("|", 200, 70, 150),  # 図の箱から下へ伸びるつなぎ線 (囲みに 12pt かかる)
        _fill(199.75, 70, 0.5, 80),  # 細い塗りで描いた、同じつなぎ線
        _line("-", 60, 100, 165),  # 隣の列の下線
        _line("|", 236, 45, 55),  # 囲みのすぐ外の短い縦線
        _box(232, 45, 238, 55),  # 囲みのすぐ外の小さな枠
    ],
)
def test_shapes_barely_in_the_area_are_not_cut(el):
    """囲みに少しかかっただけの線と、囲みの外の図形は、切らずに元の場所に残す。"""
    box, t = _fill(170, 40, 60, 30), text("a", 180, 60)
    rule = _line("-", 65, 100, 240)
    s = open_session(Page(0, 400, 300, elements=[box, rule, el, t]))
    pg, before = s.docs[0].pages[0], _segs(s.docs[0].pages[0], {el.id})
    area = {"x": 158, "y": 28, "w": 72, "h": 54}
    r = call(s, "moveElements", elIds=[box.id, t.id], dx=0, dy=99, areas=[area])
    assert len(r["elIds"]) == 1  # 横線の片だけ
    assert el in pg.elements and _segs(pg, {el.id}) == before


def test_rule_ending_in_the_area_moves_with_wider_ones():
    """範囲の途中で終わる線は、ほかの線に合わせて範囲を広げても、動くかどうかが変わらない。"""
    s, columns = _open_table()
    pg = s.docs[0].pages[0]
    short = _line("-", 71, 90, 200)  # 囲み (170..220) に 30pt 入る
    pg.elements.append(short)
    r = _move_enclosed(s, columns[1], 100)
    assert len(r["elIds"]) == len(_OPEN_YS) + 1


def test_enclosing_two_columns_works_again_after_undo():
    """2 列を右から順に囲み足しても、取り消した後の選択に元の線は残らず、同じ所だけが動く。"""
    s, columns = _open_table()
    pg = s.docs[0].pages[0]
    texts = [e for column in columns for e in column]
    pg.elements += [text("3", 300, y, size=8, w=30) for y in (47, 61, 89)]
    pg.elements += [_line("-", y, 240, 340) for y in _OPEN_YS]
    areas = [{**_COLUMN_2, "x": 160}, {"x": 60, "y": 30, "w": 105, "h": 70}]
    whole = {e.id for e in pg.elements}
    for _ in range(2):
        r = _move_enclosed(s, texts, 0, 100, areas=areas)
        assert r["elIds"] and not whole & set(r["elIds"])
        call(s, "undo")


@pytest.mark.parametrize("first", [0, 1])
@pytest.mark.parametrize("gap", [15, 0, -5])  # 2 つの囲みの間 (負なら重なり)
def test_rules_follow_the_column_they_were_enclosed_with(first, gap):
    """2 列を別々に囲んで一緒に動かした後も、1 列だけを動かせば、その列の線だけが付いて行く。
    囲みの間の短い線も、どちらかの列と一緒に動く。"""
    s, columns = _open_table()
    pg = s.docs[0].pages[0]
    areas = [{**_COLUMN_2, "x": 60, "w": 95}, {**_COLUMN_2, "x": 155 + gap, "w": 60}]
    areas = [areas[first], areas[1 - first]]
    r = _move_enclosed(s, columns[0] + columns[1], 0, 100, areas=areas)
    moved = [e for e in pg.live_elements() if e.id in r["elIds"]]
    assert _drawn_rules(moved) == [(y + 100, 40, 240) for y in _OPEN_YS]
    for column, x in zip(columns, (90, 180)):
        r = _move_els(s, column, 0, 20)
        own = _drawn_rules([e for e in pg.live_elements() if e.id in r["elIds"]])
        assert [y for y, _a, _b in own] == [y + 120 for y in _OPEN_YS]
        assert all(a <= x and x + 30 <= b for _y, a, b in own)


def test_widening_one_area_does_not_loosen_the_others():
    """片方の囲みを線の端まで広げても、もう片方に少しかかっただけの線は切らない。"""
    s, columns = _open_table()
    pg = s.docs[0].pages[0]
    # 1 列目の囲みは 85..125 (50 まで広がる)、2 列目は 200..280。間に、動かさない文字がある
    wide, graze = _line("-", 55, 50, 124), _line("-", 70, 85, 222)
    pg.elements += [wide, graze, text("x", 140, 75, size=8, w=20)]
    areas = [{**_COLUMN_2, "x": 85, "w": 40}, {**_COLUMN_2, "x": 200, "w": 80}]
    _move_enclosed(s, columns[0] + columns[1], 0, 100, areas=areas)
    left = [r for r in _drawn_rules(pg.live_elements()) if r[0] == 70]
    assert left == [(70, 125, 222)]


def _moved_column():
    """2 列目を線ごと動かしたところ。付いてきた線と一緒に返す。"""
    s, columns = _open_table()
    ids = _move_enclosed(s, columns[1], 100)["elIds"]
    pg = s.docs[0].pages[0]
    return s, columns[1], [e for e in pg.live_elements() if e.id in ids]


def test_rules_follow_their_whole_column():
    """付いてきた線は、選択から落ちても (やり直した後など)、列の文字を全部動かせば付いて行く。"""
    s, column, lines = _moved_column()
    assert _move_els(s, column[:1], 0, 5)["elIds"] == []  # 1 つだけでは付かない
    assert _move_els(s, column, 0, 5)["elIds"] == [e.id for e in lines]
    r = _move_els(s, [*column, *lines[1:]], 0, 5)  # 1 本だけ選択から外した
    assert r["elIds"] == []


@pytest.mark.parametrize("how", ["alt", "line"])
def test_rules_stop_following(how):
    """文字だけ (Alt)・線だけを動かした後は、もう付いて行かない。Undo で戻る。"""
    s, column, lines = _moved_column()
    if how == "alt":
        _move_enclosed(s, column, 5, areas=[], noFrames=True)
    else:
        _move_els(s, lines, 0, 5)
    assert _move_els(s, column, 5, 0)["elIds"] == []
    call(s, "undo")
    call(s, "undo")
    assert _move_els(s, column, 5, 0)["elIds"] == [e.id for e in lines]


def test_copy_to_another_page_keeps_the_text_in_place():
    """紙の外へはみ出した線も一緒にコピーして貼っても、文字は元と同じ位置に置く。"""
    s, column, lines = _moved_column()
    _move_els(s, [*column, *lines], 90, 0)
    _add_page(s, w=400)
    call(s, "copyElements", elIds=[e.id for e in [*column, *lines]])
    call(s, "pasteElements", page=1)
    pasted = [e for e in s.docs[0].pages[1].elements if e.kind == "text"]
    assert [e.bbox.x for e in pasted] == [e.bbox.x for e in column]


@pytest.mark.parametrize("rules", ["line", "path"])
def test_rules_still_follow_after_a_part_was_deleted(rules):
    s, columns = _open_table(rules)
    _move_enclosed(s, columns[1], 100)
    rect = {"x": 275, "y": 45, "w": 3, "h": 60}
    call(s, "deleteRegion", rect=rect, textOnly=False)
    assert _move_els(s, columns[1], 0, 5)["elIds"]


def test_copied_rules_follow_the_copied_text():
    s, column, lines = _moved_column()
    call(s, "copyElements", elIds=[e.id for e in [*column, *lines]])
    ids = call(s, "pasteElements")["elIds"]
    pg = s.docs[0].pages[0]
    texts = [e.id for e in pg.live_elements() if e.id in ids and e.kind == "text"]
    r = call(s, "moveElements", elIds=texts, dx=0, dy=5)
    assert set(r["elIds"]) == set(ids) - set(texts)


def test_rule_waiting_to_be_pasted_is_not_cut():
    s, columns = _open_table()
    rule = s.docs[0].pages[0].elements[0]
    call(s, "cutElements", elIds=[rule.id])
    _move_enclosed(s, columns[1], 100)
    assert (rule.x0, rule.x1) == (40, 240)
    assert rule in s.docs[0].pages[0].elements


def test_enclosed_rules_stay_when_page_is_full(monkeypatch):
    s, columns = _open_table()
    pg = s.docs[0].pages[0]
    monkeypatch.setattr(pdf_engine, "MAX_PAGE_ELEMENTS", len(pg.elements) + 3)
    assert _move_enclosed(s, columns[1], 100)["elIds"] == []
    assert columns[1][0].bbox.x == 280


@pytest.mark.parametrize("areas", ["x", [1], [{"x": 1}], [{**_COLUMN_2, "w": 0}]])
def test_move_rejects_bad_areas(areas):
    s, columns = _open_table()
    with pytest.raises(ValueError, match="範囲の指定が正しくありません"):
        call(s, "moveElements", elIds=[columns[1][0].id], dx=1, dy=1, areas=areas)


def test_paste_cut_takes_enclosed_rules():
    s, columns = _open_table()
    pg = s.docs[0].pages[0]
    pg2 = _add_page(s, w=400)
    call(s, "cutElements", elIds=[e.id for e in columns[1]], areas=[_COLUMN_2])
    call(s, "pasteElements", page=1)
    assert _drawn_rules(pg2.elements) == [(y, 170, 240) for y in _OPEN_YS]
    assert (50, 40, 170) in _drawn_rules(pg.live_elements())


def test_paste_to_a_narrow_page_ignores_enclosed_rules():
    """紙より長い線を持っていっても、文字は元の位置のまま貼る。"""
    s, columns = _open_table()
    s.docs[0].pages[0].elements.append(_line("-", 40, 0, 400))
    _add_page(s, w=300)
    area = {"x": 170, "y": 30, "w": 230, "h": 70}
    call(s, "cutElements", elIds=[e.id for e in columns[1]], areas=[area])
    call(s, "pasteElements", page=1)
    assert columns[1][0].bbox.x == 180


@pytest.mark.parametrize("areas, count", [([_COLUMN_2], 4), ([], 0)])
def test_paste_after_the_cut_text_moved(areas, count):
    """切り取った後に元のページで動かしたら、そのとき付いてきた線だけを持っていく。囲んだ範囲は
    もう文字の所に無いので、貼るときには切らない。"""
    s, columns = _open_table()
    pg2 = _add_page(s, w=400)
    ids = [e.id for e in columns[1]]
    call(s, "cutElements", elIds=ids, areas=[_COLUMN_2])
    call(s, "moveElements", elIds=ids, dx=10, dy=0, areas=areas)
    call(s, "pasteElements", page=1)
    assert len(_drawn_rules(pg2.elements)) == count


def test_paste_takes_the_rules_after_some_cut_text_was_deleted():
    s, columns = _open_table()
    pg2 = _add_page(s, w=400)
    ids = [e.id for e in columns[1]]
    call(s, "cutElements", elIds=ids, areas=[_COLUMN_2])
    call(s, "applyDelete", elIds=ids[:1])
    call(s, "pasteElements", page=1)
    assert len(_drawn_rules(pg2.elements)) == 4


# ---- 拡大縮小 ----


def _scale(s, els, ox, oy, sx, sy):
    ids = [e.id for e in els]
    return call(s, "scaleElements", elIds=ids, ox=ox, oy=oy, sx=sx, sy=sy)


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
    ((20, 10, 180, 20), (20, 10), (2, 2), (1, 1)),  # もうページの端にある
    # もとからはみ出した左は数えない
    ((-10, 10, 40, 20), (30, 30), (1.2, 1.2), (1.2, 1.2)),
    ((20, 10, 40, 20), (30, 15), (9, 9), (3, 3)),  # 基準点が箱の中: 左と上で止まる
    ((20, 10, 40, 20), (10, 5), (9, 9), (3.8, 3.8)),  # 基準点が箱の外
]


@pytest.mark.parametrize("box,origin,want,got", SCALE_LIMIT_CASES)
def test_scale_is_limited_to_the_page(box, origin, want, got):
    el = RectElement(bbox=Rect(*box), rect=Rect(*box))
    s = open_session(Page(0, 200, 100, elements=[el]))
    r = _scale(s, [el], *origin, *want)
    assert (r["sx"], r["sy"]) == pytest.approx(got)
    assert el.bbox.w == pytest.approx(box[2] * got[0])
    assert s.undo.canUndo() == (got != (1, 1))  # 変わらなければ何も積まない


def _rule(x, y, w, h):
    """塗りだけの細い四角で描いた罫線。"""
    r = Rect(x, y, w, h)
    return RectElement(bbox=r, rect=r, stroke=None, fill="#000000")


@pytest.mark.parametrize(
    "rule,across,along",
    [
        (_rule(20, 10, 0.5, 40), (61, 1), (1, 2)),  # 縦罫
        (_rule(20, 10, 40, 0.5), (1, 21), (2, 1)),  # 横罫
    ],
)
def test_single_rule_does_not_shift_across_its_thickness(rule, across, along):
    """罫線は太さを変えないので、太さの向きに伸ばしても位置がずれず、Undo も積まれない。"""
    s = open_session(Page(0, 500, 500, elements=[rule]))
    before = rule.rect
    assert _scale(s, [rule], 20, 10, *across) == {"sx": 1, "sy": 1}
    assert rule.rect == before and not s.undo.canUndo()
    r = _scale(s, [rule], 20, 10, *(a * b for a, b in zip(across, along)))
    assert (r["sx"], r["sy"]) == pytest.approx(along)
    assert (rule.rect.x, rule.rect.y) == (before.x, before.y)


def test_thin_elements_other_than_a_single_rule_scale_both_ways():
    """細い枠・細い画像と、離れた罫線の組は、細い向きにも伸びる。"""
    r = Rect(20, 10, 1.5, 40)
    framed = RectElement(bbox=r, rect=r, stroke="#000000", fill=None)
    image = ImageElement(bbox=r, rect=r)
    pair = [_rule(20, 10, 0.5, 40), _rule(60, 10, 0.5, 40)]
    s = open_session(Page(0, 500, 500, elements=[framed, image, *pair]))
    for el in (framed, image):
        assert _scale(s, [el], 20, 10, 3, 1)["sx"] == 3
        assert el.bbox.w == pytest.approx(4.5)
    assert _scale(s, pair, 20, 10, 2, 1)["sx"] == 2
    assert pair[1].rect.x == pytest.approx(100.25)


# ---- 切り取り・コピー・貼り付け ----


def test_cut_paste_moves_to_other_page_and_clears(s, body):
    pg2 = _add_page(s)
    call(s, "cutElements", elIds=[body.id])
    assert call(s, "state")["clipboard"] == {
        "kind": "cut",
        "fileIndex": 0,
        "pageInFile": 0,
        "elIds": [body.id],
    }
    assert call(s, "pasteElements", page=1) == {
        "elIds": [body.id],
        "cleared": True,
        "bbox": {"x": 10, "y": 40, "w": 60, "h": 12},
        "moveBox": {"x": 10, "y": 40, "w": 60, "h": 12},
        "textBox": {"x": 10, "y": 40, "w": 60, "h": 12},
        "reflow": False,
    }
    assert body not in s.docs[0].pages[0].elements and body in pg2.elements
    assert call(s, "state")["clipboard"] is None
    pages = call(s, "undo")["pages"]
    assert [p["pageInFile"] for p in pages] == [0, 1]
    assert s.clipboard is None


def test_cut_paste_same_page_is_noop_and_clears(s, body):
    call(s, "cutElements", elIds=[body.id])
    assert call(s, "pasteElements") == {"elIds": [], "cleared": True}
    assert not s.undo.canUndo() and s.clipboard is None


def test_copy_paste_same_page_offsets_10pt(s, body):
    call(s, "copyElements", elIds=[body.id])
    for _ in range(2):  # 続けて貼れる
        r = call(s, "pasteElements")
        assert r["cleared"] is False
        [clone_id] = r["elIds"]
        assert clone_id != body.id and _xy(by_id(s, clone_id)) == (20, 50)
    assert call(s, "state")["clipboard"]["kind"] == "copy"
    assert call(s, "clearClipboard") == {}
    assert s.clipboard is None


@pytest.mark.parametrize(
    "width,x",
    [(200, 10), (65, 5)],  # 小さいページでは、はみ出さない所へ寄せる
)
def test_copy_paste_other_page_keeps_the_place_when_copied(s, body, width, x):
    _add_page(s, w=width)
    call(s, "copyElements", elIds=[body.id])
    call(s, "moveElements", elIds=[body.id], dx=30, dy=30)  # コピーの後の編集は写さない
    [clone_id] = call(s, "pasteElements", page=1)["elIds"]
    assert _xy(by_id(s, clone_id, page=1)) == (x, 40)
    assert body in s.docs[0].pages[0].elements
    assert body.text in call(s, "exportSvg", page=1)["svg"]
    assert call(s, "undo") == {"pages": [{"fileIndex": 0, "pageInFile": 1}]}


def test_paste_rejects(s, body, monkeypatch):
    def refused(message, **where):
        with pytest.raises(ValueError, match=message):
            call(s, "pasteElements", **{"page": 1, **where})

    pg2 = _add_page(s)
    refused("貼り付けるものがありません。")

    full = "このページの要素数が上限を超えるため、貼り付けられません。"
    for method in ("cutElements", "copyElements"):
        call(s, method, elIds=[body.id])
        with monkeypatch.context() as m:
            m.setattr(pdf_engine, "MAX_PAGE_ELEMENTS", 0)
            refused(full)
    s.element_budget.remaining = 0  # 開いている全部の PDF での上限
    refused(full)
    assert pg2.elements == []

    pg2.is_scanned = True
    refused("スキャンした画像のページには貼り付けられません。")
    pg2.is_scanned = False
    pg2.elements.append(_ocr())
    refused("スキャンした画像のページには貼り付けられません。")

    other = Document(source_path="図面.pdf", pages=[sample_page()], file_id=5)
    s.docs.append(other)
    refused("別の PDF へは貼り付けられません。", fileIndex=1, page=0)


def test_copy_paste_takes_element_budget(s, body):
    _add_page(s)
    before = s.element_budget.remaining
    call(s, "copyElements", elIds=[body.id])
    call(s, "pasteElements", page=1)
    assert s.element_budget.remaining == before - 1
    remove_file(s)
    assert s.element_budget.remaining == before


def test_cut_partially_deleted_pastes_rest(s, body):
    pg2 = _add_page(s)
    header = s.docs[0].pages[0].elements[0]
    call(s, "cutElements", elIds=[body.id, header.id])
    call(s, "applyDelete", elIds=[body.id])
    assert call(s, "pasteElements", page=1)["elIds"] == [header.id]
    assert pg2.elements == [header]


@pytest.mark.parametrize("by_region", [False, True])
def test_deleting_a_cut_element_clears_the_clipboard(s, body, by_region):
    def delete(el):
        box = {"x": el.bbox.x, "y": el.bbox.y, "w": el.bbox.w, "h": el.bbox.h}
        if by_region:
            call(s, "deleteRegion", rect=box)
        else:
            call(s, "applyDelete", elIds=[el.id])
        assert el.deleted

    call(s, "cutElements", elIds=[body.id])
    delete(s.docs[0].pages[0].elements[0])
    assert s.clipboard is not None
    delete(body)
    assert s.clipboard is None


def test_clipboard_follows_file_id_after_remove_file(s):
    s.docs[0].file_id = 1
    other = Document(source_path="図面.pdf", pages=[sample_page()], file_id=2)
    s.docs.append(other)
    call(s, "cutElements", fileIndex=1, elIds=[other.pages[0].elements[1].id])
    remove_file(s)
    assert call(s, "state")["clipboard"]["fileIndex"] == 0
    remove_file(s)
    assert s.clipboard is None
