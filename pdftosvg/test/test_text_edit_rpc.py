"""「文字の編集」の RPC (`textFontChoices` / `editableText` / `editText`) と、
辞書の再適用・「戻す」・上書きの枠の変更・コピー貼り付けとの整合。"""

from __future__ import annotations

import pytest
from dictionary import apply as dict_apply
from dictionary.store import DictionaryStore
from model.document import Document, Page
from model.elements import DictMatch, ManualStyle, Rect, TextElement
from model.fonts import EDIT_FONTS
from model.text_style import draw_size, draw_weight
from web import rpc_methods
from web.commands import ReplaceTextCommand
from web.rpc_methods import WebSession

from .test_web_rpc import FakeUndo

_P0 = {"fileIndex": 0, "pageInFile": 0}


def _text(s, x, oy, size=12.0, w=40.0, **kw) -> TextElement:
    return TextElement(
        bbox=Rect(x, oy - size, w, size),
        text=s,
        font_size=size,
        origin_x=x,
        origin_y=oy,
        **kw,
    )


def _replaced(src, dst, x, oy, **kw) -> TextElement:
    """辞書で src → dst に置換済みの文字 (`ReplaceTextCommand` で作り、戻し情報も持つ)。"""
    el = _text(src, x, oy, **kw)
    ReplaceTextCommand(el, dst, DictMatch(source=src, target=dst)).redo()
    return el


def _session(tmp_path, elements) -> WebSession:
    s = WebSession(DictionaryStore(tmp_path / "d.json"), FakeUndo())
    page = Page(index=0, width_pt=300.0, height_pt=300.0)
    page.elements = list(elements)
    s.docs = [Document(source_path="a.pdf", pages=[page])]
    return s


def _call(s, method, **args):
    return rpc_methods.dispatch(s, method, {**_P0, **args})


def test_font_choices(tmp_path):
    s = _session(tmp_path, [])
    fonts = _call(s, "textFontChoices")["fonts"]
    assert [f["family"] for f in fonts] == [None] + [f.family for f in EDIT_FONTS]
    assert fonts[0] == {"family": None, "label": "元のフォント（既定）", "bold": True}
    assert [f["bold"] for f in fonts[1:]] == [f.has_bold for f in EDIT_FONTS]


def test_editable_rejects_hidden_and_deleted(tmp_path):
    for el in (_text("A", 10, 20, invisible=True), _text("A", 10, 20, deleted=True)):
        s = _session(tmp_path, [el])
        with pytest.raises(ValueError, match="この文字は直せません"):
            _call(s, "editableText", elId=el.id)


def test_editable_reports_values_and_same_count(tmp_path):
    a = _replaced("Alpha", "アルファ", 10, 20, weight=700)
    b = _replaced("Alpha", "アルファ", 10, 60)
    c = _replaced("Beta", "ベータ", 10, 100)
    s = _session(tmp_path, [a, b, c])
    r = _call(s, "editableText", elId=a.id)
    assert r == {
        "elId": a.id,
        "text": "アルファ",
        "family": None,
        "size": None,
        "bold": None,
        "origBold": True,
        "origBoldAllowed": True,
        "sameCount": 2,
        "coverBox": False,
        "coverBoxLocked": False,
        "canRevert": False,
    }


def test_editable_orig_bold_allowed_ignores_manual_family(tmp_path):
    """「元のフォント」で太字を選べるかは手の書体ではなく元の書体で決める。"""
    plain = _replaced("Alpha", "アルファ", 10, 20, font_family="MS Gothic")
    styled = _replaced("Beta", "ベータ", 10, 60, font_family="Arial")
    styled.manual_style = ManualStyle("MS Gothic", None, None)
    s = _session(tmp_path, [plain, styled])
    assert _call(s, "editableText", elId=plain.id)["origBoldAllowed"] is False
    assert _call(s, "editableText", elId=styled.id)["origBoldAllowed"] is True


