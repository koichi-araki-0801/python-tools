"""手順 3 の RPC のうち、枠線・文字追加・文字の編集 (文言と書体、「背景を四角で隠す」)。

操作の取り消しとやり直しは `test_commands.py` が表で確かめる。
"""

from __future__ import annotations

import re
from html.parser import HTMLParser

import config
import pytest
from dictionary import apply as dict_apply
from export import pdf_layout, svg_exporter
from export.pdf_layout import page_to_pdf_spec
from export.svg_exporter import page_to_svg
from model import cell_frame
from model.document import Document, Page
from model.elements import DictMatch, ManualStyle, PathElement, Rect, RectElement
from model.fonts import EDIT_FONTS
from model.pdf_ops import RectOp, TextOp
from model.text_style import draw_size, draw_weight
from web import commands, rpc_common, rpc_edit, rpc_export, rpc_methods, server
from web.commands import ReplaceTextCommand

from .builders import by_id, call, open_session, sample_page, text


@pytest.fixture
def s():
    return open_session(sample_page())


# ---- 枠線 ----


def _border(s, **kw):
    """枠線を 1 つ置き、その要素を返す。"""
    call(s, "addBorder", rect={"x": 5, "y": 5, "w": 100, "h": 80}, **kw)
    return s.docs[0].pages[0].elements[-1]


def test_border_is_drawn_and_listed(s):
    """一覧に出るのは利用者が置いた未削除の枠線だけ (PDF 由来の矩形は出ない)。"""
    pdf_rect = RectElement(bbox=Rect(1, 1, 9, 9), rect=Rect(1, 1, 9, 9))
    s.docs[0].pages[0].elements.append(pdf_rect)
    el = _border(s, color="#ff0000", width=2)
    assert (el.kind, el.fill, el.manual_border) == ("rect", None, True)
    svg = call(s, "pageSvg")["svg"]
    assert 'stroke="#ff0000"' in svg and 'fill="none"' in svg
    assert call(s, "borderList")["borders"] == [
        {
            "elId": el.id,
            "rect": {"x": 5.0, "y": 5.0, "w": 100.0, "h": 80.0},
            "color": "#ff0000",
            "width": 2.0,
        }
    ]
    call(s, "applyDelete", elIds=[el.id])
    assert call(s, "borderList")["borders"] == []


def test_update_border(s):
    el = _border(s, color="#000000", width=1)
    rect = {"x": 10, "y": 20, "w": 50, "h": 40}
    call(s, "updateBorder", elId=el.id, rect=rect, color="#00ff00", width=3)
    assert (el.stroke, el.stroke_width) == ("#00ff00", 3)
    assert el.bbox == el.rect == Rect(10, 20, 50, 40)
    call(s, "updateBorder", elId=el.id, width=4)  # 太さだけ
    assert (el.stroke, el.stroke_width) == ("#00ff00", 4)
    assert el.bbox == Rect(10, 20, 50, 40)


@pytest.mark.parametrize("bad", [0, 0.4, 20.5, float("inf"), "abc", [1], {}])
def test_border_width_is_checked(s, bad):
    el = _border(s)
    with pytest.raises(ValueError, match="枠線の太さ"):
        call(s, "updateBorder", elId=el.id, width=bad)
    with pytest.raises(ValueError, match="枠線の太さ"):
        _border(s, width=bad)


# ---- 枠線と文字追加に共通の検査 ----


def _cover(s, text, **kw):
    """文字を 1 つ追加し、その要素を返す。"""
    rect = kw.pop("rect", {"x": 10, "y": 100, "w": 80, "h": 20})
    return by_id(s, call(s, "addCover", rect=rect, text=text, **kw)["elId"])


@pytest.mark.parametrize("method", ["updateBorder", "updateCover"])
def test_update_rejects_a_wrong_target(s, method):
    if method == "updateBorder":
        el, change = _border(s), {"width": 2}
    else:
        el, change = _cover(s, "A"), {"text": "B"}
    s.undo.clear()
    pdf_text = s.docs[0].pages[0].elements[1]
    with pytest.raises(ValueError):  # 変更が無い (空の 1 段を Undo に積まない)
        call(s, method, elId=el.id)
    with pytest.raises(ValueError):
        call(s, method, elId=pdf_text.id, **change)
    el.deleted = True
    with pytest.raises(ValueError):
        call(s, method, elId=el.id, **change)
    assert not s.undo.canUndo()


