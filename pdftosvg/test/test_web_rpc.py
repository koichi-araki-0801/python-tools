"""web.rpc_methods のディスパッチを Qt を起動せず検証する。

QUndoStack の代わりに FakeUndo (push で redo を即実行) を使うことで、
GUI なしで「状態の読み出し」「編集の反映」を確認できる。
"""

from __future__ import annotations

import re

import pytest
from dictionary.store import DictionaryStore
from model.document import Document, Page, RasterBackground
from model.elements import DictMatch, ImageElement, LineElement, Rect, TextElement
from web import rpc_methods
from web.rpc_methods import WebSession

from .test_figure_detect import make_stewardship_page

_CHROMATIC = re.compile(r'="#(?!([0-9a-f]{2})\1\1")[0-9a-f]{6}"')


class FakeUndo:
    """QUndoStack の最小代用 (push=redo 実行、undo/redo、マクロは透過)。"""

    def __init__(self):
        self._stack = []
        self._pos = 0

    def clear(self):
        self._stack = []
        self._pos = 0

    def beginMacro(self):  # noqa: N802
        pass

    def endMacro(self):  # noqa: N802
        pass

    def push(self, cmd):
        del self._stack[self._pos :]
        cmd.redo()
        self._stack.append(cmd)
        self._pos += 1

    def canUndo(self):  # noqa: N802
        return self._pos > 0

    def canRedo(self):  # noqa: N802
        return self._pos < len(self._stack)

    def undo(self):
        if self.canUndo():
            self._pos -= 1
            self._stack[self._pos].undo()
            return self._stack[self._pos]
        return None

    def redo(self):
        if self.canRedo():
            cmd = self._stack[self._pos]
            cmd.redo()
            self._pos += 1
            return cmd
        return None


def _make_doc(path="部品表.pdf") -> Document:
    page = Page(index=0, width_pt=200.0, height_pt=300.0)
    hdr = TextElement(
        bbox=Rect(10, 10, 40, 12),
        text="品番",
        original_text="Item No.",
        origin_x=10,
        origin_y=20,
        is_header=True,
        dict_match=DictMatch(source="Item No.", target="品番"),
    )
    body = TextElement(
        bbox=Rect(10, 40, 60, 12), text="A-1042", origin_x=10, origin_y=50
    )
    rule = LineElement(bbox=Rect(10, 30, 180, 0), x0=10, y0=30, x1=190, y1=30)
    page.elements = [hdr, body, rule]
    return Document(source_path=path, pages=[page])


@pytest.fixture()
def session(tmp_path):
    store = DictionaryStore(tmp_path / "dict.json")
    s = WebSession(store, FakeUndo())
    s.docs = [_make_doc()]
    return s


def test_state(session):
    st = rpc_methods.dispatch(session, "state", {})
    assert st["total"] == 1
    assert st["files"][0]["pages"] == 1
    # ページごとの件数だけを返す (確認状態は持たない)。changed2 / changed3 は廃止
    assert st["matches2"] == [[1, 0]]  # dict_match のある要素 1 つ、未適用の候補 0
    assert st["edits3"] == [[0, 0, 0, 0]]
    assert "changed2" not in st and "changed3" not in st


def test_state_counts_pending_candidates_and_reverted_matches(session):
    """未適用の候補は pending に数え、戻した箇所は applied から pending へ移る。"""
    rpc_methods.dispatch(session, "dictAdd", {"source": "A-1042", "target": "ボルト"})
    assert rpc_methods.dispatch(session, "state", {})["matches2"] == [[1, 1]]
    rpc_methods.dispatch(session, "reapplyDictPage", {"fileIndex": 0, "pageInFile": 0})
    assert rpc_methods.dispatch(session, "state", {})["matches2"] == [[2, 0]]
    body = session.page(0, 0).elements[1]
    rpc_methods.dispatch(
        session, "revertDictMatch", {"fileIndex": 0, "pageInFile": 0, "elId": body.id}
    )
    assert rpc_methods.dispatch(session, "state", {})["matches2"] == [[1, 1]]


def test_state_counts_removed_borders_and_covers_per_page(session):
    """削除・枠線・上書きの件数を、各一覧 RPC と同じ述語で数える。"""
    page = session.page(0, 0)
    body = page.elements[1]
    rpc_methods.dispatch(
        session, "applyDelete", {"fileIndex": 0, "pageInFile": 0, "elIds": [body.id]}
    )
    rpc_methods.dispatch(
        session,
        "addBorder",
        {
            "fileIndex": 0,
            "pageInFile": 0,
            "rect": {"x": 5, "y": 5, "w": 100, "h": 80},
            "color": "#ff0000",
            "width": 2,
        },
    )
    rpc_methods.dispatch(
        session,
        "addCover",
        {
            "fileIndex": 0,
            "pageInFile": 0,
            "rect": {"x": 10, "y": 100, "w": 60, "h": 12},
            "text": "上書き",
        },
    )
    st = rpc_methods.dispatch(session, "state", {})
    assert st["edits3"] == [[1, 1, 1, 0]]
    # 折返し畳み込みで隠した行は「削除」に数えない (removedList と同じ)
    from model.elements import DictRevertInfo

    hdr = page.elements[0]
    hdr.dict_revert = DictRevertInfo(
        text="Item",
        bbox=hdr.bbox,
        wrap_align=None,
        origin_y=hdr.origin_y,
        extra_ids=[body.id],
    )
    assert rpc_methods.dispatch(session, "state", {})["edits3"] == [[0, 1, 1, 0]]


def test_state_counts_scanned_pages_that_lost_their_background(session):
    """背景を作れなかったスキャンページは件数で表に出す (無言で白紙にしない)。

    ベクターページも `background is None` だが劣化ではないので数に入らない
    (`_make_doc` の 1 ページ目がその対照)。
    """
    doc = session.docs[0]
    doc.pages.append(Page(index=1, width_pt=200.0, height_pt=300.0, is_scanned=True))
    doc.pages.append(
        Page(
            index=2,
            width_pt=200.0,
            height_pt=300.0,
            is_scanned=True,
            background=RasterBackground(
                png_bytes=b"\x89PNG", rect=Rect(0, 0, 200, 300)
            ),
        )
    )
    st = rpc_methods.dispatch(session, "state", {})
    assert st["noBackground"] == 1
    # 通知経路は `truncated` と同じ。こちらは劣化なしなので 0 のまま。
    assert st["truncated"] == 0


def test_state_counts_unreadable_text(session):
    """文字を戻せなかったフォントのあるページ数を `unreadableText` で返す。"""
    doc = session.docs[0]
    doc.pages.append(
        Page(index=1, width_pt=200.0, height_pt=300.0, unreadable_text=True)
    )
    doc.pages.append(Page(index=2, width_pt=200.0, height_pt=300.0))
    st = rpc_methods.dispatch(session, "state", {})
    assert st["unreadableText"] == 1


def test_state_counts_pages_with_invisible_ocr_text(session):
    """不可視の OCR 文字を持つページ数を `ocrPages` で返す。手動の上書きは数えない。"""
    doc = session.docs[0]
    ocr = Page(index=1, width_pt=200.0, height_pt=300.0)
    ocr.elements = [TextElement(bbox=Rect(10, 10, 40, 12), text="OCR", invisible=True)]
    manual = Page(index=2, width_pt=200.0, height_pt=300.0)
    manual.elements = [
        TextElement(
            bbox=Rect(10, 10, 40, 12),
            text="手動",
            invisible=True,
            manual_cover=True,
            dict_match=DictMatch(source="", target="手動"),
        )
    ]
    doc.pages.extend([ocr, manual])
    st = rpc_methods.dispatch(session, "state", {})
    assert st["ocrPages"] == 1


def test_state_marks_scanned_pages_as_not_replaceable(session):
    """純スキャンページ (`is_scanned`) をページ単位の `scanned` 列と件数 `scannedPages` で返す。

    手順 2 の「置換対象外」の判定源はこの列だけ (クライアントは `status2 = "na"` に写す)。
    ベクターページは False。不可視 OCR 文字を持つページも `is_scanned` ではないので False
    (辞書が当たりうるため手順 2 を通す)。
    """
    doc = session.docs[0]
    scanned = Page(index=1, width_pt=200.0, height_pt=300.0, is_scanned=True)
    ocr = Page(index=2, width_pt=200.0, height_pt=300.0)
    ocr.elements = [TextElement(bbox=Rect(10, 10, 40, 12), text="OCR", invisible=True)]
    doc.pages.extend([scanned, ocr])
    st = rpc_methods.dispatch(session, "state", {})
    assert st["scanned"] == [False, True, False]
    assert st["scannedPages"] == 1
    # `scanned` は `pages` と添字で対応する (クライアントは添字で引く)
    assert len(st["scanned"]) == len(st["pages"])


def test_page_svg_and_export_svg_report_cover_fallback(session):
    """下の画像が読めない不可視・置換済み文字は白で隠し、その件数を応答に載せる。"""
    pg = session.docs[0].pages[0]
    area = Rect(0, 50, 80, 40)
    pg.elements.append(ImageElement(bbox=area, rect=area, img_bytes=b"broken"))
    pg.elements.append(
        TextElement(
            bbox=Rect(10, 60, 40, 12),
            text="置換後",
            original_text="before",
            invisible=True,
            dict_match=DictMatch(source="before", target="置換後"),
        )
    )
    shown = rpc_methods.dispatch(session, "pageSvg", {"fileIndex": 0, "pageInFile": 0})
    assert shown["coverFallback"] == 1
    assert "<g data-el=" in shown["svg"]
    out = rpc_methods.dispatch(session, "exportSvg", {"fileIndex": 0, "pageInFile": 0})
    assert out["coverFallback"] == 1
    assert "<g><rect " in out["svg"]


def test_page_svg_reports_zero_without_invisible(session):
    shown = rpc_methods.dispatch(session, "pageSvg", {"fileIndex": 0, "pageInFile": 0})
    assert shown["coverFallback"] == 0


