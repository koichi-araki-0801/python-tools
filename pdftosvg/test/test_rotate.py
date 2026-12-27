"""90 度の回転 (`web/rotate.py`): ページを中身ごと回す、選んだものだけを回す。"""

from __future__ import annotations

import re

import pymupdf
import pytest
from dictionary import apply as dict_apply
from engine import pdf_engine
from export import svg_exporter
from model.document import Page
from model.elements import (
    ImageElement,
    LineElement,
    PathElement,
    Rect,
    RectElement,
    TextElement,
)
from model.geometry_ops import path_outlines

from .builders import call, open_session, text
from .pdfs import build_rotated_and_label_pdf


def _open(*els, w=200, h=300):
    page = Page(0, w, h, elements=list(els))
    return open_session(page), page


def _state(page):
    """取り消しで元に戻るかを見る、ページの大きさと全要素の中身。"""
    return page.width_pt, page.height_pt, page.turn, [repr(e) for e in page.elements]


# ── ページを中身ごと回す ──


def _shape(el):
    """要素の種類・向き・座標。パスは描き始めの点が違いうるので、通る点の集まりで比べる。"""
    extra = ()
    if isinstance(el, TextElement):
        extra = (el.text, el.rotation, el.font_size, el.origin_x, el.origin_y)
    elif isinstance(el, LineElement):
        extra = tuple(sorted([(el.x0, el.y0), (el.x1, el.y1)]))
    elif isinstance(el, PathElement):
        steps = (s for line in path_outlines(el.d) for s in line)
        extra = tuple(sorted({(round(x, 1), round(y, 1)) for s in steps for x, y in s}))
    elif isinstance(el, ImageElement):
        extra = (el.orient, bool(el.clip_d))
    b = el.bbox
    return [type(el).__name__, b.x, b.y, b.w, b.h, *_flat(extra)]


def _flat(value):
    if not isinstance(value, tuple):
        return [value]
    return [x for v in value for x in _flat(v)]


@pytest.mark.parametrize("turn", [90, 180, 270])
@pytest.mark.parametrize("name", ["vector", "clipped", "label"])
def test_page_matches_the_pdf_read_with_another_rotation(
    name, turn, vector_pdf, clipped_image_pdf, tmp_path
):
    """回した結果が、PDF の `/Rotate` を変えて読み直した結果と同じ。"""
    src = {"vector": vector_pdf, "clipped": clipped_image_pdf}.get(name)
    src = src or build_rotated_and_label_pdf(tmp_path / "label.pdf")
    turned = tmp_path / "turned.pdf"
    with pymupdf.open(src) as pdf:  # `label` は最後のページに縦の見出しがある
        pdf[-1].set_rotation((pdf[-1].rotation + turn) % 360)
        pdf.save(turned)
    want = pdf_engine.load_document(str(turned)).pages[-1]
    page = pdf_engine.load_document(str(src)).pages[-1]
    call(open_session(page), "rotatePage", turn=turn)
    assert (page.width_pt, page.height_pt) == (want.width_pt, want.height_pt)
    assert len(page.elements) == len(want.elements)
    for got, exp in zip(page.live_elements(), want.live_elements()):
        assert _shape(got) == pytest.approx(_shape(exp), abs=0.06)


def _sideways(s, x, y, **kw):
    """下から上へ読む、横倒しの 1 行 (10pt)。箱は幅 12・高さ 60。"""
    return TextElement(
        bbox=Rect(x, y - 60, 12, 60),
        text=s,
        font_family="BIZ UDPGothic",
        font_size=10.0,
        origin_x=x + 10,
        origin_y=y,
        rotation=270,
        **kw,
    )