@pytest.mark.parametrize(
    "rect,reason",
    [
        ({"x": 0, "y": 0, "w": 0, "h": 10}, "正の値"),
        ({"x": 0, "y": 0, "w": 10, "h": -1}, "正の値"),
        ({"x": 0, "y": 0, "w": 10}, "数値"),
        ({"x": "a", "y": 0, "w": 10, "h": 10}, "数値"),
        ({"x": 0, "y": 0, "w": float("inf"), "h": 10}, "有限"),
        ({"x": float("nan"), "y": 0, "w": 10, "h": 10}, "有限"),
        ("0,0,10,10", "x・y・w・h"),
        ({"x": -1, "y": 0, "w": 10, "h": 10}, "内側"),
        ({"x": 150, "y": 250, "w": 200, "h": 200}, "内側"),
    ],
    ids="zero negative missing text inf nan type left right".split(),
)
def test_bad_rects_are_rejected(s, rect, reason):
    """矩形を受け取る RPC は同じ検査を通る (値はそのまま SVG に書かれる)。"""
    el_ids = {"updateBorder": _border(s).id, "updateCover": _cover(s, "A").id}
    s.undo.clear()
    methods = ["addBorder", "addCover", "updateBorder", "updateCover", "exportSvg"]
    if reason != "内側":  # 消す範囲は成果物に残らないので、ページの外まで引ける
        methods.append("deleteRegion")
    for method in methods:
        with pytest.raises(ValueError, match=f"範囲の指定が正しくありません.*{reason}"):
            call(s, method, elId=el_ids.get(method), rect=rect, clip=rect)
    assert not s.undo.canUndo()


# ---- 文字追加 ----


def test_add_cover_creates_invisible_replaced_text(s):
    el = _cover(s, "置換語")
    assert el.invisible and el.manual_cover and not el.deleted
    assert el.text == "置換語"
    assert el.dict_match == DictMatch(source="", target="置換語")
    assert el.bbox == Rect(10, 100, 80, 20)
    assert (el.origin_x, el.origin_y, el.rotation) == (10, 120, 0)
    assert el.z == max(e.z for e in s.docs[0].pages[0].elements)
    assert el.font_family == "BIZ UDPGothic"  # 和文 → 同梱ゴシック
    svg = call(s, "pageSvg")["svg"]
    assert f'<g data-el="{el.id}"><rect ' in svg and "置換語" in svg


def test_add_cover_with_empty_text_draws_rect_only(s):
    el = _cover(s, "")
    lines = call(s, "pageSvg")["svg"].splitlines()
    line = next(ln for ln in lines if f'data-el="{el.id}"' in ln)
    assert "<text" not in line and line.endswith("/></g>")


@pytest.mark.parametrize(
    "raw,stored",
    [
        ("a\x00b" + "x" * 300, "ab" + "x" * 198),  # 200 文字まで
        ("A\r\nB", "A\nB"),
        ("A\n" + "x" * 199, "A\n" + "x" * 198),
        ("A" * 199 + "\n" + "x" * 5, "A" * 199),  # 切った末尾に改行を残さない
    ],
)
def test_cover_text_is_tidied(s, raw, stored):
    assert _cover(s, raw).text == stored


@pytest.mark.parametrize("bad", [0, False, ["a"], {"a": "b"}, 3.5])
def test_add_cover_rejects_non_string_text(s, bad):
    """文字列以外を ``str()`` で黙って文字にしない (`0` を空文字とみなすのも含む)。"""
    with pytest.raises(ValueError):
        _cover(s, bad)


@pytest.mark.parametrize(
    "word,size",
    [
        ("置換語", 14.0),  # 高さ 20 × 0.7
        ("あいうえおかき", 7.0),  # 幅に収まらず 2 行
        ("上\n下", 7.0),
        ("あ" * 200, 4.0),  # 下限
    ],
)
def test_cover_font_size_fits_the_box(s, word, size):
    assert _cover(s, word).font_size == pytest.approx(size)


def test_cover_list_returns_live_manual_covers_only(s):
    a, b = _cover(s, "A"), _cover(s, "B")
    call(s, "applyDelete", elIds=[b.id])
    assert call(s, "coverList")["covers"] == [
        {
            "elId": a.id,
            "rect": {"x": 10.0, "y": 100.0, "w": 80.0, "h": 20.0},
            "text": "A",
            "coverBox": True,
        }
    ]
    removed = call(s, "removedList")["removed"]
    assert removed == [{"elId": b.id, "kind": "text", "label": "文字追加「B」"}]


def test_update_cover_rect_and_text(s):
    el = _cover(s, "A")
    call(s, "updateCover", elId=el.id, text="あいうえおかき")
    assert el.font_size == pytest.approx(7.0)
    call(s, "updateCover", elId=el.id, text="B")
    assert el.text == el.original_text == "B"
    assert el.dict_match == DictMatch(source="", target="B")
    assert (el.bbox, el.font_size) == (Rect(10, 100, 80, 20), pytest.approx(14.0))
    call(s, "updateCover", elId=el.id, rect={"x": 20, "y": 110, "w": 60, "h": 30})
    assert el.bbox == Rect(20, 110, 60, 30)
    assert (el.origin_x, el.origin_y) == (20, 140)
    assert el.font_size == pytest.approx(21.0) and el.text == "B"