def test_page_svg_has_data_el(session):
    data = rpc_methods.dispatch(session, "pageSvg", {"fileIndex": 0, "pageInFile": 0})
    assert "data-el=" in data["svg"]
    assert data["width"] == 200.0 and data["height"] == 300.0


def test_plan_page(session):
    data = rpc_methods.dispatch(session, "planPage", {"fileIndex": 0, "pageInFile": 0})
    assert len(data["changes"]) == 1
    ch = data["changes"][0]
    assert (
        ch["source"] == "Item No." and ch["target"] == "品番" and ch["loc"] == "ヘッダ"
    )
    # "品番" (推定 24pt) は箱幅 40pt に収まるので幅超過なし
    assert ch["warning"] is None


def test_plan_page_width_warning(session):
    """置換語が箱幅を超える場合、change に幅超過警告が乗る。"""
    hdr = session.page(0, 0).elements[0]  # bbox.w=40, font_size=12
    hdr.text = "品番品番品番"  # 全角 6 字 ≒ 72pt > 40*1.05
    data = rpc_methods.dispatch(session, "planPage", {"fileIndex": 0, "pageInFile": 0})
    assert data["changes"][0]["warning"] == "width_overflow"


def test_apply_delete_and_removed_list(session):
    page = session.page(0, 0)
    target = page.elements[1]  # body text
    rpc_methods.dispatch(
        session, "applyDelete", {"fileIndex": 0, "pageInFile": 0, "elIds": [target.id]}
    )
    assert target.deleted is True
    removed = rpc_methods.dispatch(
        session, "removedList", {"fileIndex": 0, "pageInFile": 0}
    )
    assert len(removed["removed"]) == 1
    # undo で戻る
    rpc_methods.dispatch(session, "undo", {})
    assert target.deleted is False


def test_restore_elements_restores_only_the_requested_element(session):
    page = session.page(0, 0)
    hdr, body = page.elements[0], page.elements[1]
    # 2 回に分けて削除する (直近 1 件の undo では body しか戻らない状況を作る)
    rpc_methods.dispatch(
        session, "applyDelete", {"fileIndex": 0, "pageInFile": 0, "elIds": [hdr.id]}
    )
    rpc_methods.dispatch(
        session, "applyDelete", {"fileIndex": 0, "pageInFile": 0, "elIds": [body.id]}
    )
    assert hdr.deleted and body.deleted
    # 古い方 (hdr) だけを戻す
    rpc_methods.dispatch(
        session, "restoreElements", {"fileIndex": 0, "pageInFile": 0, "elIds": [hdr.id]}
    )
    assert hdr.deleted is False
    assert body.deleted is True  # 直近の削除は取り消されていない
    removed = rpc_methods.dispatch(
        session, "removedList", {"fileIndex": 0, "pageInFile": 0}
    )
    assert [r["elId"] for r in removed["removed"]] == [body.id]
    # 戻しは Undo に乗る
    rpc_methods.dispatch(session, "undo", {})
    assert hdr.deleted is True


def test_restore_elements_ignores_live_or_unknown_ids(session):
    page = session.page(0, 0)
    body = page.elements[1]
    before = len(session.undo._stack)
    rpc_methods.dispatch(
        session,
        "restoreElements",
        {"fileIndex": 0, "pageInFile": 0, "elIds": [body.id, 99999]},
    )
    assert body.deleted is False
    assert len(session.undo._stack) == before  # 対象なしなら履歴を積まない


def test_removed_list_hides_lines_folded_by_dict_wrap(session):
    """辞書の折返し畳み込みで論理削除した後続行は「削除した要素」ではないので一覧に出さない。"""
    from model.elements import DictRevertInfo

    page = session.page(0, 0)
    hdr, body = page.elements[0], page.elements[1]
    body.deleted = True
    hdr.dict_revert = DictRevertInfo(
        text="Item",
        bbox=hdr.bbox,
        wrap_align=None,
        origin_y=hdr.origin_y,
        extra_ids=[body.id],
    )
    removed = rpc_methods.dispatch(
        session, "removedList", {"fileIndex": 0, "pageInFile": 0}
    )
    assert removed["removed"] == []


def test_delete_region(session):
    page = session.page(0, 0)
    body = page.elements[1]  # bbox(10,40,60,12)
    # 重なる矩形 → 削除される
    rpc_methods.dispatch(
        session,
        "deleteRegion",
        {"fileIndex": 0, "pageInFile": 0, "rect": {"x": 0, "y": 35, "w": 100, "h": 40}},
    )
    assert body.deleted is True
    # 戻して、重ならない矩形では何も消えない
    rpc_methods.dispatch(session, "undo", {})
    assert body.deleted is False
    before = len(page.live_elements())
    rpc_methods.dispatch(
        session,
        "deleteRegion",
        {
            "fileIndex": 0,
            "pageInFile": 0,
            "rect": {"x": 150, "y": 150, "w": 10, "h": 10},
        },
    )
    assert len(page.live_elements()) == before


def _table_page_with_rules(session):
    """セルの文字 1 つと、そのセルを横切る罫線・細い矩形・線分のパスを足したページ。"""
    from model.elements import PathElement, RectElement

    page = session.page(0, 0)
    text = TextElement(
        bbox=Rect(10, 100, 40, 12), text="セル", origin_x=10, origin_y=110
    )
    line = LineElement(bbox=Rect(0, 105, 100, 0), x0=0, y0=105, x1=100, y1=105)
    thin = RectElement(bbox=Rect(30, 95, 1, 30), rect=Rect(30, 95, 1, 30), fill="#000")
    seg = PathElement(bbox=Rect(40, 95, 0, 30), d="M40 95 L40 125")
    page.elements.extend([text, line, thin, seg])
    return page, text, line, thin, seg


_CELL = {"x": 5, "y": 98, "w": 80, "h": 20}
_PAGE0 = {"fileIndex": 0, "pageInFile": 0}


def test_delete_region_keeps_rules_by_default(session):
    _, text, line, thin, seg = _table_page_with_rules(session)
    rpc_methods.dispatch(session, "deleteRegion", {**_PAGE0, "rect": _CELL})
    assert text.deleted
    assert not line.deleted and not thin.deleted and not seg.deleted


def test_delete_region_all_when_text_only_false(session):
    _, text, line, thin, seg = _table_page_with_rules(session)
    rpc_methods.dispatch(
        session, "deleteRegion", {**_PAGE0, "rect": _CELL, "textOnly": False}
    )
    assert text.deleted and line.deleted and thin.deleted and seg.deleted


def test_delete_region_rejects_non_bool_text_only(session):
    with pytest.raises(ValueError):
        rpc_methods.dispatch(
            session, "deleteRegion", {**_PAGE0, "rect": _CELL, "textOnly": "false"}
        )


def test_delete_region_text_only_removes_manual_cover_keeps_border(session):
    from model.elements import RectElement

    page = session.page(0, 0)
    cover = TextElement(
        bbox=Rect(10, 150, 40, 12),
        text="上書き",
        invisible=True,
        manual_cover=True,
        dict_match=DictMatch(source="", target="上書き"),
    )
    border = RectElement(
        bbox=Rect(8, 148, 50, 16),
        rect=Rect(8, 148, 50, 16),
        manual_border=True,
    )
    page.elements.extend([cover, border])
    rpc_methods.dispatch(
        session,
        "deleteRegion",
        {**_PAGE0, "rect": {"x": 0, "y": 140, "w": 100, "h": 40}},
    )
    assert cover.deleted and not border.deleted


def test_delete_region_no_text_pushes_nothing(session):
    _table_page_with_rules(session)
    rpc_methods.dispatch(
        session,
        "deleteRegion",
        {**_PAGE0, "rect": {"x": 28, "y": 120, "w": 20, "h": 4}},
    )
    assert not session.undo.canUndo()


def test_remove_file(session):
    session.docs.append(_make_doc("図面.pdf"))
    assert len(session.docs) == 2
    rpc_methods.dispatch(session, "removeFile", {"fileIndex": 0})
    assert len(session.docs) == 1
    # 先頭を消したので残るのは 2 番目に追加したファイル
    assert session.docs[0].source_path == "図面.pdf"
    # 範囲外の index は無視 (例外を投げない)
    rpc_methods.dispatch(session, "removeFile", {"fileIndex": 9})
    assert len(session.docs) == 1


def test_add_border(session):
    page = session.page(0, 0)
    before = len(page.live_elements())
    rpc_methods.dispatch(
        session,
        "addBorder",
        {
            "fileIndex": 0,
            "pageInFile": 0,
            "rect": {"x": 5, "y": 5, "w": 100, "h": 80},
            "color": "#ff0000",
            "width": 2,
        },
    )
    el = page.elements[-1]  # AddElementCommand は末尾へ追加する
    assert el.stroke == "#ff0000" and el.fill is None and el.stroke_width == 2.0
    assert el.kind == "rect" and el.deleted is False
    assert len(page.live_elements()) == before + 1
    # 書き出し SVG に枠線が出る (塗りなし stroke 指定)
    data = rpc_methods.dispatch(session, "pageSvg", {"fileIndex": 0, "pageInFile": 0})
    assert 'stroke="#ff0000"' in data["svg"] and 'fill="none"' in data["svg"]
    # undo で消え、redo で戻る (既存の選択→削除でも消せる前提の通常要素)
    rpc_methods.dispatch(session, "undo", {})
    assert el.deleted is True and len(page.live_elements()) == before
    rpc_methods.dispatch(session, "redo", {})
    assert el.deleted is False and len(page.live_elements()) == before + 1


