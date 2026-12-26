"""画面の状態 (`state`)・ページの表示・大きな PDF を少しずつ解析する RPC。"""

from __future__ import annotations

import re

import pymupdf
import pytest
from dictionary import apply as dict_apply
from engine import pdf_engine
from model.document import Document, Page, RasterBackground
from model.elements import DictMatch, DictRevertInfo, ImageElement, ManualStyle, Rect
from web import loader, rpc_common, rpc_methods

from .builders import call, open_session, sample_page, text
from .test_figure_detect import make_stewardship_page

_CHROMATIC = re.compile(r'="#(?!([0-9a-f]{2})\1\1")[0-9a-f]{6}"')


@pytest.fixture
def s():
    return open_session(sample_page())


# ---- 状態 ----


def test_state(s):
    st = call(s, "state")
    assert st["total"] == 1
    assert st["files"][0]["pages"] == 1
    assert st["matches2"] == [[1, 0]]  # 置換済みの見出し 1 つ、未適用の候補 0
    assert st["edits3"] == [[0, 0, 0, 0, 0]]


def test_state_reports_the_kind_of_each_page(s):
    """劣化したページと、置換・移動のできないページを伝える (無言で白紙や文字化けにしない)。"""
    background = RasterBackground(png_bytes=b"\x89PNG", rect=Rect(0, 0, 200, 300))
    ocr = text("OCR", 10, 22, invisible=True)
    # 手で置いた文字も invisible だが、OCR の文字ではない
    placed = text("手動", 10, 22, invisible=True, manual_cover=True)
    s.docs[0].pages += [
        Page(1, 200, 300, is_scanned=True),  # 背景を作れなかった
        Page(2, 200, 300, is_scanned=True, background=background),
        Page(3, 200, 300, elements=[ocr]),
        Page(4, 200, 300, elements=[placed]),
        Page(5, 200, 300, unreadable_text=True, unshown_images=True),
    ]
    st = call(s, "state")
    assert (st["noBackground"], st["truncated"]) == (1, 0)
    assert (st["ocrPages"], st["unreadableText"]) == (1, 1)
    assert st["unshownImages"] == 1
    # OCR の文字には辞書が当たりうるので、「置換対象外」(scanned) には入れない
    assert st["scanned"] == [False, True, True, False, False, False]
    assert st["moveBlocked"] == [False, True, True, True, False, False]


def test_state_counts_removed_borders_and_covers(s):
    header, body, _rule = s.docs[0].pages[0].elements
    call(s, "applyDelete", elIds=[body.id])
    call(s, "addBorder", rect={"x": 5, "y": 5, "w": 100, "h": 80})
    call(s, "addCover", rect={"x": 10, "y": 100, "w": 60, "h": 12}, text="上書き")
    assert call(s, "state")["edits3"] == [[1, 1, 1, 0, 0]]
    # 折返しの置換で隠した行は、利用者が削除したものではないので数えず、一覧にも出さない
    header.dict_revert = DictRevertInfo(
        text="Item",
        bbox=header.bbox,
        wrap_align=None,
        origin_x=header.origin_x,
        origin_y=header.origin_y,
        extra_ids=[body.id],
    )
    assert call(s, "state")["edits3"] == [[0, 1, 1, 0, 0]]
    assert call(s, "removedList")["removed"] == []


def test_remove_file(s):
    s.docs.append(Document(source_path="図面.pdf", pages=[sample_page()]))
    call(s, "removeFile", fileIndex=0)
    assert [d.source_path for d in s.docs] == ["図面.pdf"]
    call(s, "removeFile", fileIndex=9)  # 範囲外は無視する
    assert len(s.docs) == 1


# ---- ページの表示 ----


def test_page_svg(s):
    data = call(s, "pageSvg")
    assert "data-el=" in data["svg"]
    assert (data["width"], data["height"]) == (200, 300)
    assert data["coverFallback"] == 0


def test_page_svg_and_export_svg_report_cover_fallback(s):
    """下の画像が読めない置換済みの透明な文字は白で隠し、その件数を応答に載せる。"""
    area = Rect(0, 50, 80, 40)
    match = DictMatch(source="before", target="置換後")
    s.docs[0].pages[0].elements += [
        ImageElement(bbox=area, rect=area, img_bytes=b"broken"),
        text("置換後", 10, 72, invisible=True, dict_match=match),
    ]
    shown = call(s, "pageSvg")
    assert shown["coverFallback"] == 1 and "<g data-el=" in shown["svg"]
    out = call(s, "exportSvg")
    assert out["coverFallback"] == 1 and "<g><rect " in out["svg"]


def test_page_svg_grayscale_has_no_chromatic_color(s):
    s.docs[0].pages[0].elements[1].color = "#3333cc"
    gray = call(s, "pageSvg", grayscale=True)["svg"]
    assert _CHROMATIC.search(call(s, "pageSvg")["svg"])
    assert not _CHROMATIC.search(gray)
    assert "data-el=" in gray  # 画面で要素を選ぶための印は残る