def test_cover_inherits_the_rotation_of_the_text_below(s):
    label = text("縦ラベル", 0, 0, rotation=270)
    label.bbox = Rect(100, 100, 16, 100)
    s.docs[0].pages[0].elements.append(label)
    el = _cover(s, "置換", rect={"x": 98, "y": 98, "w": 20, "h": 104})
    assert el.rotation == 270 and el.font_size == pytest.approx(20 * 0.7)
    # 270 は下から上へ読むので、ベースラインの始点は矩形の右下
    assert (el.origin_x, el.origin_y) == pytest.approx((118, 202))
    rect = {"x": 98, "y": 98, "w": 30, "h": 104}
    call(s, "updateCover", elId=el.id, rect=rect)
    assert el.rotation == 270 and el.font_size == pytest.approx(30 * 0.7)
    assert (el.origin_x, el.origin_y) == pytest.approx((128, 202))


# ---- 文字の編集 ----


def _replaced(src, dst, x, oy, **kw):
    """辞書で src → dst に置換済みの文字 (`ReplaceTextCommand` で作り、戻し情報も持つ)。"""
    el = text(src, x, oy, **kw)
    page = Page(0, 300, 300, elements=[el])
    ReplaceTextCommand(page, el, DictMatch(source=src, target=dst)).redo()
    return el


def _page(*els):
    return open_session(Page(0, 300, 300, elements=list(els)))


def _edit(s, el, scope="one", **changes):
    return call(s, "editText", elId=el.id, scope=scope, changes=changes)


def test_font_choices():
    fonts = call(_page(), "textFontChoices")["fonts"]
    assert [f["family"] for f in fonts] == [None] + [f.family for f in EDIT_FONTS]
    assert fonts[0] == {"family": None, "label": "元のフォント（既定）", "bold": True}
    assert [f["bold"] for f in fonts[1:]] == [f.has_bold for f in EDIT_FONTS]


def test_hidden_and_deleted_text_is_not_editable():
    for el in (text("A", 10, 20, invisible=True), text("A", 10, 20, deleted=True)):
        s = _page(el)
        with pytest.raises(ValueError, match="この文字は直せません"):
            call(s, "editableText", elId=el.id)
        with pytest.raises(ValueError, match="この文字は直せません"):
            _edit(s, el, size=9)
        assert call(s, "pageSvg")["textIds"] == []


def test_editable_reports_values_and_same_count():
    a = _replaced("Alpha", "アルファ", 10, 20, weight=700)
    b = _replaced("Alpha", "アルファ", 10, 60)
    c = _replaced("Beta", "ベータ", 10, 100)
    assert call(_page(a, b, c), "editableText", elId=a.id) == {
        "elId": a.id,
        "text": "アルファ",
        "family": None,
        "size": None,
        "bold": None,
        "origBold": True,
        "origBoldAllowed": True,
        "sameCount": 2,
        "allCount": 2,
        "coverBox": False,
        "coverBoxLocked": False,
        "canRevert": False,
    }


def test_editable_orig_bold_allowed_ignores_manual_family():
    """「元のフォント」で太字を選べるかは手の書体ではなく元の書体で決める。"""
    plain = _replaced("Alpha", "アルファ", 10, 20, font_family="MS Gothic")
    styled = _replaced("Beta", "ベータ", 10, 60, font_family="Arial")
    styled.manual_style = ManualStyle("MS Gothic", None, None)
    s = _page(plain, styled)
    assert call(s, "editableText", elId=plain.id)["origBoldAllowed"] is False
    assert call(s, "editableText", elId=styled.id)["origBoldAllowed"] is True


def test_edit_one():
    el = _replaced("Alpha", "アルファ", 10, 20, weight=400)
    s = _page(el)
    assert _edit(s, el, family="MS Gothic", size=9) == {"count": 1}
    assert el.manual_style == ManualStyle("MS Gothic", 9.0, None)
    assert (el.font_size, el.weight) == (12.0, 400)  # 元の値は書き換えない
    r = call(s, "editableText", elId=el.id)
    assert (r["family"], r["size"], r["bold"]) == ("MS Gothic", 9.0, None)


def test_bold_element_to_no_bold_font_draws_400():
    """太字の無い書体へ替えても太さは記録せず、描くときだけ 400 に抑える。"""
    el = _replaced("Alpha", "アルファ", 10, 20, weight=700)
    s = _page(el)
    _edit(s, el, family="MS Gothic")
    assert el.manual_style == ManualStyle("MS Gothic", None, None)
    assert draw_weight(el) == 400
    assert el.weight == 700  # 元の太さは書き換えない
    _edit(s, el, family="Meiryo")  # 太字のある書体なら、元の太字で描く
    assert draw_weight(el) == 700


def test_no_bold_original_back_to_original_keeps_bold():
    """太字の無い書体の太字 (元の PDF) を別の書体へ替えて「元のフォント」へ戻すと、元の太字に戻る。"""
    el = _replaced("Alpha", "アルファ", 10, 20, font_family="MS Gothic", weight=700)
    s = _page(el)
    _edit(s, el, family="MS Mincho")
    assert draw_weight(el) == 400
    _edit(s, el, family=None)
    assert el.manual_style == ManualStyle(None, None, None)
    assert draw_weight(el) == 700