def test_add_border_marks_the_element_as_a_manual_border(session):
    """枠線ツールで置いた矩形だけに「利用者が置いた」印が付く (PDF 由来の矩形には付かない)。"""
    page = session.page(0, 0)
    pdf_rects = [e for e in page.elements if e.kind == "rect"]
    assert all(getattr(e, "manual_border", False) is False for e in pdf_rects)
    rpc_methods.dispatch(
        session,
        "addBorder",
        {
            "fileIndex": 0,
            "pageInFile": 0,
            "rect": {"x": 5, "y": 5, "w": 100, "h": 80},
            "color": "#ff0000",
            "width": 2,
        },
    )
    assert page.elements[-1].manual_border is True


@pytest.mark.parametrize("method", ["deleteRegion", "addBorder"])
def test_rect_arg_rejects_non_finite_values(session, method):
    """非有限の矩形はどの入口でも拒否する (`_fmt` が SVG へ書き込む値になる)。"""
    args = {
        "fileIndex": 0,
        "pageInFile": 0,
        "rect": {"x": 0, "y": 0, "w": float("inf"), "h": 10},
    }
    with pytest.raises(ValueError):
        rpc_methods.dispatch(session, method, args)


def test_delete_region_still_accepts_a_rect_past_the_page_edge(session):
    """範囲削除はページの外まで引いた選択でも成立する (矩形は成果物に残らない)。"""
    args = {
        "fileIndex": 0,
        "pageInFile": 0,
        "rect": {"x": 150, "y": 250, "w": 200, "h": 200},
    }
    rpc_methods.dispatch(session, "deleteRegion", args)  # 例外が出ないこと


def test_add_border_rejects_a_rect_past_the_page_edge(session):
    """枠線は成果物に残るのでページ内を要求する。"""
    args = {
        "fileIndex": 0,
        "pageInFile": 0,
        "rect": {"x": 150, "y": 250, "w": 200, "h": 200},
        "color": "#000000",
        "width": 1,
    }
    with pytest.raises(ValueError):
        rpc_methods.dispatch(session, "addBorder", args)


def _place_border(session, *, color="#000000", width=1.0):
    """テスト用に枠線を 1 つ置き、その要素を返す。"""
    rpc_methods.dispatch(
        session,
        "addBorder",
        {
            "fileIndex": 0,
            "pageInFile": 0,
            "rect": {"x": 5, "y": 5, "w": 100, "h": 80},
            "color": color,
            "width": width,
        },
    )
    return session.page(0, 0).elements[-1]


def test_border_list_returns_manual_borders_only(session):
    """一覧に出るのは利用者が置いた未削除の枠線だけ (PDF 由来の矩形は出ない)。"""
    el = _place_border(session, color="#ff0000", width=2)
    got = rpc_methods.dispatch(
        session, "borderList", {"fileIndex": 0, "pageInFile": 0}
    )["borders"]
    assert got == [
        {
            "elId": el.id,
            "rect": {"x": 5.0, "y": 5.0, "w": 100.0, "h": 80.0},
            "color": "#ff0000",
            "width": 2.0,
        }
    ]
    # 削除したら一覧から消える
    rpc_methods.dispatch(
        session, "applyDelete", {"fileIndex": 0, "pageInFile": 0, "elIds": [el.id]}
    )
    assert (
        rpc_methods.dispatch(session, "borderList", {"fileIndex": 0, "pageInFile": 0})[
            "borders"
        ]
        == []
    )


def test_update_border_changes_rect_color_and_width_and_undo_restores_them(session):
    """位置・色・太さを変えられ、Undo で元へ戻る。"""
    el = _place_border(session, color="#000000", width=1)
    rpc_methods.dispatch(
        session,
        "updateBorder",
        {
            "fileIndex": 0,
            "pageInFile": 0,
            "elId": el.id,
            "rect": {"x": 10, "y": 20, "w": 50, "h": 40},
            "color": "#00ff00",
            "width": 3,
        },
    )
    assert el.stroke == "#00ff00" and el.stroke_width == 3.0
    assert (el.bbox.x, el.bbox.y, el.bbox.w, el.bbox.h) == (10.0, 20.0, 50.0, 40.0)
    assert (el.rect.x, el.rect.y, el.rect.w, el.rect.h) == (10.0, 20.0, 50.0, 40.0)
    rpc_methods.dispatch(session, "undo", {})
    assert el.stroke == "#000000" and el.stroke_width == 1.0
    assert (el.bbox.x, el.bbox.y, el.bbox.w, el.bbox.h) == (5.0, 5.0, 100.0, 80.0)


def test_update_border_accepts_width_alone(session):
    """太さだけを変えられる (矩形を送らずに済む)。"""
    el = _place_border(session, width=1)
    rpc_methods.dispatch(
        session,
        "updateBorder",
        {"fileIndex": 0, "pageInFile": 0, "elId": el.id, "width": 4},
    )
    assert el.stroke_width == 4.0
    assert (el.bbox.x, el.bbox.w) == (5.0, 100.0)  # 矩形は動かない


def test_update_border_requires_at_least_one_change(session):
    """何も指定しない `updateBorder` は拒否する (無変更の 1 段が Undo に積まれるのを防ぐ)。"""
    el = _place_border(session)
    with pytest.raises(ValueError):
        rpc_methods.dispatch(
            session, "updateBorder", {"fileIndex": 0, "pageInFile": 0, "elId": el.id}
        )


def test_update_border_rejects_a_deleted_border(session):
    """削除済みの枠線は書き換えない。"""
    el = _place_border(session)
    rpc_methods.dispatch(
        session, "applyDelete", {"fileIndex": 0, "pageInFile": 0, "elIds": [el.id]}
    )
    with pytest.raises(ValueError):
        rpc_methods.dispatch(
            session,
            "updateBorder",
            {"fileIndex": 0, "pageInFile": 0, "elId": el.id, "width": 2},
        )


def test_update_border_rejects_a_non_border_element(session):
    """PDF 由来の要素を `updateBorder` で書き換えられない。"""
    other = session.page(0, 0).live_elements()[0]
    with pytest.raises(ValueError):
        rpc_methods.dispatch(
            session,
            "updateBorder",
            {"fileIndex": 0, "pageInFile": 0, "elId": other.id, "width": 2},
        )


def test_update_border_rejects_a_rect_past_the_page_edge(session):
    """枠線は成果物に残るので、変更後もページ内を要求する (`addBorder` と同じ検査)。"""
    el = _place_border(session)
    with pytest.raises(ValueError):
        rpc_methods.dispatch(
            session,
            "updateBorder",
            {
                "fileIndex": 0,
                "pageInFile": 0,
                "elId": el.id,
                "rect": {"x": 150, "y": 250, "w": 200, "h": 200},
            },
        )


@pytest.mark.parametrize("bad", [0, 0.4, 20.5, float("inf")])
def test_update_border_rejects_an_out_of_range_width(session, bad):
    """太さは `addBorder` と同じ範囲 ([0.5, 20]・有限) を要求する。"""
    el = _place_border(session)
    with pytest.raises(ValueError):
        rpc_methods.dispatch(
            session,
            "updateBorder",
            {"fileIndex": 0, "pageInFile": 0, "elId": el.id, "width": bad},
        )


def test_dict_add_and_list(session):
    rpc_methods.dispatch(session, "dictAdd", {"source": "Q'ty", "target": "数量"})
    lst = rpc_methods.dispatch(session, "dictList", {})
    sources = [e["source"] for e in lst["entries"]]
    assert "Q'ty" in sources
    # joined 指定なしの手入力登録は非連結、payload には suggestJoin も乗る
    assert lst["entries"][0]["joined"] is False
    assert lst["suggestJoin"] is False


def _wrapped_pair_session(tmp_path):
    """折返し 2 行 (商品/名称) を持つ 1 ページのセッションを作る。"""
    page = Page(index=0, width_pt=200.0, height_pt=300.0)
    top = TextElement(
        bbox=Rect(50, 28, 20, 12), text="商品", font_size=12, origin_x=50, origin_y=40
    )
    bottom = TextElement(
        bbox=Rect(50, 40, 20, 12), text="名称", font_size=12, origin_x=50, origin_y=52
    )
    page.elements = [top, bottom]
    s = WebSession(DictionaryStore(tmp_path / "d.json"), FakeUndo())
    s.docs = [Document(source_path="表.pdf", pages=[page])]
    return s, top, bottom


def test_dict_suggest_joins_only_when_enabled(tmp_path):
    """クリック取り込みの連結は setSuggestJoin ON のときのみ。既定はクリック行を返す。"""
    s, _top, bottom = _wrapped_pair_session(tmp_path)

    r = rpc_methods.dispatch(
        s, "dictSuggest", {"fileIndex": 0, "pageInFile": 0, "elId": bottom.id}
    )
    assert r["source"] == "名称" and r["joined"] is False  # 既定 OFF はクリック行のみ

    rpc_methods.dispatch(s, "setSuggestJoin", {"value": True})
    r = rpc_methods.dispatch(
        s, "dictSuggest", {"fileIndex": 0, "pageInFile": 0, "elId": bottom.id}
    )
    # ON ならクリックは 2 行目でも文全体を返し、連結の印が立つ
    assert r["source"] == "商品名称" and r["joined"] is True

    # 範囲外/不明な elId は空文字 (クライアントはクリック行へフォールバック)
    r2 = rpc_methods.dispatch(
        s, "dictSuggest", {"fileIndex": 0, "pageInFile": 0, "elId": 999999}
    )
    assert r2["source"] == "" and r2["joined"] is False


def test_reapply_joins_only_joined_entries(tmp_path):
    """一括適用の連結照合は連結由来 (joined=True) エントリのみに一致する。"""
    s, top, bottom = _wrapped_pair_session(tmp_path)

    # 手入力 (joined なし) の連結形は一致しない = 2 行は畳まれない
    rpc_methods.dispatch(s, "dictAdd", {"source": "商品名称", "target": "Product"})
    r = rpc_methods.dispatch(s, "reapplyDictPage", {"fileIndex": 0, "pageInFile": 0})
    assert r["count"] == 0
    assert top.text == "商品" and bottom.deleted is False

    # 連結取り込み由来 (joined=True) で登録し直すと連結照合され 2 行目が畳まれる
    rpc_methods.dispatch(
        s, "dictAdd", {"source": "商品名称", "target": "Product", "joined": True}
    )
    r = rpc_methods.dispatch(s, "reapplyDictPage", {"fileIndex": 0, "pageInFile": 0})
    assert r["count"] == 1
    assert top.text == "Product" and bottom.deleted is True
    # undo で戻る (FakeUndo はマクロ透過のため置換と削除を 1 回ずつ戻す)
    rpc_methods.dispatch(s, "undo", {})
    rpc_methods.dispatch(s, "undo", {})
    assert top.text == "商品" and bottom.deleted is False