def test_edit_one_then_undo(tmp_path):
    el = _replaced("Alpha", "アルファ", 10, 20, weight=400)
    s = _session(tmp_path, [el])
    r = _call(
        s,
        "editText",
        elId=el.id,
        scope="one",
        changes={"family": "MS Gothic", "size": 9},
    )
    assert r == {"count": 1}
    assert el.manual_style == ManualStyle("MS Gothic", 9.0, None)
    assert (el.font_size, el.weight) == (12.0, 400)  # 元の値は書き換えない
    _call(s, "undo")
    assert el.manual_style is None
    _call(s, "redo")
    assert el.manual_style == ManualStyle("MS Gothic", 9.0, None)
    r = _call(s, "editableText", elId=el.id)
    assert (r["family"], r["size"], r["bold"]) == ("MS Gothic", 9.0, None)


def test_bold_element_to_no_bold_font_draws_400(tmp_path):
    """太字の無い書体へ替えても太さは記録せず、描くときだけ 400 に抑える。"""
    el = _replaced("Alpha", "アルファ", 10, 20, weight=700)
    s = _session(tmp_path, [el])
    _call(s, "editText", elId=el.id, scope="one", changes={"family": "MS Gothic"})
    assert el.manual_style == ManualStyle("MS Gothic", None, None)
    assert draw_weight(el) == 400
    assert el.weight == 700  # 元の太さは書き換えない
    # 太字のある書体へ替えると、元の太字で描く
    _call(s, "editText", elId=el.id, scope="one", changes={"family": "Meiryo"})
    assert draw_weight(el) == 700


def test_no_bold_original_back_to_original_keeps_bold(tmp_path):
    """太字の無い書体の太字 (元の PDF) を別の書体へ替えて「元のフォント」へ戻すと、元の太字に戻る。"""
    el = _replaced("Alpha", "アルファ", 10, 20, font_family="MS Gothic", weight=700)
    s = _session(tmp_path, [el])
    _call(s, "editText", elId=el.id, scope="one", changes={"family": "MS Mincho"})
    assert draw_weight(el) == 400
    _call(s, "editText", elId=el.id, scope="one", changes={"family": None})
    assert el.manual_style == ManualStyle(None, None, None)
    assert draw_weight(el) == 700


def test_bold_page_rejected_if_any_no_bold(tmp_path):
    a = _replaced("Alpha", "アルファ", 10, 20, font_family="Arial")
    b = _replaced("Alpha", "アルファ", 10, 60, font_family="MS Gothic")
    s = _session(tmp_path, [a, b])
    with pytest.raises(ValueError, match="太字の無い書体の箇所が含まれています。"):
        _call(s, "editText", elId=a.id, scope="page", changes={"bold": True})
    assert a.manual_style is None and b.manual_style is None
    assert not s.undo.canUndo()


def test_bold_rejected_for_font_without_bold(tmp_path):
    el = _replaced("Alpha", "アルファ", 10, 20)
    s = _session(tmp_path, [el])
    with pytest.raises(ValueError, match="太字の無い書体の箇所が含まれています。"):
        _call(
            s,
            "editText",
            elId=el.id,
            scope="one",
            changes={"family": "MS Gothic", "bold": True},
        )
    assert el.manual_style is None


def test_bold_on_and_off(tmp_path):
    el = _replaced("Alpha", "アルファ", 10, 20)
    s = _session(tmp_path, [el])
    _call(s, "editText", elId=el.id, scope="one", changes={"bold": True})
    assert el.manual_style == ManualStyle(None, None, 700)
    _call(s, "editText", elId=el.id, scope="one", changes={"bold": False})
    assert el.manual_style == ManualStyle(None, None, 400)
    _call(s, "editText", elId=el.id, scope="one", changes={"bold": None})
    assert el.manual_style == ManualStyle(None, None, None)


@pytest.mark.parametrize(
    "changes",
    [
        {"family": "Arial"},
        {"family": ""},
        {"family": 3},
        {"size": "9"},
        {"size": True},
        {"bold": "yes"},
        {"text": 5},
        {},
    ],
)
def test_bad_changes_rejected(tmp_path, changes):
    el = _replaced("Alpha", "アルファ", 10, 20)
    s = _session(tmp_path, [el])
    with pytest.raises(ValueError):
        _call(s, "editText", elId=el.id, scope="one", changes=changes)
    assert el.manual_style is None