def test_bold_rejected_if_any_target_has_no_bold():
    a = _replaced("Alpha", "アルファ", 10, 20, font_family="Arial")
    b = _replaced("Alpha", "アルファ", 10, 60, font_family="MS Gothic")
    s = _page(a, b)
    with pytest.raises(ValueError, match="太字の無い書体の箇所が含まれています。"):
        _edit(s, a, scope="page", bold=True)
    with pytest.raises(ValueError, match="太字の無い書体の箇所が含まれています。"):
        _edit(s, a, family="MS Gothic", bold=True)
    assert a.manual_style is None and b.manual_style is None
    assert not s.undo.canUndo()


def test_bold_on_and_off():
    el = _replaced("Alpha", "アルファ", 10, 20)
    s = _page(el)
    for bold, weight in ((True, 700), (False, 400), (None, None)):
        _edit(s, el, bold=bold)
        assert el.manual_style == ManualStyle(None, None, weight)


@pytest.mark.parametrize(
    "changes",
    [
        {"family": "Arial"},
        {"family": ""},
        {"family": 3},
        {"size": "9"},
        {"size": True},
        {"size": 3},  # 4〜72 pt の外
        {"size": 73},
        {"bold": "yes"},
        {"text": 5},
        {},
        {"size": 9, "scope": "book"},  # 知らない適用の範囲
    ],
)
def test_bad_changes_rejected(changes):
    el = _replaced("Alpha", "アルファ", 10, 20)
    s = _page(el)
    with pytest.raises(ValueError):
        _edit(s, el, **changes)
    assert el.manual_style is None


def test_only_a_placed_text_can_be_emptied():
    rep, raw = _replaced("Alpha", "アルファ", 10, 20), text("Total", 10, 40)
    s = _page(rep, raw)
    for el, blank in ((rep, "  "), (raw, "")):
        with pytest.raises(ValueError, match="文字は空にできません"):
            _edit(s, el, text=blank)
    assert rep.text == "アルファ"
    cover = _cover(s, "上書き")
    _edit(s, cover, text="")
    assert cover.text == "" and cover.original_text == ""
    assert call(s, "editableText", elId=cover.id)["sameCount"] == 1


def test_edit_text_of_replaced_keeps_source():
    el = _replaced("Alpha", "アルファ", 10, 20)
    s = _page(el)
    _edit(s, el, text="あ\r\nい")
    assert el.text == "あ\nい"
    assert el.dict_match == DictMatch(source="Alpha", target="あ\nい")
    assert el.original_text == "Alpha"
    assert el.font_size == 12.0
    assert el.manual_style == ManualStyle()


def test_edit_cover_text_recomputes_font_size():
    s = _page()
    cover = _cover(s, "あいうえおかき")
    _edit(s, cover, text="新しい語")
    assert cover.text == cover.original_text == "新しい語"
    assert cover.font_size == pytest.approx(14.0)
    assert cover.dict_match.target == "新しい語"


def test_edit_page_applies_only_the_given_items_to_the_same_word():
    a = _replaced("Alpha", "アルファ", 10, 20)
    b = _replaced("Alpha", "アルファ", 10, 60)
    other = _replaced("Beta", "ベータ", 10, 100)
    s = _page(a, b, other)
    _edit(s, b, size=9)
    assert _edit(s, a, scope="page", family="Meiryo") == {"count": 2}
    assert a.manual_style == ManualStyle("Meiryo", None, None)
    assert b.manual_style == ManualStyle("Meiryo", 9.0, None)
    assert other.manual_style is None
    call(s, "undo")
    assert a.manual_style is None
    assert b.manual_style == ManualStyle(None, 9.0, None)
    assert _edit(s, a, scope="page", text="新") == {"count": 2}
    assert (a.text, b.text, other.text) == ("新", "新", "ベータ")


def test_reapply_does_not_change_neighbors():
    # 縦に並ぶ 2 組。上の組は連結の語に一致し、下の組は一致しない (各行の単独照合へ戻る)。
    top1 = _replaced("Item", "品名", 10, 20)
    low1 = text("Code", 10, 32)
    top2 = _replaced("Unit", "単位", 120, 20)
    low2 = text("Beta", 120, 32)
    far = text("Beta", 10, 200)
    s = _page(top1, low1, top2, low2, far)
    s.store.add("品名Code", "品名コード", joined=True)
    s.store.add("Code", "コード")
    s.store.add("Beta", "ベータ")
    s.store.add("品名", "品目")
    s.store.add("単位", "ユニット")
    pg = s.docs[0].pages[0]
    groups = dict_apply._wrap_groups(dict_apply._text_elements(pg))
    assert [top1, low1] in groups and [top2, low2] in groups

    def plan_by_id():
        return {
            r.element.id: (r.source, r.target, [e.id for e in r.extras])
            for r in dict_apply.plan_replacements(pg, s.store)
        }

    before = plan_by_id()
    for el in (top1, top2):
        _edit(s, el, size=9)
    after = plan_by_id()
    edited = {top1.id, top2.id}
    assert {k: v for k, v in before.items() if k not in edited} == after
    assert low2.id in after and far.id in after  # 単独照合は残る
    assert not edited & after.keys()  # 手編集の要素は置換し直さない