def test_dict_json_roundtrip(tmp_path):
    # 書き出し元セッション: dictJson が共有用 JSON 文字列を返す
    s1 = WebSession(DictionaryStore(tmp_path / "d1.json"), FakeUndo())
    rpc_methods.dispatch(s1, "dictAdd", {"source": "Item No.", "target": "品番"})
    rpc_methods.dispatch(s1, "dictAdd", {"source": "Q'ty", "target": "数量"})
    res = rpc_methods.dispatch(s1, "dictJson", {})
    assert res["count"] == 2

    # 別セッションへ文字列のまま取り込み (ブラウザ保存/読込を模す)
    s2 = WebSession(DictionaryStore(tmp_path / "d2.json"), FakeUndo())
    imp = rpc_methods.dispatch(s2, "dictImportJson", {"json": res["json"]})
    assert imp["imported"] == 2
    sources = [e["source"] for e in imp["entries"]]
    assert "Item No." in sources and "Q'ty" in sources


def test_reapply_dict(session):
    # 辞書に body テキストの語を登録して再適用 (ヘッダ・本文を問わず全文が対象)
    rpc_methods.dispatch(session, "dictAdd", {"source": "A-1042", "target": "ボルト"})
    r = rpc_methods.dispatch(session, "reapplyDict", {})
    assert r["count"] >= 1
    assert r["warnings"] == 0  # "ボルト" は箱幅に収まる
    assert session.page(0, 0).elements[1].text == "ボルト"


def test_reapply_dict_page_scopes_to_one_page(session):
    """reapplyDictPage は指定ページだけに効き、他ファイル/ページは変えない。"""
    session.docs.append(_make_doc("図面.pdf"))  # file 1 を追加 (計 2 ファイル)
    rpc_methods.dispatch(session, "dictAdd", {"source": "A-1042", "target": "ボルト"})

    r = rpc_methods.dispatch(
        session, "reapplyDictPage", {"fileIndex": 1, "pageInFile": 0}
    )

    assert r["count"] == 1 and r["warnings"] == 0
    assert session.page(1, 0).elements[1].text == "ボルト"  # 対象ページは置換
    assert session.page(0, 0).elements[1].text == "A-1042"  # 他ファイルは不変
    # undo で対象ページのみ戻る
    rpc_methods.dispatch(session, "undo", {})
    assert session.page(1, 0).elements[1].text == "A-1042"


def test_revert_dict_match_single_and_plan_page_states(session):
    """1 件だけ戻す: 要素は置換前へ、planPage は pending 行として並べ続ける。"""
    rpc_methods.dispatch(session, "dictAdd", {"source": "A-1042", "target": "ボルト"})
    rpc_methods.dispatch(session, "reapplyDictPage", {"fileIndex": 0, "pageInFile": 0})
    body = session.page(0, 0).elements[1]
    assert body.text == "ボルト"
    plan = rpc_methods.dispatch(session, "planPage", {"fileIndex": 0, "pageInFile": 0})
    assert [c["state"] for c in plan["changes"]] == ["applied", "applied"]

    r = rpc_methods.dispatch(
        session, "revertDictMatch", {"fileIndex": 0, "pageInFile": 0, "elId": body.id}
    )
    assert r["reverted"] is True
    assert (
        body.text == "A-1042" and body.dict_match is None and body.dict_revert is None
    )
    plan = rpc_methods.dispatch(session, "planPage", {"fileIndex": 0, "pageInFile": 0})
    rows = {c["elId"]: c for c in plan["changes"]}
    assert rows[body.id]["state"] == "pending"
    assert rows[body.id]["source"] == "A-1042" and rows[body.id]["target"] == "ボルト"
    # 戻した後も候補は残る (一覧から消えない): hdr 適用 1 件 + body 未適用 1 件
    assert rpc_methods.dispatch(session, "state", {})["matches2"] == [[1, 1]]
    # 戻しは Undo/Redo に乗る
    rpc_methods.dispatch(session, "undo", {})
    assert body.text == "ボルト"
    rpc_methods.dispatch(session, "redo", {})
    assert body.text == "A-1042"
    # 復元情報が無い要素は no-op
    r = rpc_methods.dispatch(
        session, "revertDictMatch", {"fileIndex": 0, "pageInFile": 0, "elId": body.id}
    )
    assert r["reverted"] is False
    # 戻しはその場限り: 次の再適用でまた置換される
    r = rpc_methods.dispatch(
        session, "reapplyDictPage", {"fileIndex": 0, "pageInFile": 0}
    )
    assert r["count"] == 1 and body.text == "ボルト"


def test_revert_dict_match_wrapped_group(tmp_path):
    """折返し畳み込みを戻すと 2 行目が再表示され、合成領域・ベースラインも元へ戻る。"""
    s, top, bottom = _wrapped_pair_session(tmp_path)
    rpc_methods.dispatch(
        s, "dictAdd", {"source": "商品名称", "target": "Product", "joined": True}
    )
    rpc_methods.dispatch(s, "reapplyDictPage", {"fileIndex": 0, "pageInFile": 0})
    assert top.text == "Product" and bottom.deleted is True
    rpc_methods.dispatch(
        s, "revertDictMatch", {"fileIndex": 0, "pageInFile": 0, "elId": top.id}
    )
    assert top.text == "商品" and bottom.deleted is False
    assert (top.bbox.x, top.bbox.y, top.bbox.w, top.bbox.h) == (50.0, 28.0, 20.0, 12.0)
    assert top.origin_y == 40 and top.wrap_align is None


def test_apply_dict_match_applies_only_one_element(session):
    """applyDictMatch は指定要素だけを置換する (他の候補は未置換のまま)。"""
    session.page(0, 0).elements.append(
        TextElement(bbox=Rect(10, 60, 60, 12), text="A-1042", origin_x=10, origin_y=70)
    )
    body, other = session.page(0, 0).elements[1], session.page(0, 0).elements[3]
    rpc_methods.dispatch(session, "dictAdd", {"source": "A-1042", "target": "ボルト"})
    r = rpc_methods.dispatch(
        session, "applyDictMatch", {"fileIndex": 0, "pageInFile": 0, "elId": other.id}
    )
    assert r["count"] == 1
    assert other.text == "ボルト" and body.text == "A-1042"
    plan = rpc_methods.dispatch(session, "planPage", {"fileIndex": 0, "pageInFile": 0})
    rows = {c["elId"]: c for c in plan["changes"]}
    assert rows[body.id]["state"] == "pending" and rows[other.id]["state"] == "applied"
    # 候補でない要素は no-op
    r = rpc_methods.dispatch(
        session, "applyDictMatch", {"fileIndex": 0, "pageInFile": 0, "elId": 999999}
    )
    assert r["count"] == 0


def test_figure_candidates_empty_when_no_heading(session):
    data = rpc_methods.dispatch(
        session, "figureCandidates", {"fileIndex": 0, "pageInFile": 0}
    )
    assert data == {"rects": []}


def test_figure_candidates_returns_detected_rect(session):
    session.docs[0].pages.append(make_stewardship_page())
    data = rpc_methods.dispatch(
        session, "figureCandidates", {"fileIndex": 0, "pageInFile": 1}
    )
    assert data["rects"] == [{"x": 85.0, "y": 249.0, "w": 398.0, "h": 401.0}]


def test_page_svg_grayscale_has_no_chromatic_color(session):
    session.docs[0].pages[0].elements[1].color = "#3333cc"
    color = rpc_methods.dispatch(session, "pageSvg", {"fileIndex": 0, "pageInFile": 0})
    gray = rpc_methods.dispatch(
        session, "pageSvg", {"fileIndex": 0, "pageInFile": 0, "grayscale": True}
    )
    assert _CHROMATIC.search(color["svg"])
    assert not _CHROMATIC.search(gray["svg"])
    assert "data-el=" in gray["svg"]  # プレビュー用の注釈は残る


def test_export_svg_name_and_clip(session):
    args = {
        "fileIndex": 0,
        "pageInFile": 0,
        "grayscale": True,
        "clip": {"x": 0, "y": 0, "w": 100, "h": 100},
        "figIndex": 2,
    }
    data = rpc_methods.dispatch(session, "exportSvg", args)
    assert data["name"] == "部品表_p1_fig2_gray.svg"
    assert 'viewBox="0 0 106 106"' in data["svg"]  # clip + CLIP_MARGIN
    assert "data-el=" not in data["svg"]
    # grayscale だけ → _gray、clip だけ → _fig1、どちらも無し → 従来名
    assert (
        rpc_methods.dispatch(
            session, "exportSvg", {"fileIndex": 0, "pageInFile": 0, "grayscale": True}
        )["name"]
        == "部品表_p1_gray.svg"
    )
    assert (
        rpc_methods.dispatch(
            session,
            "exportSvg",
            {
                "fileIndex": 0,
                "pageInFile": 0,
                "clip": {"x": 0, "y": 0, "w": 10, "h": 10},
            },
        )["name"]
        == "部品表_p1_fig1.svg"
    )
    assert (
        rpc_methods.dispatch(session, "exportSvg", {"fileIndex": 0, "pageInFile": 0})[
            "name"
        ]
        == "部品表_p1.svg"
    )


_FIG = {"grayscale": True, "clip": {"x": 0, "y": 0, "w": 9, "h": 9}, "figIndex": 2}