def test_lying_lines_are_replaced_as_one_word_once_the_page_stands_up():
    els = [_sideways("外国債券", 50, 200), _sideways("投資信託", 62, 200)]
    s, page = _open(*els)
    s.store.add("外国債券投資信託", "Funds", joined=True)
    assert dict_apply.plan_replacements(page, s.store) == []
    call(s, "rotatePage", turn=90)
    assert [e.rotation for e in els] == [0, 0]
    assert call(s, "reapplyDictPage")["count"] == 1
    assert els[0].text == "Funds" and els[1].deleted


def _mixed():
    """置き換えて 2 行をまとめた語・その隠した行・消した線・四角。"""
    top = text("商品", 50, 40, w=20)
    bottom = text("名称", 50, 52, w=20)
    line = LineElement(bbox=Rect(10, 80, 50, 0), x0=10, y0=80, x1=60, y1=80)
    box = RectElement(bbox=Rect(10, 90, 30, 20), rect=Rect(10, 90, 30, 20))
    s, page = _open(top, bottom, line, box)
    s.store.add("商品名称", "Product", joined=True)
    call(s, "reapplyDictPage")
    call(s, "applyDelete", elIds=[line.id])
    return s, page, (top, bottom, line, box)


def test_four_turns_and_undo_return_to_the_start():
    s, page, _els = _mixed()
    svg, start = svg_exporter.page_to_svg(page), _state(page)
    call(s, "rotatePage", turn=270)
    assert (page.width_pt, page.height_pt, page.turn) == (300, 200, 270)
    turned = _state(page)
    call(s, "undo")
    assert _state(page) == start
    call(s, "redo")
    assert _state(page) == turned
    call(s, "rotatePage", turn=90)
    assert page.turn == 0 and svg_exporter.page_to_svg(page) == svg


def test_hidden_and_deleted_elements_come_back_in_place():
    s, page, (top, bottom, line, _box) = _mixed()
    call(s, "rotatePage", turn=90)
    call(s, "revertDictMatch", elId=top.id)
    call(s, "restoreElements", elIds=[line.id])
    # (x, y) は (300 - y, x) へ移る
    assert [(e.origin_x, e.origin_y, e.rotation) for e in (top, bottom)] == [
        (260, 50, 90),
        (248, 50, 90),
    ]
    assert (line.x0, line.y0, line.x1, line.y1) == (220, 10, 220, 60)


