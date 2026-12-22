"""置換していない元の文字の書き直しと、「背景を四角で隠す」(`TextElement.cover_box`)。"""

from __future__ import annotations

import re

import pytest
from export import pdf_layout, svg_exporter
from export.pdf_layout import page_to_pdf_spec
from export.svg_exporter import page_to_svg
from model.document import Page
from model.elements import ManualStyle, PathElement, Rect, RectElement
from model.pdf_ops import RectOp, TextOp
from web import rpc_methods
from web.undo_stack import UndoStack

from .test_text_edit_rpc import _call, _replaced, _session, _text


def _sess(tmp_path, *els):
    s = _session(tmp_path, els)
    s.undo = UndoStack()
    return s


def _edit(s, el, scope="one", **changes):
    return _call(s, "editText", elId=el.id, scope=scope, changes=changes)


def _svg(s):
    return page_to_svg(s.docs[0].pages[0])


# ---- 元の文字の書き直し ----


def test_raw_text_is_editable_and_not_counted_as_replaced(tmp_path):
    el = _text("Total", 10, 40)
    s = _sess(tmp_path, el)
    r = _call(s, "editableText", elId=el.id)
    assert (r["text"], r["canRevert"], r["coverBox"]) == ("Total", False, False)
    _edit(s, el, text="合計", family="Meiryo", bold=True)
    assert el.text == "合計" and el.original_text == "Total"
    assert el.dict_match is None
    st = rpc_methods.dispatch(s, "state", {})
    assert st["matches2"] == [[0, 0]]
    assert st["edits3"] == [[0, 0, 0, 1]]
    assert _call(s, "planPage")["changes"] == []
    assert _call(s, "editedList")["edited"] == [
        {"elId": el.id, "text": "合計", "original": "Total", "joined": False}
    ]
    assert "合計" in _svg(s) and "Total" not in _svg(s)


def test_revert_raw_text_keeps_place_and_is_undoable(tmp_path):
    el = _text("Total", 10, 40)
    s = _sess(tmp_path, el)
    before = _svg(s)
    _edit(s, el, text="合計", size=20.0, coverBox=True)
    edited = _svg(s)
    assert _call(s, "editableText", elId=el.id)["canRevert"]
    _call(s, "revertText", elId=el.id)
    assert _svg(s) == before
    assert _call(s, "editedList")["edited"] == []
    rpc_methods.dispatch(s, "undo", {})
    assert _svg(s) == edited


def test_revert_text_rejects_others(tmp_path):
    raw, rep = _text("Total", 10, 40), _replaced("A", "あ", 10, 80)
    s = _sess(tmp_path, raw, rep)
    for el in (raw, rep):
        with pytest.raises(ValueError):
            _call(s, "revertText", elId=el.id)


def test_raw_text_cannot_be_emptied(tmp_path):
    el = _text("Total", 10, 40)
    s = _sess(tmp_path, el)
    with pytest.raises(ValueError, match="空"):
        _edit(s, el, text="")


def test_hidden_ocr_text_is_not_editable(tmp_path):
    el = _text("Total", 10, 40, invisible=True)
    s = _sess(tmp_path, el)
    with pytest.raises(ValueError):
        _call(s, "editableText", elId=el.id)
    assert _call(s, "pageSvg")["textIds"] == []


def test_same_word_covers_raw_and_replaced(tmp_path):
    a, b = _text("銘柄", 10, 40), _replaced("Security", "銘柄", 10, 80)
    s = _sess(tmp_path, a, b, _text("Other", 10, 120))
    assert _edit(s, a, scope="page", bold=True)["count"] == 2


# ---- 描き方 ----


def _drawn(el, tag="text"):
    return re.search(rf"<{tag} [^>]*>", svg_exporter._text_to_svg(el)).group(0)