@pytest.mark.parametrize(
    "extra,want",
    [
        ({"name": "月報"}, "月報_p1.svg"),
        ({"name": "月報", **_FIG}, "月報_p1_fig2_gray.svg"),
        ({"name": "月報", "nameAs": "file"}, "月報.svg"),
        ({"name": "月報", "nameAs": "file", **_FIG}, "月報.svg"),
        ({"name": " a/b.SVG ", "nameAs": "file"}, "a_b.svg"),
        ({"name": "月報.zip", "nameAs": "file"}, "月報.zip.svg"),
        ({"name": "con", "nameAs": "file"}, "_con.svg"),
        ({"name": " . ", "nameAs": "file"}, "部品表_p1.svg"),
        ({"name": "", "nameAs": "prefix"}, "部品表_p1.svg"),
        ({"name": None}, "部品表_p1.svg"),
    ],
)
def test_export_svg_uses_the_given_name(session, extra, want):
    args = {"fileIndex": 0, "pageInFile": 0, **extra}
    assert rpc_methods.dispatch(session, "exportSvg", args)["name"] == want


def test_export_svg_rejects_unknown_name_kind(session):
    args = {"fileIndex": 0, "pageInFile": 0, "name": "a", "nameAs": "x"}
    with pytest.raises(ValueError):
        rpc_methods.dispatch(session, "exportSvg", args)


@pytest.mark.parametrize(
    "clip",
    [
        {"x": 0, "y": 0, "w": 0, "h": 10},  # 幅 0
        {"x": -1, "y": 0, "w": 10, "h": 10},  # 負
        {"x": 0, "y": 0, "w": 10},  # 欠け
        {"x": "a", "y": 0, "w": 10, "h": 10},  # 数値でない
        {"x": 0, "y": 0, "w": 1e400, "h": 10},  # inf
        {"x": 150, "y": 0, "w": 100, "h": 10},  # ページ (200x300) の外
        "0,0,10,10",  # 型違い
    ],
)
def test_bad_clip_is_rejected(session, clip):
    with pytest.raises(ValueError):
        rpc_methods.dispatch(
            session, "exportSvg", {"fileIndex": 0, "pageInFile": 0, "clip": clip}
        )


def _cover_args(**extra):
    base = {"fileIndex": 0, "pageInFile": 0}
    base.update(extra)
    return base


def test_add_cover_creates_invisible_replaced_text(session):
    res = rpc_methods.dispatch(
        session,
        "addCover",
        _cover_args(rect={"x": 10, "y": 100, "w": 80, "h": 20}, text="置換語"),
    )
    pg = session.docs[0].pages[0]
    el = next(e for e in pg.elements if e.id == res["elId"])
    assert isinstance(el, TextElement)
    assert el.invisible and el.manual_cover and not el.deleted
    assert el.text == "置換語" and el.dict_match == DictMatch(
        source="", target="置換語"
    )
    assert el.bbox == Rect(10, 100, 80, 20)
    assert (el.origin_x, el.origin_y) == (10, 120)
    assert el.font_size == pytest.approx(14.0)  # 高さ 20 × 0.7
    assert el.z == max(e.z for e in pg.elements)
    assert el.font_family == "BIZ UDPGothic"  # 和文 → 同梱ゴシック
    shown = rpc_methods.dispatch(session, "pageSvg", _cover_args())
    assert f'<g data-el="{el.id}"><rect ' in shown["svg"]
    assert "置換語" in shown["svg"]


def test_add_cover_with_empty_text_draws_rect_only(session):
    res = rpc_methods.dispatch(
        session,
        "addCover",
        _cover_args(rect={"x": 10, "y": 100, "w": 80, "h": 20}, text=""),
    )
    shown = rpc_methods.dispatch(session, "pageSvg", _cover_args())
    line = next(
        ln for ln in shown["svg"].splitlines() if f'data-el="{res["elId"]}"' in ln
    )
    assert "<text" not in line and line.endswith("/></g>")


def test_add_cover_sanitizes_and_caps_text(session):
    res = rpc_methods.dispatch(
        session,
        "addCover",
        _cover_args(
            rect={"x": 10, "y": 100, "w": 80, "h": 20}, text="a\x00b" + "x" * 300
        ),
    )
    el = next(e for e in session.docs[0].pages[0].elements if e.id == res["elId"])
    assert "\x00" not in el.text and len(el.text) == rpc_methods.MAX_COVER_TEXT_CHARS


@pytest.mark.parametrize("bad_text", [0, False, ["a"], {"a": "b"}, 3.5])
def test_add_cover_rejects_non_string_text(session, bad_text):
    """``text`` は `_parse_rect_arg` と同じ「信用しない」方針: 文字列以外は ``str()`` で
    黙って文字列化せず拒否する (`0` を "or" 判定で空文字へ落とさないのも含む)。"""
    with pytest.raises(ValueError):
        rpc_methods.dispatch(
            session,
            "addCover",
            _cover_args(rect={"x": 10, "y": 100, "w": 80, "h": 20}, text=bad_text),
        )


def test_add_cover_rejects_rect_outside_page(session):
    with pytest.raises(ValueError):
        rpc_methods.dispatch(
            session,
            "addCover",
            _cover_args(rect={"x": 150, "y": 0, "w": 100, "h": 10}, text="x"),
        )


def test_add_cover_is_undoable(session):
    res = rpc_methods.dispatch(
        session,
        "addCover",
        _cover_args(rect={"x": 10, "y": 100, "w": 80, "h": 20}, text="x"),
    )
    rpc_methods.dispatch(session, "undo", {})
    el = next(e for e in session.docs[0].pages[0].elements if e.id == res["elId"])
    assert el.deleted
    assert rpc_methods.dispatch(session, "coverList", _cover_args())["covers"] == []


def test_cover_list_returns_live_manual_covers_only(session):
    a = rpc_methods.dispatch(
        session,
        "addCover",
        _cover_args(rect={"x": 10, "y": 100, "w": 80, "h": 20}, text="A"),
    )["elId"]
    b = rpc_methods.dispatch(
        session,
        "addCover",
        _cover_args(rect={"x": 10, "y": 130, "w": 80, "h": 20}, text="B"),
    )["elId"]
    rpc_methods.dispatch(session, "applyDelete", _cover_args(elIds=[b]))
    covers = rpc_methods.dispatch(session, "coverList", _cover_args())["covers"]
    assert covers == [
        {
            "elId": a,
            "rect": {"x": 10.0, "y": 100.0, "w": 80.0, "h": 20.0},
            "text": "A",
            "coverBox": True,
        }
    ]


def test_update_cover_rect_and_text_are_undoable(session):
    el_id = rpc_methods.dispatch(
        session,
        "addCover",
        _cover_args(rect={"x": 10, "y": 100, "w": 80, "h": 20}, text="A"),
    )["elId"]
    el = next(e for e in session.docs[0].pages[0].elements if e.id == el_id)
    rpc_methods.dispatch(
        session,
        "updateCover",
        _cover_args(elId=el_id, rect={"x": 20, "y": 110, "w": 60, "h": 30}),
    )
    assert el.bbox == Rect(20, 110, 60, 30)
    assert (el.origin_x, el.origin_y) == (20, 140)
    assert el.font_size == pytest.approx(21.0)
    assert el.text == "A"
    rpc_methods.dispatch(session, "updateCover", _cover_args(elId=el_id, text="B"))
    assert el.text == "B" and el.original_text == "B"
    assert el.dict_match == DictMatch(source="", target="B")
    assert el.bbox == Rect(20, 110, 60, 30)
    rpc_methods.dispatch(session, "undo", {})
    assert el.text == "A" and el.dict_match.target == "A"
    rpc_methods.dispatch(session, "undo", {})
    assert el.bbox == Rect(10, 100, 80, 20) and el.font_size == pytest.approx(14.0)
    assert (el.origin_x, el.origin_y) == (10, 120)


def test_update_cover_rejects_non_cover_and_empty_update(session):
    pg = session.docs[0].pages[0]
    body = next(
        e for e in pg.elements if isinstance(e, TextElement) and e.text == "A-1042"
    )
    with pytest.raises(ValueError):
        rpc_methods.dispatch(
            session, "updateCover", _cover_args(elId=body.id, text="x")
        )
    el_id = rpc_methods.dispatch(
        session,
        "addCover",
        _cover_args(rect={"x": 10, "y": 100, "w": 80, "h": 20}, text="A"),
    )["elId"]
    with pytest.raises(ValueError):
        rpc_methods.dispatch(session, "updateCover", _cover_args(elId=el_id))
    with pytest.raises(ValueError):
        rpc_methods.dispatch(
            session,
            "updateCover",
            _cover_args(elId=el_id, rect={"x": -1, "y": 0, "w": 10, "h": 10}),
        )


def test_update_cover_rejects_a_deleted_cover(session):
    """削除した上書きは `updateCover` の対象にならない (Undo でオーバーレイが古い id を
    握ったまま操作しても、消えた要素を書き換えない)。"""
    el_id = rpc_methods.dispatch(
        session,
        "addCover",
        _cover_args(rect={"x": 10, "y": 100, "w": 80, "h": 20}, text="A"),
    )["elId"]
    rpc_methods.dispatch(session, "applyDelete", _cover_args(elIds=[el_id]))
    with pytest.raises(ValueError):
        rpc_methods.dispatch(session, "updateCover", _cover_args(elId=el_id, text="B"))


def test_manual_cover_is_not_a_dictionary_change(session):
    el_id = rpc_methods.dispatch(
        session,
        "addCover",
        _cover_args(rect={"x": 10, "y": 100, "w": 80, "h": 20}, text="A"),
    )["elId"]
    changes = rpc_methods.dispatch(session, "planPage", _cover_args())["changes"]
    assert all(c["elId"] != el_id for c in changes)
    rpc_methods.dispatch(session, "applyDelete", _cover_args(elIds=[el_id]))
    removed = rpc_methods.dispatch(session, "removedList", _cover_args())["removed"]
    assert {"elId": el_id, "kind": "text", "label": "文字追加「A」"} in removed