def test_bad_scope_rejected(tmp_path):
    el = _replaced("Alpha", "アルファ", 10, 20)
    s = _session(tmp_path, [el])
    with pytest.raises(ValueError):
        _call(s, "editText", elId=el.id, scope="all", changes={"size": 9})


def test_edit_rejects_hidden_text(tmp_path):
    el = _text("Alpha", 10, 20, invisible=True)
    s = _session(tmp_path, [el])
    with pytest.raises(ValueError, match="この文字は直せません"):
        _call(s, "editText", elId=el.id, scope="one", changes={"size": 9})


@pytest.mark.parametrize("size", [3, 73])
def test_size_out_of_range_rejected(tmp_path, size):
    el = _replaced("Alpha", "アルファ", 10, 20)
    s = _session(tmp_path, [el])
    with pytest.raises(ValueError):
        _call(s, "editText", elId=el.id, scope="one", changes={"size": size})
    assert el.manual_style is None


def test_empty_text_rejected_for_replaced(tmp_path):
    el = _replaced("Alpha", "アルファ", 10, 20)
    cover = _text(
        "上書き",
        10,
        100,
        invisible=True,
        manual_cover=True,
        dict_match=DictMatch(source="", target="上書き"),
    )
    s = _session(tmp_path, [el, cover])
    with pytest.raises(ValueError, match="文字は空にできません"):
        _call(s, "editText", elId=el.id, scope="one", changes={"text": "  "})
    assert el.text == "アルファ"
    _call(s, "editText", elId=cover.id, scope="one", changes={"text": ""})
    assert cover.text == "" and cover.original_text == ""
    assert _call(s, "editableText", elId=cover.id)["sameCount"] == 1


def test_edit_text_of_replaced_keeps_source(tmp_path):
    el = _replaced("Alpha", "アルファ", 10, 20)
    s = _session(tmp_path, [el])
    _call(s, "editText", elId=el.id, scope="one", changes={"text": "あ\r\nい"})
    assert el.text == "あ\nい"
    assert el.dict_match == DictMatch(source="Alpha", target="あ\nい")
    assert el.original_text == "Alpha"
    assert el.font_size == 12.0
    assert el.manual_style == ManualStyle()
    _call(s, "undo")
    assert el.text == "アルファ" and el.manual_style is None
    assert el.dict_match == DictMatch(source="Alpha", target="アルファ")


def test_edit_cover_text_recomputes_font_size(tmp_path):
    cover = _text(
        "上書き",
        10,
        100,
        size=8.0,
        w=200.0,
        invisible=True,
        manual_cover=True,
        dict_match=DictMatch(source="", target="上書き"),
    )
    cover.bbox = Rect(10, 80, 200, 20)
    s = _session(tmp_path, [cover])
    _call(s, "editText", elId=cover.id, scope="one", changes={"text": "新しい語"})
    assert cover.text == "新しい語" and cover.original_text == "新しい語"
    assert cover.font_size == rpc_methods._cover_font_size(cover.bbox, "新しい語", 0)
    assert cover.dict_match.target == "新しい語"
    _call(s, "undo")
    assert cover.text == "上書き" and cover.font_size == 8.0


def test_edit_page_applies_only_touched(tmp_path):
    a = _replaced("Alpha", "アルファ", 10, 20)
    b = _replaced("Alpha", "アルファ", 10, 60)
    other = _replaced("Beta", "ベータ", 10, 100)
    s = _session(tmp_path, [a, b, other])
    _call(s, "editText", elId=b.id, scope="one", changes={"size": 9})
    r = _call(s, "editText", elId=a.id, scope="page", changes={"family": "Meiryo"})
    assert r == {"count": 2}
    assert a.manual_style == ManualStyle("Meiryo", None, None)
    assert b.manual_style == ManualStyle("Meiryo", 9.0, None)
    assert other.manual_style is None
    _call(s, "undo")
    assert a.manual_style is None
    assert b.manual_style == ManualStyle(None, 9.0, None)


def test_edit_page_text_collects_by_old_text(tmp_path):
    a = _replaced("Alpha", "アルファ", 10, 20)
    b = _replaced("Alpha", "アルファ", 10, 60)
    other = _replaced("Beta", "ベータ", 10, 100)
    s = _session(tmp_path, [a, b, other])
    r = _call(s, "editText", elId=a.id, scope="page", changes={"text": "新"})
    assert r == {"count": 2}
    assert a.text == "新" and b.text == "新" and other.text == "ベータ"