def test_style_only_edit_keeps_both_ends(tmp_path):
    """書体や太さだけを変えた元の文字は、原点と幅が元のまま (右揃えの数字がずれない)。"""
    el = _text("1,234", 100, 40)
    before = _drawn(el)
    el.manual_style = ManualStyle(family="Meiryo", weight=700)
    after = _drawn(el)
    for attr in ("x", "y", "textLength", "font-size"):
        pick = rf' {attr}="([^"]*)"'
        assert re.search(pick, after).group(1) == re.search(pick, before).group(1)
    assert "Meiryo" in after and 'font-weight="700"' in after
    [op] = pdf_layout._text_ops(el, lambda c: c)
    assert op.x == 100


def test_reworded_or_resized_text_is_centered():
    for style, text in ((ManualStyle(size=8.0), "1,234"), (ManualStyle(), "12")):
        el = _text("1,234", 100, 40, original_text="1,234", manual_style=style)
        el.text = text
        assert 'text-anchor="middle"' in _drawn(el)


# ---- 辞書との関係 ----


def test_style_only_edit_stays_a_dictionary_candidate(tmp_path):
    el = _text("Total", 10, 40)
    s = _sess(tmp_path, el)
    s.store.add("Total", "合計")
    _edit(s, el, bold=True)
    assert rpc_methods.dispatch(s, "state", {})["matches2"] == [[0, 1]]
    _call(s, "reapplyDict")
    assert el.text == "合計" and el.manual_style.weight == 700


def test_reworded_text_is_left_alone_by_the_dictionary(tmp_path):
    el = _text("Total", 10, 40)
    s = _sess(tmp_path, el)
    s.store.add("Sum", "総和")
    _edit(s, el, text="Sum")
    assert rpc_methods.dispatch(s, "state", {})["matches2"] == [[0, 0]]
    _call(s, "reapplyDict")
    assert el.text == "Sum"


def test_bold_on_one_line_keeps_the_wrapped_candidate(tmp_path):
    a, b = _text("Security", 10, 40), _text("Name", 10, 53)
    s = _sess(tmp_path, a, b)
    s.store.add("Security Name", "銘柄", joined=True)
    assert rpc_methods.dispatch(s, "state", {})["matches2"] == [[0, 1]]
    _edit(s, b, bold=True)
    assert rpc_methods.dispatch(s, "state", {})["matches2"] == [[0, 1]]


# ---- 背景を四角で隠す ----


def _rects(s):
    page = s.docs[0].pages[0]
    ops = page_to_pdf_spec(page).ops
    n = sum(isinstance(o, RectOp) for o in ops)
    assert page_to_svg(page).count("<rect ") == n  # SVG と PDF で同じ
    return n, sum(isinstance(o, TextOp) for o in ops)


def test_cover_box_can_be_added_to_any_text(tmp_path):
    raw = _text("Total", 10, 40, color="#ff0000")
    rep = _replaced("A", "あ", 10, 80)
    s = _sess(tmp_path, raw, rep)
    assert _rects(s) == (0, 2)
    _edit(s, raw, coverBox=True)
    _edit(s, rep, coverBox=True)
    assert _rects(s) == (2, 2)
    assert 'fill="#ff0000"' in _svg(s)  # 字の色は元のまま
    assert _call(s, "editableText", elId=raw.id)["coverBox"]
    rpc_methods.dispatch(s, "undo", {})
    assert _rects(s) == (1, 2)


def _placed(s, **kw):
    rect = {"x": 10, "y": 10, "w": 100, "h": 30}
    r = _call(s, "addCover", rect=rect, **kw)
    return next(e for e in s.docs[0].pages[0].elements if e.id == r["elId"])


def test_placed_text_can_drop_its_box(tmp_path):
    s = _sess(tmp_path)
    el = _placed(s, text="注記")
    assert _rects(s) == (1, 1)
    _edit(s, el, coverBox=False)
    assert _rects(s) == (0, 1)
    _placed(s, text="別", coverBox=False)
    assert _rects(s) == (0, 2)


def test_nothing_visible_is_rejected(tmp_path):
    s = _sess(tmp_path)
    with pytest.raises(ValueError, match="四角"):
        _placed(s, text="", coverBox=False)
    el = _placed(s, text="")
    with pytest.raises(ValueError, match="四角"):
        _edit(s, el, coverBox=False)
    el = _placed(s, text="A", coverBox=False)
    with pytest.raises(ValueError, match="四角"):
        _edit(s, el, text="")
    with pytest.raises(ValueError, match="四角"):
        _call(s, "updateCover", elId=el.id, text="")