def test_placing_cover_does_not_count_as_a_dictionary_match(session):
    """上書きを置いただけでは手順 2 の件数に乗らない (`_page_match_counts`
    は `manual_cover` を辞書置換として数えない)。"""
    hdr = session.page(0, 0).elements[0]
    hdr.dict_match = None  # 既存の辞書置換を消し、上書きだけが残る状態にする
    rpc_methods.dispatch(
        session,
        "addCover",
        _cover_args(rect={"x": 10, "y": 100, "w": 80, "h": 20}, text="A"),
    )
    assert rpc_methods.dispatch(session, "state", {})["matches2"] == [[0, 0]]


def test_dict_reapply_does_not_rewrite_a_matching_manual_cover(session):
    """辞書の source が上書きの語と同じでも、再適用は上書きを書き換えない
    (`plan_replacements` が `manual_cover` を候補から除外する)。"""
    el_id = rpc_methods.dispatch(
        session,
        "addCover",
        _cover_args(rect={"x": 10, "y": 100, "w": 80, "h": 20}, text="A"),
    )["elId"]
    rpc_methods.dispatch(session, "dictAdd", {"source": "A", "target": "B"})
    rpc_methods.dispatch(session, "reapplyDictPage", _cover_args())
    el = next(e for e in session.docs[0].pages[0].elements if e.id == el_id)
    assert el.text == "A" and el.dict_match == DictMatch(source="", target="A")


def test_rect_arg_errors_are_japanese():
    pg = Page(index=0, width_pt=100, height_pt=100)
    with pytest.raises(ValueError) as ei:
        rpc_methods._parse_rect_arg({"rect": "x"}, "rect", pg)
    assert not re.search("must", str(ei.value))
    assert "範囲" in str(ei.value)


@pytest.mark.parametrize("raw", ["abc", [1], {}])
def test_border_width_non_numeric_is_japanese(raw):
    with pytest.raises(ValueError) as ei:
        rpc_methods._border_width({"width": raw})
    assert "枠線の太さ" in str(ei.value)


def test_int_arg_error_is_japanese():
    with pytest.raises(ValueError) as ei:
        rpc_methods._int_arg("abc")
    assert "invalid literal" not in str(ei.value) and "数値" in str(ei.value)


def test_dict_add_normalizes_target_newlines(session):
    res = rpc_methods.dispatch(
        session, "dictAdd", {"source": "X", "target": "\r\n売上\r\n\r\n\r\n総利益\n"}
    )
    assert [e["target"] for e in res["entries"]] == ["売上\n\n総利益"]


def test_cover_text_normalizes_newlines(session):
    res = rpc_methods.dispatch(
        session,
        "addCover",
        _cover_args(rect={"x": 10, "y": 100, "w": 80, "h": 20}, text="A\r\nB"),
    )
    pg = session.docs[0].pages[0]
    el = next(e for e in pg.elements if e.id == res["elId"])
    assert el.text == "A\nB"


def test_reapply_records_wrap_line_info_through_apply_plans(tmp_path):
    """画面からの一括適用 (`_apply_plans`) でも折返しの行情報 3 つが要素に届く。"""
    s, top, _bottom = _wrapped_pair_session(tmp_path)
    rpc_methods.dispatch(
        s, "dictAdd", {"source": "商品名称", "target": "Product", "joined": True}
    )
    r = rpc_methods.dispatch(s, "reapplyDictPage", {"fileIndex": 0, "pageInFile": 0})
    assert r["count"] == 1
    assert (top.line_pitch, top.wrap_first_baseline, top.wrap_line_count) == (12, 40, 2)


def test_plan_page_warning_kind_for_applied_and_pending(tmp_path):
    """3 行に折れる置換語は、未適用でも置換済みでも高さ超過の警告になる。"""
    s, _top, _bottom = _wrapped_pair_session(tmp_path)
    rpc_methods.dispatch(
        s, "dictAdd", {"source": "商品名称", "target": "A\nB\nC", "joined": True}
    )
    args = {"fileIndex": 0, "pageInFile": 0}
    pending = rpc_methods.dispatch(s, "planPage", args)["changes"]
    assert [(c["state"], c["warning"]) for c in pending] == [
        ("pending", "height_overflow")
    ]

    rpc_methods.dispatch(s, "reapplyDictPage", args)
    applied = rpc_methods.dispatch(s, "planPage", args)["changes"]
    assert [(c["state"], c["warning"]) for c in applied] == [
        ("applied", "height_overflow")
    ]


def test_plan_page_same_line_count_has_no_height_warning(tmp_path):
    """2 行の折返しを 2 行で置換: 行間 14.4・合成枠 26.4 でも、未適用・置換済みとも警告なし。"""
    page = Page(index=0, width_pt=200.0, height_pt=300.0)
    top = TextElement(
        bbox=Rect(50, 28, 20, 12), text="商品", font_size=12, origin_x=50, origin_y=40
    )
    bottom = TextElement(
        bbox=Rect(50, 42.4, 20, 12),
        text="名称",
        font_size=12,
        origin_x=50,
        origin_y=54.4,
    )
    page.elements = [top, bottom]
    s = WebSession(DictionaryStore(tmp_path / "d.json"), FakeUndo())
    s.docs = [Document(source_path="表.pdf", pages=[page])]
    rpc_methods.dispatch(
        s, "dictAdd", {"source": "商品名称", "target": "AAA\nBBB", "joined": True}
    )
    args = {"fileIndex": 0, "pageInFile": 0}
    assert rpc_methods.dispatch(s, "planPage", args)["changes"][0]["warning"] is None
    rpc_methods.dispatch(s, "reapplyDictPage", args)
    changes = rpc_methods.dispatch(s, "planPage", args)["changes"]
    assert [(c["state"], c["warning"]) for c in changes] == [("applied", None)]


def test_plan_page_single_line_word_with_newline_warns_height(tmp_path):
    page = Page(index=0, width_pt=200.0, height_pt=300.0)
    page.elements = [
        TextElement(
            bbox=Rect(50, 28, 60, 12),
            text="Qty",
            font_size=12,
            origin_x=50,
            origin_y=40,
        )
    ]
    s = WebSession(DictionaryStore(tmp_path / "d.json"), FakeUndo())
    s.docs = [Document(source_path="表.pdf", pages=[page])]
    rpc_methods.dispatch(s, "dictAdd", {"source": "Qty", "target": "A\nB"})
    args = {"fileIndex": 0, "pageInFile": 0}
    assert (
        rpc_methods.dispatch(s, "planPage", args)["changes"][0]["warning"]
        == "height_overflow"
    )
    rpc_methods.dispatch(s, "reapplyDictPage", args)
    changes = rpc_methods.dispatch(s, "planPage", args)["changes"]
    assert [(c["state"], c["warning"]) for c in changes] == [
        ("applied", "height_overflow")
    ]


def test_cover_font_size_fits_single_line_unchanged():
    size = rpc_methods._cover_font_size(Rect(10, 100, 80, 20), "置換語")
    assert size == pytest.approx(14.0)


def test_cover_font_size_halves_for_two_lines():
    size = rpc_methods._cover_font_size(Rect(10, 100, 80, 20), "あいうえおかき")
    assert size == pytest.approx(7.0)


def test_cover_font_size_floor_4pt():
    assert rpc_methods._cover_font_size(Rect(10, 100, 80, 20), "あ" * 200) == 4.0


def test_cover_font_size_explicit_newlines_set_min_lines():
    size = rpc_methods._cover_font_size(Rect(10, 100, 80, 20), "上\n下")
    assert size == pytest.approx(7.0)


def test_update_cover_text_only_recomputes_font_size(session):
    el_id = rpc_methods.dispatch(
        session,
        "addCover",
        _cover_args(rect={"x": 10, "y": 100, "w": 80, "h": 20}, text="A"),
    )["elId"]
    el = next(e for e in session.docs[0].pages[0].elements if e.id == el_id)
    assert el.font_size == pytest.approx(14.0)
    rpc_methods.dispatch(
        session, "updateCover", _cover_args(elId=el_id, text="あいうえおかき")
    )
    assert el.font_size == pytest.approx(7.0)
    rpc_methods.dispatch(session, "undo", {})
    assert el.text == "A" and el.font_size == pytest.approx(14.0)


def _cover_by_id(session, el_id):
    return next(e for e in session.docs[0].pages[0].elements if e.id == el_id)


def _add_vertical_label(session):
    session.docs[0].pages[0].elements.append(
        TextElement(
            bbox=Rect(100, 100, 16, 100), text="縦ラベル", font_size=12, rotation=270
        )
    )


def test_add_cover_inherits_rotation(session):
    _add_vertical_label(session)
    res = rpc_methods.dispatch(
        session,
        "addCover",
        _cover_args(rect={"x": 98, "y": 98, "w": 20, "h": 104}, text="置換"),
    )
    el = _cover_by_id(session, res["elId"])
    assert el.rotation == 270
    assert el.font_size == pytest.approx(min(200.0, max(4.0, 20 * 0.7)))
    # 270 は下から上へ読むので、ベースラインの始点は矩形の右下
    assert (el.origin_x, el.origin_y) == pytest.approx((118, 202))


def test_add_cover_without_text_below_is_horizontal(session):
    res = rpc_methods.dispatch(
        session,
        "addCover",
        _cover_args(rect={"x": 150, "y": 150, "w": 20, "h": 104}, text="置換"),
    )
    assert _cover_by_id(session, res["elId"]).rotation == 0