def test_reapply_keeps_hand_edit():
    el = _replaced("Alpha", "アルファ", 10, 20)
    s = _page(el)
    s.store.add("Alpha", "アルファ")
    pg = s.docs[0].pages[0]
    counts = rpc_common._page_match_counts(pg, s.store)
    _edit(s, el, text="Alpha", family="Meiryo")
    assert rpc_common._page_match_counts(pg, s.store) == counts
    assert s.match_counts(pg) == counts
    call(s, "reapplyDictPage")
    assert el.text == "Alpha"
    assert el.manual_style == ManualStyle("Meiryo", None, None)
    assert rpc_common._page_match_counts(pg, s.store) == counts


def test_revert_clears_manual_style_and_undo_restores():
    el = _replaced("Alpha", "アルファ", 10, 20)
    s = _page(el)
    _edit(s, el, text="編集後", family="Meiryo", size=10)
    assert call(s, "revertDictMatch", elId=el.id) == {"reverted": True}
    assert el.manual_style is None and el.text == "Alpha" and el.dict_match is None
    call(s, "undo")
    assert el.manual_style == ManualStyle("Meiryo", 10.0, None)
    assert el.text == "編集後"
    assert el.dict_match == DictMatch(source="Alpha", target="編集後")


def test_cover_resize_keeps_fixed_size():
    s = _page()
    el = _cover(s, "上書き")
    _edit(s, el, size=12)
    call(s, "updateCover", elId=el.id, rect={"x": 10, "y": 10, "w": 40, "h": 8})
    assert el.font_size != 12.0
    assert draw_size(el) == 12.0


def test_pasted_copy_is_editable():
    el = _replaced("Alpha", "アルファ", 10, 20)
    s = _page(el)
    _edit(s, el, family="Meiryo")
    call(s, "copyElements", elIds=[el.id])
    [clone_id] = call(s, "pasteElements")["elIds"]
    clone = by_id(s, clone_id)
    assert clone.manual_style == el.manual_style
    assert clone.dict_revert is None
    assert call(s, "editableText", elId=clone_id)["family"] == "Meiryo"


# ---- 置換していない元の文字の書き直し ----


def _svg(s):
    return page_to_svg(s.docs[0].pages[0])


def test_raw_text_is_editable_and_not_counted_as_replaced():
    el = text("Total", 10, 40)
    s = _page(el)
    r = call(s, "editableText", elId=el.id)
    assert (r["text"], r["canRevert"], r["coverBox"]) == ("Total", False, False)
    _edit(s, el, text="合計", family="Meiryo", bold=True)
    assert el.text == "合計" and el.original_text == "Total"
    assert el.dict_match is None
    st = call(s, "state")
    assert st["matches2"] == [[0, 0]]
    assert st["edits3"] == [[0, 0, 0, 1, 0]]
    assert call(s, "planPage")["changes"] == []
    assert call(s, "editedList")["edited"] == [
        {"elId": el.id, "text": "合計", "original": "Total", "joined": False}
    ]
    assert "合計" in _svg(s) and "Total" not in _svg(s)


def test_revert_raw_text():
    el = text("Total", 10, 40)
    s = _page(el)
    before = _svg(s)
    _edit(s, el, text="合計", size=20.0, coverBox=True)
    assert _svg(s) != before
    assert call(s, "editableText", elId=el.id)["canRevert"]
    call(s, "revertText", elId=el.id)
    assert _svg(s) == before
    assert call(s, "editedList")["edited"] == []


def test_revert_text_rejects_others():
    raw, rep = text("Total", 10, 40), _replaced("A", "あ", 10, 80)
    s = _page(raw, rep)
    for el in (raw, rep):
        with pytest.raises(ValueError):
            call(s, "revertText", elId=el.id)


def test_same_word_covers_raw_and_replaced():
    a, b = text("銘柄", 10, 40), _replaced("Security", "銘柄", 10, 80)
    s = _page(a, b, text("Other", 10, 120))
    assert _edit(s, a, scope="page", bold=True)["count"] == 2


def _drawn(el):
    return re.search(r"<text [^>]*>", svg_exporter._text_to_svg(el)).group(0)


def test_style_only_edit_keeps_both_ends():
    """書体や太さだけを変えた元の文字は、原点と幅が元のまま (右揃えの数字がずれない)。"""
    el = text("1,234", 100, 40)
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
    for style, word in ((ManualStyle(size=8.0), "1,234"), (ManualStyle(), "12")):
        el = text("1,234", 100, 40, manual_style=style)
        el.text = word
        assert 'text-anchor="middle"' in _drawn(el)


