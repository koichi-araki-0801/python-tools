"""手順 3 の RPC のうち、選択・削除・移動・拡大縮小・切り取りと貼り付け。

操作の取り消しとやり直しは `test_commands.py` が表で確かめる。
"""

from __future__ import annotations

import math

import pytest
from engine import pdf_engine
from model.document import Document, Page
from model.elements import (
    DictMatch,
    ImageElement,
    LineElement,
    PathElement,
    Rect,
    RectElement,
)

from .builders import by_id, call, open_session, sample_page, text


@pytest.fixture
def s(tmp_path):
    return open_session(tmp_path, sample_page())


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
        ({"rect": _CELL, "textOnly": False}, ["cell", "line", "bar", "path"]),
        # 手で置いた文字は消し、手で置いた枠線は残す
        ({"rect": {"x": 0, "y": 140, "w": 100, "h": 40}}, ["cover"]),
        ({"rect": {"x": 28, "y": 120, "w": 20, "h": 4}}, []),  # 罫線しか無い
        ({"rect": {"x": 150, "y": 150, "w": 10, "h": 10}}, []),
        ({"rect": {"x": 150, "y": 250, "w": 200, "h": 200}}, []),  # ページの外まで
    ],
    ids="default all placed rules-only empty past-the-edge".split(),
)
def test_delete_region(tmp_path, args, deleted):
    cover = text("上書き", 10, 162, invisible=True, manual_cover=True)
    cover.dict_match = DictMatch(source="", target="上書き")
    bar, border = Rect(30, 95, 1, 30), Rect(8, 148, 50, 16)
    els = {
        "cell": text("セル", 10, 112),
        "line": LineElement(bbox=Rect(0, 105, 100, 0), x0=0, y0=105, x1=100, y1=105),
        "bar": RectElement(bbox=bar, rect=bar, fill="#000"),
        "path": PathElement(bbox=Rect(40, 95, 0, 30), d="M40 95 L40 125"),
        "cover": cover,
        "border": RectElement(bbox=border, rect=border, manual_border=True),
    }
    s = open_session(tmp_path, Page(0, 200, 300, elements=list(els.values())))
    assert call(s, "deleteRegion", **args) == {"deleted": len(deleted)}
    assert [name for name, el in els.items() if el.deleted] == deleted
    assert s.undo.canUndo() == bool(deleted)


def test_delete_region_rejects_non_bool_text_only(s):
    with pytest.raises(ValueError):
        call(s, "deleteRegion", rect=_CELL, textOnly="false")


# ---- 選択 ----


def test_select_region_only_fully_inside(s, body):
    """範囲に完全に入る文字だけを返し、範囲をかすめる長い罫線は含めない。"""
    r = call(s, "selectRegion", rect={"x": 0, "y": 25, "w": 100, "h": 40})
    assert r["elIds"] == [body.id]
    assert r["bbox"] == {"x": 10, "y": 40, "w": 60, "h": 12}
    empty = call(s, "selectRegion", rect={"x": 150, "y": 150, "w": 5, "h": 5})
    assert empty == {"elIds": [], "bbox": None, "reflow": False}


@pytest.mark.parametrize("args", [{}, {"rect": {"x": 30, "y": 42, "w": 20, "h": 8}}])
def test_select_region_adds_drawn_ids(s, body, args):
    """画面で範囲に入って見えた要素 (`drawnIds`) は、箱が範囲に入らなくても選ぶ。"""
    args["drawnIds"] = [body.id, 999999]
    r = call(s, "selectRegion", **args)
    assert r["elIds"] == [body.id] and r["reflow"] is False
    assert r["bbox"] == {"x": 10, "y": 40, "w": 60, "h": 12}
    body.deleted = True
    r = call(s, "selectRegion", **args)
    assert r == {"elIds": [], "bbox": None, "reflow": False}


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
    assert r == {"dx": 130, "dy": 0}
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
def test_scale_is_limited_to_the_page(tmp_path, box, origin, want, got):
    el = RectElement(bbox=Rect(*box), rect=Rect(*box))
    s = open_session(tmp_path, Page(0, 200, 100, elements=[el]))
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
def test_single_rule_does_not_shift_across_its_thickness(tmp_path, rule, across, along):
    """罫線は太さを変えないので、太さの向きに伸ばしても位置がずれず、Undo も積まれない。"""
    s = open_session(tmp_path, Page(0, 500, 500, elements=[rule]))
    before = rule.rect
    assert _scale(s, [rule], 20, 10, *across) == {"sx": 1, "sy": 1}
    assert rule.rect == before and not s.undo.canUndo()
    r = _scale(s, [rule], 20, 10, *(a * b for a, b in zip(across, along)))
    assert (r["sx"], r["sy"]) == pytest.approx(along)
    assert (rule.rect.x, rule.rect.y) == (before.x, before.y)


def test_thin_elements_other_than_a_single_rule_scale_both_ways(tmp_path):
    """細い枠・細い画像と、離れた罫線の組は、細い向きにも伸びる。"""
    r = Rect(20, 10, 1.5, 40)
    framed = RectElement(bbox=r, rect=r, stroke="#000000", fill=None)
    image = ImageElement(bbox=r, rect=r)
    pair = [_rule(20, 10, 0.5, 40), _rule(60, 10, 0.5, 40)]
    s = open_session(tmp_path, Page(0, 500, 500, elements=[framed, image, *pair]))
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
    call(s, "removeFile")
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
    call(s, "removeFile")
    assert call(s, "state")["clipboard"]["fileIndex"] == 0
    call(s, "removeFile")
    assert s.clipboard is None