def test_update_cover_keeps_rotation(session):
    """270 の上書きの矩形を変えても rotation は 270 のまま、文字サイズは新しい幅から。"""
    _add_vertical_label(session)
    el_id = rpc_methods.dispatch(
        session,
        "addCover",
        _cover_args(rect={"x": 98, "y": 98, "w": 20, "h": 104}, text="置換"),
    )["elId"]
    el = _cover_by_id(session, el_id)
    old = (el.bbox, (el.origin_x, el.origin_y), el.font_size)
    rpc_methods.dispatch(
        session,
        "updateCover",
        _cover_args(elId=el_id, rect={"x": 98, "y": 98, "w": 30, "h": 104}),
    )
    assert el.rotation == 270
    assert el.font_size == pytest.approx(30 * 0.7)
    assert (el.origin_x, el.origin_y) == pytest.approx((128, 202))
    rpc_methods.dispatch(session, "undo", {})
    assert (el.bbox, (el.origin_x, el.origin_y), el.font_size) == old


# ---- 範囲選択と移動 ----


def _args(**extra):
    return {"fileIndex": 0, "pageInFile": 0, **extra}


def test_select_region_only_fully_inside(session):
    """範囲に完全に入る文字だけを返し、範囲をかすめる長い罫線は含めない。"""
    body = session.page(0, 0).elements[1]  # bbox(10,40,60,12)
    r = rpc_methods.dispatch(
        session, "selectRegion", _args(rect={"x": 0, "y": 25, "w": 100, "h": 40})
    )
    assert r["elIds"] == [body.id]
    assert r["bbox"] == {"x": 10, "y": 40, "w": 60, "h": 12}
    empty = rpc_methods.dispatch(
        session, "selectRegion", _args(rect={"x": 150, "y": 150, "w": 5, "h": 5})
    )
    assert empty == {"elIds": [], "bbox": None, "reflow": False}


def test_select_region_adds_drawn_ids(session):
    """画面で範囲に入って見えた要素 (`drawnIds`) は、箱が範囲に入らなくても選ぶ。"""
    pg = session.page(0, 0)
    body = pg.elements[1]  # bbox(10,40,60,12)
    inside = {"x": 30, "y": 42, "w": 20, "h": 8}
    r = rpc_methods.dispatch(
        session, "selectRegion", _args(rect=inside, drawnIds=[body.id, 999999])
    )
    assert r["elIds"] == [body.id] and r["reflow"] is False
    assert r["bbox"] == {"x": 10, "y": 40, "w": 60, "h": 12}
    body.deleted = True
    r = rpc_methods.dispatch(
        session, "selectRegion", _args(rect=inside, drawnIds=[body.id])
    )
    assert r == {"elIds": [], "bbox": None, "reflow": False}


@pytest.mark.parametrize("bad", ["12", 3, ["a"], [None]])
def test_select_region_rejects_bad_drawn_ids(session, bad):
    rect = {"x": 30, "y": 42, "w": 20, "h": 8}
    with pytest.raises(ValueError):
        rpc_methods.dispatch(session, "selectRegion", _args(rect=rect, drawnIds=bad))


def test_move_elements_clamps_to_page(session):
    body = session.page(0, 0).elements[1]
    r = rpc_methods.dispatch(
        session, "moveElements", _args(elIds=[body.id], dx=10000, dy=0)
    )
    assert r["dx"] == 200 - 70
    assert body.bbox.x + body.bbox.w == 200
    # 動かせる量が 0 なら何も積まない
    r2 = rpc_methods.dispatch(
        session, "moveElements", _args(elIds=[body.id], dx=5, dy=0)
    )
    assert r2 == {"dx": 0, "dy": 0}
    rpc_methods.dispatch(session, "undo", {})
    assert body.bbox.x == 10


def _add_page(session, el):
    pg = Page(index=1, width_pt=200.0, height_pt=300.0)
    pg.elements = [el]
    session.docs[0].pages.append(pg)


def test_move_elements_blocked_on_ocr_page(session):
    ocr = TextElement(bbox=Rect(10, 10, 40, 12), text="OCR", invisible=True)
    _add_page(session, ocr)
    with pytest.raises(ValueError, match="スキャンした画像"):
        rpc_methods.dispatch(
            session,
            "moveElements",
            {"fileIndex": 0, "pageInFile": 1, "elIds": [ocr.id], "dx": 1, "dy": 1},
        )


def test_move_elements_rejects_other_page_ids(session):
    other = TextElement(bbox=Rect(10, 10, 40, 12), text="他")
    _add_page(session, other)
    with pytest.raises(ValueError, match="対象の要素が見つかりません"):
        rpc_methods.dispatch(
            session, "moveElements", _args(elIds=[other.id], dx=1, dy=1)
        )


def test_move_elements_rejects_non_numbers(session):
    body = session.page(0, 0).elements[1]
    for bad in ("x", None, float("nan"), True):
        with pytest.raises(ValueError, match="移動量"):
            rpc_methods.dispatch(
                session, "moveElements", _args(elIds=[body.id], dx=bad, dy=0)
            )


def test_state_reports_move_blocked(session):
    _add_page(
        session, TextElement(bbox=Rect(10, 10, 40, 12), text="OCR", invisible=True)
    )
    assert rpc_methods.dispatch(session, "state", {})["moveBlocked"] == [False, True]


def test_move_elements_is_undoable(session):
    body = session.page(0, 0).elements[1]
    rpc_methods.dispatch(session, "moveElements", _args(elIds=[body.id], dx=20, dy=30))
    assert (body.bbox.x, body.bbox.y, body.origin_x, body.origin_y) == (30, 70, 30, 80)
    rpc_methods.dispatch(session, "undo", {})
    assert (body.bbox.x, body.bbox.y, body.origin_x, body.origin_y) == (10, 40, 10, 50)


def test_move_after_wrap_replace_then_undo_restores_all(tmp_path):
    """折返し置換 -> 移動 -> undo で、要素・dict_revert・畳んだ後続行の座標が元に戻る。"""
    s, top, bottom = _wrapped_pair_session(tmp_path)
    rpc_methods.dispatch(
        s, "dictAdd", {"source": "商品名称", "target": "Product", "joined": True}
    )
    rpc_methods.dispatch(s, "reapplyDictPage", {"fileIndex": 0, "pageInFile": 0})
    assert bottom.deleted and top.dict_revert is not None
    info = top.dict_revert

    def snap():
        return (
            top.bbox,
            top.origin_y,
            info.bbox,
            info.origin_y,
            bottom.bbox,
            bottom.origin_y,
        )

    before = snap()
    r = rpc_methods.dispatch(s, "moveElements", _args(elIds=[top.id], dx=7, dy=11))
    assert r == {"dx": 7, "dy": 11}
    assert info.origin_y == before[3] + 11 and bottom.origin_y == before[5] + 11
    rpc_methods.dispatch(s, "undo", {})
    assert snap() == before


def test_dict_add_strips_surrounding_whitespace(session):
    for i, tgt in enumerate(("売上　", "売上 \n", " 　売上")):
        rpc_methods.dispatch(session, "dictAdd", {"source": f"S{i}", "target": tgt})
    res = rpc_methods.dispatch(session, "dictAdd", {"source": "S9", "target": "x"})
    assert [e["target"] for e in res["entries"] if e["source"] != "S9"] == ["売上"] * 3


def test_cover_text_cut_leaves_no_trailing_newline(session):
    res = rpc_methods.dispatch(
        session,
        "addCover",
        _cover_args(rect={"x": 10, "y": 100, "w": 80, "h": 20}, text="A\n" + "x" * 199),
    )
    pg = session.docs[0].pages[0]
    el = next(e for e in pg.elements if e.id == res["elId"])
    assert el.text == "A\n" + "x" * 198
    assert not el.text.endswith("\n")
    long_text = "A" * 199 + "\n" + "x" * 5
    res = rpc_methods.dispatch(
        session,
        "addCover",
        _cover_args(rect={"x": 10, "y": 130, "w": 80, "h": 20}, text=long_text),
    )
    el = next(e for e in pg.elements if e.id == res["elId"])
    assert el.text == "A" * 199


def test_el_ids_string_is_rejected(session):
    body = session.page(0, 0).elements[1]
    for method, extra in (("moveElements", {"dx": 1, "dy": 1}), ("applyDelete", {})):
        with pytest.raises(ValueError, match="elIds"):
            rpc_methods.dispatch(session, method, _args(elIds=str(body.id), **extra))


# ---- 切り取り・コピー・貼り付け ----


def _two_pages(session, width=200.0, height=300.0):
    """2 ページ目に空のページ (指定の大きさ) を足し、(1 ページ目の本文, 2 ページ目) を返す。"""
    pg = Page(index=1, width_pt=width, height_pt=height)
    session.docs[0].pages.append(pg)
    return session.page(0, 0).elements[1], pg


def _p(page_in_file=0, **extra):
    return {"fileIndex": 0, "pageInFile": page_in_file, **extra}


def test_cut_paste_moves_to_other_page_and_clears(session):
    body, pg2 = _two_pages(session)
    rpc_methods.dispatch(session, "cutElements", _p(elIds=[body.id]))
    assert rpc_methods.dispatch(session, "state", {})["clipboard"] == {
        "kind": "cut",
        "fileIndex": 0,
        "pageInFile": 0,
        "elIds": [body.id],
    }
    r = rpc_methods.dispatch(session, "pasteElements", _p(1))
    assert r == {
        "elIds": [body.id],
        "cleared": True,
        "bbox": {"x": 10, "y": 40, "w": 60, "h": 12},
        "reflow": False,
    }
    assert body not in session.page(0, 0).elements and body in pg2.elements
    assert rpc_methods.dispatch(session, "state", {})["clipboard"] is None
    u = rpc_methods.dispatch(session, "undo", {})
    assert u["pages"] == [
        {"fileIndex": 0, "pageInFile": 0},
        {"fileIndex": 0, "pageInFile": 1},
    ]
    assert body in session.page(0, 0).elements and body not in pg2.elements
    assert session.clipboard is None


def test_cut_paste_same_page_is_noop_and_clears(session):
    body = session.page(0, 0).elements[1]
    rpc_methods.dispatch(session, "cutElements", _p(elIds=[body.id]))
    r = rpc_methods.dispatch(session, "pasteElements", _p())
    assert r == {"elIds": [], "cleared": True}
    assert not session.undo.canUndo()
    assert session.clipboard is None