# ---- 元の文字の書き直しと辞書 ----


def test_style_only_edit_stays_a_dictionary_candidate():
    el = text("Total", 10, 40)
    s = _page(el)
    s.store.add("Total", "合計")
    _edit(s, el, bold=True)
    assert call(s, "state")["matches2"] == [[0, 1]]
    call(s, "reapplyDict")
    assert el.text == "合計" and el.manual_style.weight == 700


def test_reworded_text_is_left_alone_by_the_dictionary():
    el = text("Total", 10, 40)
    s = _page(el)
    s.store.add("Sum", "総和")
    _edit(s, el, text="Sum")
    assert call(s, "state")["matches2"] == [[0, 0]]
    call(s, "reapplyDict")
    assert el.text == "Sum"


def test_bold_on_one_line_keeps_the_wrapped_candidate():
    a, b = text("Security", 10, 40), text("Name", 10, 53)
    s = _page(a, b)
    s.store.add("Security Name", "銘柄", joined=True)
    assert call(s, "state")["matches2"] == [[0, 1]]
    _edit(s, b, bold=True)
    assert call(s, "state")["matches2"] == [[0, 1]]


def test_dictionary_revert_keeps_the_style_set_before():
    el = text("Total", 10, 40)
    s = _page(el)
    s.store.add("Total", "合計")
    _edit(s, el, bold=True, coverBox=True)
    call(s, "reapplyDict")
    _edit(s, el, family="Meiryo")
    call(s, "revertDictMatch", elId=el.id)
    assert el.text == "Total"
    assert (el.manual_style, el.cover_box) == (ManualStyle(weight=700), True)


def test_undoing_every_change_by_hand_leaves_no_edit():
    el = text("Total", 10, 40)
    s = _page(el)
    _edit(s, el, coverBox=True)
    _edit(s, el, coverBox=False)
    _edit(s, el, text="X")
    _edit(s, el, text="Total")
    assert call(s, "editedList")["edited"] == [] and el.manual_style is None


def test_copy_keeps_the_edit_and_can_be_reverted():
    a = text("A", 10, 40)
    s = _page(a)
    _edit(s, a, text="あ", coverBox=True)
    call(s, "copyElements", elIds=[a.id])
    c = by_id(s, call(s, "pasteElements")["elIds"][0])
    assert (c.text, c.cover_box) == ("あ", True)
    call(s, "revertText", elId=c.id)
    assert (c.text, c.cover_box, a.text) == ("A", None, "あ")
    assert c.bbox != a.bbox


def test_scanned_page_edits_only_replaced_and_placed_text():
    """見えている字が画像のページでは、元の文字は書き換えない (選んで消すことはできる)。"""
    raw, rep = text("合計", 10, 40), _replaced("A", "あ", 10, 80)
    s = _page(raw, rep)
    placed = _cover(s, "合計")
    assert call(s, "pageSvg")["textIds"] == [raw.id, rep.id, placed.id]
    s.docs[0].pages[0].is_scanned = True
    assert call(s, "pageSvg")["textIds"] == [rep.id, placed.id]
    r = call(s, "selectRegion", drawnIds=[raw.id, placed.id])
    assert r["elIds"] == [raw.id, placed.id]
    assert call(s, "editableText", elId=placed.id)["sameCount"] == 1
    assert _edit(s, placed, scope="page", bold=True)["count"] == 1
    with pytest.raises(ValueError):
        _edit(s, raw, bold=True)
    assert raw.manual_style is None


# ---- 背景を四角で隠す ----


def _rects(s):
    """(四角の数, 文字の数)。SVG と PDF で同じ数の四角を描くことも見る。"""
    page = s.docs[0].pages[0]
    ops = page_to_pdf_spec(page).ops
    n = sum(isinstance(o, RectOp) for o in ops)
    assert page_to_svg(page).count("<rect ") == n
    return n, sum(isinstance(o, TextOp) for o in ops)


def test_cover_box_can_be_added_to_any_text():
    raw = text("Total", 10, 40, color="#ff0000")
    rep = _replaced("A", "あ", 10, 80)
    s = _page(raw, rep)
    assert _rects(s) == (0, 2)
    _edit(s, raw, coverBox=True)
    _edit(s, rep, coverBox=True)
    assert _rects(s) == (2, 2)
    assert 'fill="#ff0000"' in _svg(s)  # 字の色は元のまま
    assert call(s, "editableText", elId=raw.id)["coverBox"]
    call(s, "undo")
    assert _rects(s) == (1, 2)


def test_placed_text_can_drop_its_box():
    s = _page()
    el = _cover(s, "注記")
    assert _rects(s) == (1, 1)
    _edit(s, el, coverBox=False)
    assert _rects(s) == (0, 1)
    _cover(s, "別", coverBox=False)
    assert _rects(s) == (0, 2)