def _drawn_at(page):
    """描かれた各行の始点。回した文字は `transform` を当てた後の点にする。"""
    found = []
    for tag in re.findall(r"<text.*?</text>", svg_exporter.page_to_svg(page)):
        turn = re.search(r"rotate\((\d+) (\S+) ([^)]+)\)", tag)
        spans = re.findall(r'<tspan x="([^"]+)" y="([^"]+)"', tag)
        for x, y in spans or re.findall(r'<text[^>]* x="([^"]+)" y="([^"]+)"', tag):
            x, y = float(x), float(y)
            if turn:
                cx, cy = float(turn[2]), float(turn[3])
                for _ in range(int(turn[1]) // 90):
                    x, y = cx - (y - cy), cy + (x - cx)
            found.append((x, y))
    return found


@pytest.mark.parametrize("word", ["外国債券", "外国債券投資", "外国債券投資信託運用"])
def test_lines_of_a_joined_word_are_drawn_where_they_turn_to(word):
    """元の 2 行より少ない・同じ・多いのどれでも、描く行が一緒に回る。"""
    top = text("商品", 50, 40, w=40, size=10.0, font_family="BIZ UDPGothic")
    bottom = text("名称", 50, 52, w=40, size=10.0, font_family="BIZ UDPGothic")
    s, page = _open(top, bottom)
    s.store.add("商品名称", word, joined=True)
    call(s, "reapplyDictPage")
    call(s, "editText", elId=top.id, scope="one", changes={"size": 10.0})
    before = _drawn_at(page)
    call(s, "rotatePage", turn=90)
    want = [(300 - y, x) for x, y in before]
    assert _drawn_at(page) == [pytest.approx(p, abs=0.01) for p in want]


def test_turn_counts_as_an_edit_of_the_page():
    s, page, _els = _mixed()
    assert call(s, "state")["edits3"][0][4] == 0
    call(s, "rotatePage", turn=90)
    assert call(s, "state")["edits3"][0][4] == 90


# ── 選んだものだけを回す ──


def test_picked_elements_turn_around_their_center():
    s, page, (top, _bottom, _line, box) = _mixed()
    res = call(s, "rotateElements", elIds=[box.id])
    assert res["turned"] is True
    assert box.rect == box.bbox == Rect(15, 85, 20, 30)  # 中心 (25, 100) は動かない
    assert (page.width_pt, page.turn, top.rotation) == (200, 0, 0)
    for _ in range(3):
        call(s, "rotateElements", elIds=[box.id])
    assert box.rect == Rect(10, 90, 30, 20)


def test_picked_joined_word_reverts_to_turned_lines():
    s, _page, (top, bottom, *_rest) = _mixed()
    call(s, "rotateElements", elIds=[top.id])
    call(s, "revertDictMatch", elId=top.id)
    assert (top.text, top.rotation, bottom.rotation) == ("商品", 90, 90)
    assert not bottom.deleted
    assert top.origin_y == bottom.origin_y and top.origin_x - bottom.origin_x == 12


def test_turned_elements_stay_in_the_page():
    wide = RectElement(bbox=Rect(20, 0, 150, 10), rect=Rect(20, 0, 150, 10))
    s, page = _open(wide)
    call(s, "rotateElements", elIds=[wide.id])
    assert wide.rect == Rect(90, 0, 10, 150)  # 上へはみ出す分を中へ寄せる
    start = _state(page)
    call(s, "undo")
    call(s, "redo")
    assert _state(page) == start


def test_too_long_elements_are_left_alone():
    tall = RectElement(bbox=Rect(20, 0, 10, 250), rect=Rect(20, 0, 10, 250))
    s, page = _open(tall)
    start = _state(page)
    assert call(s, "rotateElements", elIds=[tall.id]) == {"turned": False}
    assert _state(page) == start and not s.undo.canUndo()


# ── 断るもの ──


@pytest.mark.parametrize("turn", [0, 45, 360, "90", None, True])
def test_bad_turns_are_refused(turn):
    s, _page, _els = _mixed()
    with pytest.raises(ValueError):
        call(s, "rotatePage", turn=turn)


def test_unknown_path_changes_nothing_and_later_edits_can_be_undone():
    s, page, (_top, _bottom, _line, box) = _mixed()
    arc = PathElement(bbox=Rect(0, 0, 9, 9), d="M0,0 A5,5 0 0 1 9,9")
    page.elements.append(arc)
    start = _state(page)
    with pytest.raises(ValueError):
        call(s, "rotatePage", turn=270)
    assert _state(page) == start
    call(s, "applyDelete", elIds=[box.id])
    call(s, "undo")
    assert _state(page) == start


def test_scanned_page_is_refused():
    s, page, (_top, _bottom, _line, box) = _mixed()
    page.elements.append(text("透明な文字", 10, 200, invisible=True))
    with pytest.raises(ValueError):
        call(s, "rotatePage", turn=90)
    with pytest.raises(ValueError):
        call(s, "rotateElements", elIds=[box.id])


def test_image_and_orient_turn_together():
    img = ImageElement(
        bbox=Rect(
            20, 25, 20, 20
        ),  # 切り抜かれて見える箱は、置いた箱より小さいことがある
        rect=Rect(10, 20, 40, 30),
        orient=(-1, 0, 0, 1),
        clip_d="M10,20 H50 V50 Z",
    )
    s, _page = _open(img)
    call(s, "rotatePage", turn=90)
    assert (img.rect, img.bbox) == (Rect(250, 10, 30, 40), Rect(255, 20, 20, 20))
    assert (img.orient, img.clip_d) == ((0, -1, -1, 0), "M280,10 V50 H250 Z")