def test_figure_candidates(s):
    s.docs[0].pages.append(make_stewardship_page())
    assert call(s, "figureCandidates") == {"rects": []}
    rects = call(s, "figureCandidates", page=1)["rects"]
    assert rects == [{"x": 85.0, "y": 249.0, "w": 398.0, "h": 401.0}]


# ---- 大きな PDF: 開くときは解析せず、使うときか `parsePages` で解析する ----


@pytest.fixture
def empty(monkeypatch):
    """PDF をまだ開いていない状態。遅い端末でも `parsePages` 1 回で終わる時間を与える。"""
    monkeypatch.setattr(rpc_methods, "_PARSE_BUDGET_SEC", 60.0)
    s = open_session()
    s.docs = []
    return s


def _open(s, pages, name="a.pdf"):
    pdf = pymupdf.open()
    for i in range(pages):
        page = pdf.new_page(width=300, height=200)
        page.insert_text((40, 60), "Alpha", fontsize=12)
        page.insert_text((40, 90), f"Line {i + 1}", fontsize=12)
    doc = loader.open_document_bytes(name, pdf.tobytes())
    pdf.close()
    s.add_document(doc)
    return doc


def test_opening_and_state_do_not_parse(empty):
    doc = _open(empty, 3)
    assert doc.source_path == "a.pdf" and doc.byte_size > 0
    st = call(empty, "state")
    assert st["total"] == 3 and st["parsed"] == [False] * 3
    assert (st["files"][0]["fileId"], st["files"][0]["parsed"]) == (doc.file_id, 0)
    assert st["matches2"] == [[0, 0]] * 3
    assert not any(pg.parsed for pg in doc.pages)


@pytest.mark.parametrize("method", ["pageSvg", "exportSvg"])
def test_showing_a_page_parses_only_that_page(empty, method):
    _open(empty, 3)
    assert "Line 2" in call(empty, method, page=1)["svg"]
    st = call(empty, "state")
    assert st["parsed"] == [False, True, False]
    assert st["files"][0]["parsed"] == 1


def test_reapply_dict_parses_all_first(empty):
    doc = _open(empty, 3)
    empty.store.add("Alpha", "アルファ")
    assert call(empty, "reapplyDict")["count"] == 3
    assert all(pg.parsed for pg in doc.pages)


def test_remove_file_closes_and_gives_back_budget(empty):
    before = empty.element_budget.remaining
    lazy = _open(empty, 3).lazy
    call(empty, "pageSvg")
    assert empty.element_budget.remaining < before
    call(empty, "removeFile")
    assert empty.element_budget.remaining == before
    assert empty.docs == [] and lazy._pdf.is_closed


def test_pdf_closed_after_all_pages_parsed(empty):
    """全ページを解析し終えたら、開いたままの PDF は要らないので閉じて手放す。"""
    doc = _open(empty, 3)
    lazy = doc.lazy
    call(empty, "pageSvg", page=1)
    assert not lazy._pdf.is_closed
    call(empty, "parsePages", fileId=doc.file_id)
    assert lazy._pdf.is_closed and doc.lazy is None
    # 閉じた後も、解析済みのページは使える。ファイルも外せる。
    assert "Line 2" in call(empty, "pageSvg", page=1)["svg"]
    call(empty, "removeFile")
    assert empty.docs == []


def test_session_close_closes_open_pdfs(empty):
    docs = [_open(empty, 2, "a.pdf"), _open(empty, 2, "b.pdf")]
    lazies = [d.lazy for d in docs]
    empty.close()
    assert all(lz._pdf.is_closed for lz in lazies)
    assert [d.lazy for d in docs] == [None, None]


def test_parse_pages_parses_in_order_and_reports_counts(empty):
    doc = _open(empty, 3)
    empty.store.add("Alpha", "アルファ")
    res = call(empty, "parsePages", fileId=doc.file_id)
    assert (res["parsed"], res["total"], res["fileIndex"]) == (3, 3, 0)
    # 劣化の通知は解析の完了時に `state` から出すので、ここでは返さない
    assert res["pages"] == [
        {
            "pageInFile": i,
            "matches2": [0, 1],
            "edits3": [0, 0, 0, 0, 0],
            "scanned": False,
            "moveBlocked": False,
        }
        for i in range(3)
    ]


@pytest.mark.parametrize(
    "pages,budget,count",
    [
        (60, 60.0, 50),  # 1 回の件数の上限
        (5, 0.0, 1),  # 時間が無くても 1 ページは進める
    ],
)
def test_parse_pages_stops_at_the_limits(empty, monkeypatch, pages, budget, count):
    monkeypatch.setattr(rpc_methods, "_PARSE_BUDGET_SEC", budget)
    doc = _open(empty, pages)
    res = call(empty, "parsePages", fileId=doc.file_id)
    assert len(res["pages"]) == res["parsed"] == count


def test_parse_pages_with_nothing_to_do(empty):
    doc = _open(empty, 2)
    call(empty, "parsePages", fileId=doc.file_id)
    res = call(empty, "parsePages", fileId=doc.file_id)
    assert (res["pages"], res["parsed"], res["total"]) == ([], 2, 2)
    assert call(empty, "parsePages", fileId=999)["missing"] is True