def test_replaced_ocr_text_keeps_its_box(tmp_path):
    """画像の字の上に描く置換は、四角を外すと画像の字と二重に見えるので外せない。"""
    el = _replaced("A", "あ", 10, 80, invisible=True)
    s = _sess(tmp_path, el)
    r = _call(s, "editableText", elId=el.id)
    assert r["coverBox"] and r["coverBoxLocked"]
    with pytest.raises(ValueError):
        _edit(s, el, coverBox=False)


# ---- 画面へ渡す情報 ----


def test_page_svg_lists_what_can_be_edited(tmp_path):
    raw, rep = _text("Total", 10, 40), _replaced("A", "あ", 10, 80)
    s = _sess(tmp_path, raw, rep)
    assert _call(s, "pageSvg")["textIds"] == [raw.id, rep.id]
    s.docs[0].pages[0].is_scanned = True  # 動かせないページでは、置換と追加した文字だけ
    assert _call(s, "pageSvg")["textIds"] == [rep.id]


def test_select_region_by_ids_only(tmp_path):
    a, b = _text("A", 10, 40), _text("B", 10, 80)
    s = _sess(tmp_path, a, b)
    r = _call(s, "selectRegion", drawnIds=[b.id, 9999])
    assert r["elIds"] == [b.id] and r["bbox"]["y"] == b.bbox.y
    for ids in ({}, {"drawnIds": []}):
        with pytest.raises(ValueError):
            _call(s, "selectRegion", **ids)


@pytest.mark.parametrize("by_region", [False, True])
def test_deleting_a_cut_element_clears_the_clipboard(tmp_path, by_region):
    a, b = _text("A", 10, 40), _text("B", 10, 80)
    s = _sess(tmp_path, a, b)

    def delete(el):
        box = {"x": el.bbox.x, "y": el.bbox.y, "w": el.bbox.w, "h": el.bbox.h}
        if by_region:
            _call(s, "deleteRegion", rect=box)
        else:
            _call(s, "applyDelete", elIds=[el.id])

    _call(s, "cutElements", elIds=[a.id])
    delete(b)
    assert s.clipboard is not None
    delete(a)
    assert s.clipboard is None


def test_copy_keeps_the_edit_and_can_be_reverted(tmp_path):
    a = _text("A", 10, 40)
    s = _sess(tmp_path, a)
    _edit(s, a, text="あ", coverBox=True)
    _call(s, "copyElements", elIds=[a.id])
    r = _call(s, "pasteElements")
    page: Page = s.docs[0].pages[0]
    c = next(e for e in page.elements if e.id == r["elIds"][0])
    assert (c.text, c.cover_box) == ("あ", True)
    _call(s, "revertText", elId=c.id)
    assert (c.text, c.cover_box, a.text) == ("A", None, "あ")
    assert c.bbox != Rect(a.bbox.x, a.bbox.y, a.bbox.w, a.bbox.h)


# ---- 四角の色 ----


def _boxed(tmp_path, under, color, **kw):
    """`under` の上の文字に四角を付け、(四角の色, 文字の色, 白へ倒した件数) を返す。"""
    el = _text("Head", 20, 40, color=color, z=5, **kw)
    s = _sess(tmp_path, *under, el)
    _edit(s, el, coverBox=True)
    page, report = s.docs[0].pages[0], svg_exporter.ExportReport()
    svg = page_to_svg(page, report=report)
    m = re.search(r'<g><rect [^>]*fill="([^"]+)"/><text [^>]*fill="([^"]+)"', svg)
    ops = page_to_pdf_spec(page).ops
    rect, text = ops[-2], ops[-1]
    assert isinstance(rect, RectOp) and isinstance(text, TextOp)
    for got, want in ((rect.fill, m.group(1)), (text.color, m.group(2))):
        assert got[:3] == pytest.approx(
            [int(want[i : i + 2], 16) / 255 for i in (1, 3, 5)], abs=0.01
        )
    return m.group(1), m.group(2), report.cover_fallback