def test_nothing_visible_is_rejected():
    """文字も四角も無いものは、見えず選べもしないので作らせない。"""
    s = _page()
    with pytest.raises(ValueError, match="四角"):
        _cover(s, "", coverBox=False)
    el = _cover(s, "")
    with pytest.raises(ValueError, match="四角"):
        _edit(s, el, coverBox=False)
    el = _cover(s, "A", coverBox=False)
    with pytest.raises(ValueError, match="四角"):
        _edit(s, el, text="")
    with pytest.raises(ValueError, match="四角"):
        call(s, "updateCover", elId=el.id, text="")


def test_replaced_ocr_text_keeps_its_box():
    """画像の字の上に描く置換は、四角を外すと画像の字と二重に見えるので外せない。"""
    ocr = _replaced("Security", "銘柄", 10, 80, invisible=True)
    s = _page(ocr)
    r = call(s, "editableText", elId=ocr.id)
    assert r["coverBox"] and r["coverBoxLocked"]
    with pytest.raises(ValueError):
        _edit(s, ocr, coverBox=False)
    # 同じ語へまとめて当てるときは、外せない文字だけを飛ばす
    placed = _cover(s, "銘柄")
    assert _edit(s, placed, scope="page", coverBox=False)["count"] == 1
    assert placed.cover_box is False and ocr.cover_box is None


# ---- 四角の色 ----


def _fill(rect, color, z=1):
    return RectElement(bbox=rect, rect=rect, stroke=None, fill=color, z=z)


_BAND = _fill(Rect(0, 0, 200, 60), "#003366")