def test_parse_pages_finds_the_file_after_another_is_removed(empty):
    a, b = _open(empty, 1, "a.pdf"), _open(empty, 2, "b.pdf")
    assert a.file_id != b.file_id
    call(empty, "removeFile")
    res = call(empty, "parsePages", fileId=b.file_id)
    assert (res["fileIndex"], res["total"]) == (0, 2)
    assert all(pg.parsed for pg in b.pages)


def test_page_parse_error_degrades_page_instead_of_blocking(empty, monkeypatch):
    """1 ページの解析が例外を出しても、そのページを同じ大きさの白紙にして先へ進む。

    例外のまま返すと `parsePages` が毎回同じページで失敗し、後ろのページが解析されない。
    """
    real = pdf_engine._extract_page

    def flaky(page, index, raster, elements):
        if index == 1:
            raise RuntimeError("broken page")
        return real(page, index, raster, elements)

    monkeypatch.setattr(pdf_engine, "_extract_page", flaky)
    doc = _open(empty, 3)
    assert call(empty, "parsePages", fileId=doc.file_id)["parsed"] == 3
    assert [pg.failed for pg in doc.pages] == [False, True, False]
    assert doc.pages[1].elements == [] and doc.pages[1].parsed
    sizes = {(pg.width_pt, pg.height_pt) for pg in doc.pages}
    assert len(sizes) == 1 and (0, 0) not in sizes
    st = call(empty, "state")
    assert (st["failedPages"], st["truncated"]) == (1, 0)


# ---- 辞書の一致数の覚え置き ----
# 画面は編集のたびに `state` を取り直す。全ページの照合は大きな PDF で数秒かかるので、辞書と
# ページが変わっていなければ覚えた件数を返す。古い件数を返さないことをここで確かめる。


@pytest.fixture
def matched():
    """「Alpha」と「Beta」が辞書に一致するページを 2 枚持つ。"""
    pages = []
    for i in range(2):
        words = ("Alpha", "Beta", f"Line {i + 1}")
        els = [text(w, 40, 60 + 30 * n) for n, w in enumerate(words)]
        pages.append(Page(i, 300, 200, elements=els))
    s = open_session(*pages)
    s.store.add("Alpha", "アルファ")
    s.store.add("Beta", "ベータ")
    return s


def test_cached_state_equals_fresh_after_each_edit(matched):
    s = matched
    alpha, beta, _line = (e.id for e in s.docs[0].pages[0].elements)
    scale = {"ox": 40, "oy": 90, "sx": 2, "sy": 1.5}
    steps = [
        ("applyDictMatch", {"elId": alpha}),
        ("revertDictMatch", {"elId": alpha}),
        ("deleteRegion", {"rect": {"x": 30, "y": 75, "w": 100, "h": 20}}),
        ("restoreElements", {"elIds": [beta]}),
        ("reapplyDict", {}),
        ("undo", {}),
        ("redo", {}),
        ("undo", {}),
        ("moveElements", {"elIds": [beta], "dx": 0, "dy": 30}),
        ("scaleElements", {"elIds": [beta], **scale}),
        ("addCover", {"rect": {"x": 150, "y": 100, "w": 60, "h": 12}, "text": "Alpha"}),
        ("dictAdd", {"source": "Line 1", "target": "行 1"}),
        ("dictDelete", {"id": s.store.all()[0].id}),
    ]
    for method, args in steps:
        call(s, method, **args)
        cached = call(s, "state")["matches2"]
        s._match_cache.clear()
        assert cached == call(s, "state")["matches2"], method


def test_state_replans_only_after_a_dictionary_change(matched, monkeypatch):
    calls = []
    real = dict_apply.plan_replacements

    def counting(page, store):
        calls.append(1)
        return real(page, store)

    call(matched, "state")
    monkeypatch.setattr(dict_apply, "plan_replacements", counting)
    call(matched, "state")
    assert calls == []
    call(matched, "dictAdd", source="Line 2", target="行 2")
    call(matched, "state")
    assert len(calls) == 2  # 全ページ


@pytest.mark.parametrize(
    "name,value",
    [
        ("text", "Beta"),
        ("deleted", True),
        ("origin_x", 99.0),  # 行の中の並び
        ("stretch_x", 1.5),  # 折返しの束ね方
        ("rotation", 90),
        ("manual_style", ManualStyle("Meiryo", None, None)),
        ("reflow", True),  # 手で行を分け直した文字は、辞書でまとめ直さない
    ],
)
def test_fingerprint_sees_what_the_dictionary_match_reads(name, value):
    """照合が見る値が 1 つでも変われば数え直す (見落とすと、覚えた古い件数を返す)。"""
    el = text("Alpha", 40, 60, dict_match=DictMatch("Alpha", "アルファ"))
    page = Page(0, 300, 200, elements=[el])
    before = rpc_common._page_fingerprint(page)
    setattr(el, name, value)
    assert rpc_common._page_fingerprint(page) != before