def _bbox(el):
    return (el.bbox.x, el.bbox.y)


def test_copy_paste_same_page_offsets_10pt(session):
    body = session.page(0, 0).elements[1]
    rpc_methods.dispatch(session, "copyElements", _p(elIds=[body.id]))
    for _ in range(2):
        r = rpc_methods.dispatch(session, "pasteElements", _p())
        assert r["cleared"] is False and len(r["elIds"]) == 1
        clone = next(e for e in session.page(0, 0).elements if e.id == r["elIds"][0])
        assert clone is not body and _bbox(clone) == (20, 50)
    assert rpc_methods.dispatch(session, "state", {})["clipboard"]["kind"] == "copy"


def test_copy_paste_other_page_same_coords(session):
    body, pg2 = _two_pages(session)
    rpc_methods.dispatch(session, "copyElements", _p(elIds=[body.id]))
    r = rpc_methods.dispatch(session, "pasteElements", _p(1))
    clone = next(e for e in pg2.elements if e.id == r["elIds"][0])
    assert _bbox(clone) == _bbox(body) and body in session.page(0, 0).elements


def test_copy_paste_other_page_fits_smaller_page(session):
    body, pg2 = _two_pages(session, width=65.0, height=300.0)
    rpc_methods.dispatch(session, "copyElements", _p(elIds=[body.id]))
    r = rpc_methods.dispatch(session, "pasteElements", _p(1))
    clone = next(e for e in pg2.elements if e.id == r["elIds"][0])
    assert clone.bbox.x + clone.bbox.w <= 65.0 and clone.bbox.x == 5


def test_copy_snapshot_ignores_later_edits(session):
    body, pg2 = _two_pages(session)
    rpc_methods.dispatch(session, "copyElements", _p(elIds=[body.id]))
    rpc_methods.dispatch(session, "moveElements", _p(elIds=[body.id], dx=30, dy=30))
    r = rpc_methods.dispatch(session, "pasteElements", _p(1))
    clone = next(e for e in pg2.elements if e.id == r["elIds"][0])
    assert _bbox(clone) == (10, 40)


def test_paste_rejects(session, monkeypatch):
    from engine import pdf_engine

    body, pg2 = _two_pages(session)
    with pytest.raises(ValueError, match="貼り付けるものがありません。"):
        rpc_methods.dispatch(session, "pasteElements", _p(1))

    rpc_methods.dispatch(session, "copyElements", _p(elIds=[body.id]))
    # スキャンしたページへ
    pg2.is_scanned = True
    with pytest.raises(
        ValueError, match="スキャンした画像のページには貼り付けられません。"
    ):
        rpc_methods.dispatch(session, "pasteElements", _p(1))
    pg2.is_scanned = False
    # ページ上限
    monkeypatch.setattr(pdf_engine, "MAX_PAGE_ELEMENTS", 0)
    with pytest.raises(
        ValueError, match="このページの要素数が上限を超えるため、貼り付けられません。"
    ):
        rpc_methods.dispatch(session, "pasteElements", _p(1))
    monkeypatch.undo()
    # 全体の上限
    session.element_budget.remaining = 0
    with pytest.raises(
        ValueError, match="このページの要素数が上限を超えるため、貼り付けられません。"
    ):
        rpc_methods.dispatch(session, "pasteElements", _p(1))
    assert pg2.elements == []
    # 別の PDF へ
    other = _make_doc("図面.pdf")
    other.file_id = 5
    session.docs.append(other)
    with pytest.raises(ValueError, match="別の PDF へは貼り付けられません。"):
        rpc_methods.dispatch(
            session, "pasteElements", {"fileIndex": 1, "pageInFile": 0}
        )


def test_paste_rejects_cut_page_limit(session, monkeypatch):
    from engine import pdf_engine

    body, pg2 = _two_pages(session)
    rpc_methods.dispatch(session, "cutElements", _p(elIds=[body.id]))
    monkeypatch.setattr(pdf_engine, "MAX_PAGE_ELEMENTS", 0)
    with pytest.raises(ValueError, match="このページの要素数が上限を超えるため"):
        rpc_methods.dispatch(session, "pasteElements", _p(1))


def test_copy_cut_reject_unknown_or_blocked(session):
    with pytest.raises(ValueError, match="対象の要素が見つかりません。"):
        rpc_methods.dispatch(session, "copyElements", _p(elIds=[999999]))
    ocr = TextElement(bbox=Rect(10, 10, 40, 12), text="OCR", invisible=True)
    _add_page(session, ocr)
    with pytest.raises(
        ValueError, match="スキャンした画像のページでは、文字や線を動かせません。"
    ):
        rpc_methods.dispatch(session, "cutElements", _p(1, elIds=[ocr.id]))


def test_paste_rejects_blocked_destination(session):
    body = session.page(0, 0).elements[1]
    _add_page(
        session, TextElement(bbox=Rect(10, 10, 40, 12), text="OCR", invisible=True)
    )
    rpc_methods.dispatch(session, "copyElements", _p(elIds=[body.id]))
    with pytest.raises(
        ValueError, match="スキャンした画像のページには貼り付けられません。"
    ):
        rpc_methods.dispatch(session, "pasteElements", _p(1))


def test_copy_paste_takes_element_budget(session):
    body, pg2 = _two_pages(session)
    session._taken[0] = [0, 0]
    before = session.element_budget.remaining
    rpc_methods.dispatch(session, "copyElements", _p(elIds=[body.id]))
    rpc_methods.dispatch(session, "pasteElements", _p(1))
    assert session.element_budget.remaining == before - 1
    assert session._taken[0][0] == 1
    rpc_methods.dispatch(session, "removeFile", {"fileIndex": 0})
    assert session.element_budget.remaining == before


def test_cut_partially_deleted_pastes_rest(session):
    body, pg2 = _two_pages(session)
    hdr = session.page(0, 0).elements[0]
    rpc_methods.dispatch(session, "cutElements", _p(elIds=[body.id, hdr.id]))
    rpc_methods.dispatch(
        session, "deleteRegion", _p(rect={"x": 0, "y": 35, "w": 100, "h": 30})
    )
    assert body.deleted
    r = rpc_methods.dispatch(session, "pasteElements", _p(1))
    assert r["elIds"] == [hdr.id] and hdr in pg2.elements and body not in pg2.elements


def test_cut_all_deleted_rejects_and_clears(session):
    body, pg2 = _two_pages(session)
    rpc_methods.dispatch(session, "cutElements", _p(elIds=[body.id]))
    rpc_methods.dispatch(
        session, "deleteRegion", _p(rect={"x": 0, "y": 35, "w": 100, "h": 30})
    )
    with pytest.raises(ValueError, match="対象の要素が見つかりません。"):
        rpc_methods.dispatch(session, "pasteElements", _p(1))
    assert session.clipboard is None


def test_clipboard_follows_file_id_after_remove_file(session):
    session.docs[0].file_id = 1
    other = _make_doc("図面.pdf")
    other.file_id = 2
    session.docs.append(other)
    el = session.page(1, 0).elements[1]
    rpc_methods.dispatch(
        session, "cutElements", {"fileIndex": 1, "pageInFile": 0, "elIds": [el.id]}
    )
    rpc_methods.dispatch(session, "removeFile", {"fileIndex": 0})
    assert rpc_methods.dispatch(session, "state", {})["clipboard"]["fileIndex"] == 0
    rpc_methods.dispatch(session, "removeFile", {"fileIndex": 0})
    assert session.clipboard is None


def test_plan_page_copied_replacement_not_revertable(tmp_path):
    s, top, bottom = _wrapped_pair_session(tmp_path)
    rpc_methods.dispatch(
        s, "dictAdd", {"source": "商品名称", "target": "Product", "joined": True}
    )
    rpc_methods.dispatch(s, "reapplyDictPage", _p())
    rpc_methods.dispatch(s, "copyElements", _p(elIds=[top.id]))
    r = rpc_methods.dispatch(s, "pasteElements", _p())
    rows = rpc_methods.dispatch(s, "planPage", _p())["changes"]
    by_id = {row["elId"]: row for row in rows}
    assert by_id[top.id]["revertable"] is True
    row = by_id[r["elIds"][0]]
    assert row["state"] == "applied" and row["revertable"] is False
    clone = next(e for e in s.page(0, 0).elements if e.id == r["elIds"][0])
    text = clone.text
    rpc_methods.dispatch(s, "reapplyDictPage", _p())
    assert clone.text == text


def test_paste_result_exports(session):
    from export.svg_exporter import page_to_svg

    body, pg2 = _two_pages(session)
    body.text = "COPYME-77"
    rpc_methods.dispatch(session, "copyElements", _p(elIds=[body.id]))
    rpc_methods.dispatch(session, "pasteElements", _p(1))
    assert "COPYME-77" in page_to_svg(pg2, annotate=False)


def test_undo_redo_always_return_pages(session):
    assert rpc_methods.dispatch(session, "undo", {}) == {"pages": []}
    assert rpc_methods.dispatch(session, "redo", {}) == {"pages": []}
    body = session.page(0, 0).elements[1]
    rpc_methods.dispatch(session, "moveElements", _p(elIds=[body.id], dx=5, dy=5))
    assert rpc_methods.dispatch(session, "redo", {}) == {"pages": []}
    assert rpc_methods.dispatch(session, "undo", {}) == {
        "pages": [{"fileIndex": 0, "pageInFile": 0}]
    }
    assert rpc_methods.dispatch(session, "redo", {}) == {
        "pages": [{"fileIndex": 0, "pageInFile": 0}]
    }


def test_clear_clipboard(session):
    body = session.page(0, 0).elements[1]
    rpc_methods.dispatch(session, "copyElements", _p(elIds=[body.id]))
    assert rpc_methods.dispatch(session, "clearClipboard", {}) == {}
    assert session.clipboard is None