def test_reapply_does_not_change_neighbors(tmp_path):
    # 縦に並ぶ 2 組。上の組は連結の語に一致し、下の組は一致しない (各行の単独照合へ戻る)。
    top1 = _replaced("Item", "品名", 10, 20)
    low1 = _text("Code", 10, 32)
    top2 = _replaced("Unit", "単位", 120, 20)
    low2 = _text("Beta", 120, 32)
    far = _text("Beta", 10, 200)
    s = _session(tmp_path, [top1, low1, top2, low2, far])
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
        _call(s, "editText", elId=el.id, scope="one", changes={"size": 9})
    after = plan_by_id()
    edited = {top1.id, top2.id}
    assert {k: v for k, v in before.items() if k not in edited} == after
    assert low2.id in after and far.id in after  # 単独照合は残る
    assert not edited & after.keys()  # 手編集の要素は置換し直さない


def test_reapply_keeps_hand_edit(tmp_path):
    el = _replaced("Alpha", "アルファ", 10, 20)
    s = _session(tmp_path, [el])
    s.store.add("Alpha", "アルファ")
    pg = s.docs[0].pages[0]
    counts = rpc_methods._page_match_counts(pg, s.store)
    _call(
        s,
        "editText",
        elId=el.id,
        scope="one",
        changes={"text": "Alpha", "family": "Meiryo"},
    )
    assert rpc_methods._page_match_counts(pg, s.store) == counts
    assert s.match_counts(pg) == counts
    _call(s, "reapplyDictPage")
    assert el.text == "Alpha"
    assert el.manual_style == ManualStyle("Meiryo", None, None)
    assert rpc_methods._page_match_counts(pg, s.store) == counts


def test_fingerprint_sees_manual_style(tmp_path):
    el = _replaced("Alpha", "アルファ", 10, 20)
    s = _session(tmp_path, [el])
    pg = s.docs[0].pages[0]
    before = rpc_methods._page_fingerprint(pg)
    el.manual_style = ManualStyle()
    assert rpc_methods._page_fingerprint(pg) != before


def test_revert_clears_manual_style_and_undo_restores(tmp_path):
    el = _replaced("Alpha", "アルファ", 10, 20)
    s = _session(tmp_path, [el])
    _call(
        s,
        "editText",
        elId=el.id,
        scope="one",
        changes={"text": "編集後", "family": "Meiryo", "size": 10},
    )
    assert _call(s, "revertDictMatch", elId=el.id) == {"reverted": True}
    assert el.manual_style is None and el.text == "Alpha" and el.dict_match is None
    _call(s, "undo")
    assert el.manual_style == ManualStyle("Meiryo", 10.0, None)
    assert el.text == "編集後"
    assert el.dict_match == DictMatch(source="Alpha", target="編集後")


def test_cover_resize_keeps_fixed_size(tmp_path):
    s = _session(tmp_path, [])
    el_id = _call(
        s, "addCover", rect={"x": 10, "y": 10, "w": 100, "h": 30}, text="上書き"
    )["elId"]
    el = next(e for e in s.docs[0].pages[0].elements if e.id == el_id)
    _call(s, "editText", elId=el_id, scope="one", changes={"size": 12})
    _call(s, "updateCover", elId=el_id, rect={"x": 10, "y": 10, "w": 40, "h": 8})
    assert el.font_size != 12.0
    assert draw_size(el) == 12.0


def test_pasted_copy_is_editable(tmp_path):
    el = _replaced("Alpha", "アルファ", 10, 20)
    s = _session(tmp_path, [el])
    _call(s, "editText", elId=el.id, scope="one", changes={"family": "Meiryo"})
    _call(s, "copyElements", elIds=[el.id])
    clone_id = _call(s, "pasteElements")["elIds"][0]
    clone = next(e for e in s.docs[0].pages[0].elements if e.id == clone_id)
    assert clone.manual_style == el.manual_style
    assert clone.dict_revert is None
    assert _call(s, "editableText", elId=clone_id)["family"] == "Meiryo"