def _fill(rect, color, z=1):
    return RectElement(bbox=rect, rect=rect, stroke=None, fill=color, z=z)


def test_box_takes_the_fill_under_the_text(tmp_path):
    """色つきの帯の上の白い文字は、帯の色の四角になる (白地に白で消えない)。"""
    band = _fill(Rect(0, 0, 200, 60), "#003366")
    assert _boxed(tmp_path, [band], "#ffffff") == ("#003366", "#ffffff", 0)


def test_box_ignores_fills_that_are_not_below(tmp_path):
    above = _fill(Rect(0, 0, 200, 60), "#003366", z=9)
    aside = _fill(Rect(150, 100, 20, 20), "#ff0000")
    # 三角形の塗りは、箱の中でも形の外なら下に無い
    tri = PathElement(
        bbox=Rect(0, 0, 200, 200),
        d="M200,0 L200,200 L190,200 Z",
        stroke=None,
        fill="#00ff00",
        z=1,
    )
    el = _text("Head", 20, 40, z=5)
    s = _sess(tmp_path, above, aside, tri, el)
    _edit(s, el, coverBox=True)
    assert 'fill="#ffffff"/><text' in _svg(s)


def test_white_paper_is_not_reported_as_a_failure(tmp_path):
    assert _boxed(tmp_path, [], "#000000") == ("#ffffff", "#000000", 0)


def test_unreadable_text_color_is_replaced(tmp_path):
    """下に何も無い所の白い文字は、四角と同じ色で消えないように黒へ倒す。"""
    assert _boxed(tmp_path, [], "#ffffff") == ("#ffffff", "#000000", 0)


def test_box_color_follows_grayscale(tmp_path):
    band = _fill(Rect(0, 0, 200, 60), "#003366")
    el = _text("Head", 20, 40, color="#ffffff", z=5)
    s = _sess(tmp_path, band, el)
    _edit(s, el, coverBox=True)
    svg = page_to_svg(s.docs[0].pages[0], grayscale=True)
    fills = re.findall(r'<rect [^>]*fill="([^"]+)"', svg)
    assert len(fills) == 2 and fills[0] == fills[1]


# ---- レビューで見つかった抜け ----


def test_blocked_page_never_rewrites_raw_text(tmp_path):
    raw = _text("合計", 10, 100)
    s = _sess(tmp_path, raw)
    placed = _placed(s, text="合計")
    s.docs[0].pages[0].is_scanned = True
    assert _call(s, "editableText", elId=placed.id)["sameCount"] == 1
    assert _edit(s, placed, scope="page", bold=True)["count"] == 1
    assert raw.manual_style is None
    with pytest.raises(ValueError):
        _edit(s, raw, bold=True)
    assert _call(s, "selectRegion", drawnIds=[raw.id, placed.id])["elIds"] == [
        placed.id
    ]


def test_dictionary_revert_keeps_the_style_set_before(tmp_path):
    el = _text("Total", 10, 40)
    s = _sess(tmp_path, el)
    s.store.add("Total", "合計")
    _edit(s, el, bold=True, coverBox=True)
    _call(s, "reapplyDict")
    _edit(s, el, family="Meiryo")
    _call(s, "revertDictMatch", elId=el.id)
    assert (el.text, el.manual_style, el.cover_box) == (
        "Total",
        ManualStyle(weight=700),
        True,
    )


def test_undoing_every_change_by_hand_leaves_no_edit(tmp_path):
    el = _text("Total", 10, 40)
    s = _sess(tmp_path, el)
    _edit(s, el, coverBox=True)
    _edit(s, el, coverBox=False)
    _edit(s, el, text="X")
    _edit(s, el, text="Total")
    assert _call(s, "editedList")["edited"] == [] and el.manual_style is None


def test_page_scope_skips_boxes_that_cannot_be_removed(tmp_path):
    ocr = _replaced("Security", "銘柄", 10, 80, invisible=True)
    s = _sess(tmp_path, ocr)
    a = _placed(s, text="銘柄")
    assert _edit(s, a, scope="page", coverBox=False)["count"] == 1
    assert a.cover_box is False and ocr.cover_box is None