@pytest.mark.parametrize(
    "under,color,want",
    [
        ([_BAND], "#ffffff", ("#003366", "#ffffff")),  # 帯の上の白い文字は帯の色
        ([], "#000000", ("#ffffff", "#000000")),
        ([], "#ffffff", ("#ffffff", "#000000")),  # 白地に白で消えないよう黒へ倒す
    ],
    ids=["band", "white paper", "unreadable"],
)
def test_box_takes_the_color_under_the_text(under, color, want):
    """(四角の色, 文字の色)。SVG と PDF で同じ色になり、失敗としては数えない。"""
    el = text("Head", 20, 40, color=color, z=5)
    s = _page(*under, el)
    _edit(s, el, coverBox=True)
    page, report = s.docs[0].pages[0], svg_exporter.ExportReport()
    svg = page_to_svg(page, report=report)
    found = re.search(r'<g><rect [^>]*fill="([^"]+)"/><text [^>]*fill="([^"]+)"', svg)
    assert found.groups() == want and report.cover_fallback == 0
    rect, word = page_to_pdf_spec(page).ops[-2:]
    assert isinstance(rect, RectOp) and isinstance(word, TextOp)
    for got, hex_color in zip((rect.fill, word.color), want):
        rgb = [int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        assert got[:3] == pytest.approx(rgb, abs=0.01)


def test_box_ignores_fills_that_are_not_below():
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
    el = text("Head", 20, 40, z=5)
    s = _page(above, aside, tri, el)
    _edit(s, el, coverBox=True)
    assert 'fill="#ffffff"/><text' in _svg(s)


def test_box_color_follows_grayscale():
    el = text("Head", 20, 40, color="#ffffff", z=5)
    s = _page(_BAND, el)
    _edit(s, el, coverBox=True)
    svg = page_to_svg(s.docs[0].pages[0], grayscale=True)
    fills = re.findall(r'<rect [^>]*fill="([^"]+)"', svg)
    assert len(fills) == 2 and fills[0] == fills[1]


# ---- 画面とサーバで同じにする範囲 ----


def _web(name):
    return config.resource_path("web", name).read_text(encoding="utf-8")


# 何も変えない RPC (書き出しは、画面が 1 つずつ応答を待って送る)
_READ_RPCS = {
    *("parsePages", "state", "figureCandidates", "pageSvg", "planPage", "removedList"),
    *("dictList", "dictSuggest", "dictJson", "editedList", "selectRegion"),
    *("borderList", "coverList", "textFontChoices", "editableText"),
    *rpc_export.HANDLERS,
}


def test_every_editing_rpc_is_sent_in_order():
    """RPC を足したら、`rpc.js` の `EDITS` か上の表のどちらかに入れる。"""
    listed = re.search(r"var EDITS = \[(.*?)\]", _web("rpc.js"), re.S).group(1)
    edits = re.findall(r'"(\w+)"', listed)
    assert sorted(edits) == sorted(set(rpc_methods._HANDLERS) - _READ_RPCS)


@pytest.mark.parametrize(
    "field, limits",
    [
        (
            "border-width",
            {"min": rpc_edit._BORDER_WIDTH_MIN, "max": rpc_edit._BORDER_WIDTH_MAX},
        ),
        ("te-size", {"min": rpc_edit._EDIT_SIZE_MIN, "max": rpc_edit._EDIT_SIZE_MAX}),
        ("cover-text", {"maxlength": rpc_edit._MAX_COVER_TEXT_CHARS}),
        ("te-text", {"maxlength": rpc_edit._MAX_COVER_TEXT_CHARS}),
    ],
)
def test_input_limits_match_the_server(field, limits):
    """片方だけ変えると、画面で入れられる値をサーバが断る (または黙って切り詰める)。"""
    found = {}
    parser = HTMLParser()
    parser.handle_starttag = lambda tag, attrs: found.setdefault(
        dict(attrs).get("id"), dict(attrs)
    )
    parser.feed(_web("index.html"))
    assert {name: float(found[field][name]) for name in limits} == limits


def test_zip_request_budget_matches_the_server():
    """ZIP の中身は、サーバが受け取れる大きさの 9 割ごとに分けて送る。"""
    budget = re.search(
        r"ZIP_REQUEST_BUDGET = Math\.floor\((\d+) \* 1024 \* 1024 \* 0\.9\)",
        _web("export.js"),
    )
    assert int(budget[1]) * 1024 * 1024 == server.MAX_RPC_BYTES


def test_rule_conditions_match_the_server():
    """拡大縮小で罫線とみなす条件。違うと、引いている間の見た目と離した後の結果が食い違う。"""
    source = _web("scale-preview.js")
    server_values = {
        "MAX_THICKNESS": cell_frame.RULE_MAX_THICKNESS,
        "MIN_ASPECT": cell_frame.RULE_MIN_ASPECT,
        "PACK_RANGE": commands._RULE_PACK_RANGE,
        "PACK_COUNT": commands._RULE_PACK_COUNT,
        "SCAN_MAX": commands._RULE_SCAN_MAX,
    }
    for name, server_value in server_values.items():
        value = re.search(rf"\bRULE_{name} = ([\d.]+);", source)[1]
        assert float(value) == server_value, name


# ---- 全ページへの適用 ----
def _two_files():
    """2 ファイル x 2 ページ。各ページに辞書で置換した「売上高」を 1 つずつ持つ。"""
    els = [_replaced("Sales", "売上高", 10, 20) for _ in range(4)]
    pages = [Page(0, 300, 300, elements=[e]) for e in els]
    s = open_session(pages[0], pages[1])
    s.docs.append(Document(source_path="b.pdf", pages=[pages[2], pages[3]]))
    return s, els


def _all(s, el, **changes):
    return call(s, "editText", elId=el.id, scope="all", changes=changes)


def test_edit_text_all_applies_across_files():
    s, els = _two_files()
    assert _all(s, els[0], text="営業収益") == {"count": 4}
    assert [e.text for e in els] == ["営業収益"] * 4


def test_edit_text_all_one_undo():
    s, els = _two_files()
    _all(s, els[0], text="営業収益")
    r = call(s, "undo")
    assert [e.text for e in els] == ["売上高"] * 4
    assert len(r["pages"]) == 4


def test_edit_text_all_skips_other_wording():
    s, els = _two_files()
    els[2].text = "売上"
    assert _all(s, els[0], text="営業収益") == {"count": 3}
    assert els[2].text == "売上"


def test_edit_text_all_skips_raw_text():
    s, els = _two_files()
    raw = text("売上高", 10, 60)
    s.docs[1].pages[0].elements.append(raw)
    _all(s, els[0], text="営業収益")
    assert raw.text == "売上高"


def test_edit_text_all_empty_word_is_only_itself():
    """空に上書きした文字は、ほかの空の文字と同じ語とみなさない (ページ内の一括と同じ)。"""
    s, els = _two_files()
    for e in els:
        e.text = ""
    assert call(s, "editableText", elId=els[0].id)["allCount"] == 1
    assert _all(s, els[0], text="売上") == {"count": 1}
    assert [e.text for e in els] == ["売上", "", "", ""]


def test_edit_text_all_rejects_non_dict():
    raw = text("売上高", 10, 20)
    s = _page(raw)
    with pytest.raises(ValueError, match="すべてのページ"):
        _all(s, raw, size=9)
    added = call(s, "addCover", rect={"x": 50, "y": 50, "w": 60, "h": 20}, text="追加")
    cover = by_id(s, added["elId"])
    with pytest.raises(ValueError, match="すべてのページ"):
        _all(s, cover, size=9)


def test_editable_text_all_count():
    s, els = _two_files()
    assert call(s, "editableText", elId=els[0].id)["allCount"] == 4
    s.docs[1].pages[1].parsed = False
    assert call(s, "editableText", elId=els[0].id)["allCount"] is None
    s.docs[1].pages[1].parsed = True
    raw = text("売上高", 10, 60)
    s.docs[0].pages[0].elements.append(raw)
    assert call(s, "editableText", elId=raw.id)["allCount"] == 0
    added = call(s, "addCover", rect={"x": 50, "y": 50, "w": 60, "h": 20}, text="追加")
    assert call(s, "editableText", elId=added["elId"])["allCount"] == 0
