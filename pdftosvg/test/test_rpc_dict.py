"""手順 2 の辞書の RPC: 登録・取り込み・候補の一覧・置換と、箇所ごとの「戻す」。"""

from __future__ import annotations

import pytest
from model.document import Document, Page
from model.elements import DictMatch, Rect

from .builders import by_id, call, open_session, sample_page, text


def _two_lines(pitch=12.0):
    """折り返した 2 行 (商品 / 名称)。`pitch` は行の間隔。"""
    return [text("商品", 50, 40, w=20), text("名称", 50, 40 + pitch, w=20)]


@pytest.fixture
def s():
    return open_session(sample_page())


@pytest.fixture
def wrapped():
    return open_session(Page(0, 200, 300, elements=_two_lines()))


def _rows(s):
    return {row["elId"]: row for row in call(s, "planPage")["changes"]}


def _wrap_info(el):
    return el.line_pitch, el.wrap_line_count


# ---- 登録と取り込み ----


def test_dict_add_and_list(s):
    call(s, "dictAdd", source="Q'ty", target="数量")
    res = call(s, "dictList")
    assert [e["source"] for e in res["entries"]] == ["Q'ty"]
    # 手で入れた語は、折り返した行をつないで照合する語にしない
    assert res["entries"][0]["joined"] is False
    assert res["suggestJoin"] is False


@pytest.mark.parametrize(
    "target,stored",
    [
        ("\r\n売上\r\n\r\n\r\n総利益\n", "売上\n\n総利益"),
        ("売上　", "売上"),
        ("売上 \n", "売上"),
        (" 　売上", "売上"),
    ],
)
def test_dict_add_tidies_the_target(s, target, stored):
    res = call(s, "dictAdd", source="X", target=target)
    assert [e["target"] for e in res["entries"]] == [stored]


def test_dictionary_goes_through_a_file():
    """保存したファイルを、別の PC (別のセッション) で取り込む。"""
    s1, s2 = open_session(), open_session()
    call(s1, "dictAdd", source="Item No.", target="品番")
    assert call(s1, "dictAdd", source="Q'ty", target="数量")["unsaved"] is True
    out = call(s1, "dictJson")
    assert out["count"] == 2 and out["unsaved"] is False
    args = dict(json=out["json"], mode="replace", name="ファンドA.json")
    res = call(s2, "dictImportJson", **args)
    assert (res["imported"], res["skipped"]) == (2, 0)
    assert (res["name"], res["unsaved"]) == ("ファンドA.json", False)
    assert {e["source"] for e in res["entries"]} == {"Item No.", "Q'ty"}


def test_disabled_word_comes_back_when_added_again():
    page = Page(0, 200, 300, elements=[text("Total", 10, 200)])
    s = open_session(page)
    words = '[{"source": "Total", "target": "合計", "enabled": false}]'
    call(s, "dictImportJson", json=words, mode="replace")
    assert call(s, "reapplyDictPage")["count"] == 0
    [entry] = call(s, "dictAdd", source="Total", target="合計")["entries"]
    assert entry["enabled"] is True
    assert call(s, "reapplyDictPage")["count"] == 1


def test_import_needs_a_mode(s):
    with pytest.raises(ValueError, match="取り込み方"):
        call(s, "dictImportJson", json='[{"source": "A", "target": "B"}]')


def test_dict_suggest_joins_only_when_enabled(wrapped):
    """クリックした行から「元の語」の候補を返す。行をつなぐのは設定が ON のときだけ。"""
    second = wrapped.docs[0].pages[0].elements[1].id
    res = call(wrapped, "dictSuggest", elId=second)
    assert res == {"source": "名称", "joined": False}
    call(wrapped, "setSuggestJoin", value=True)
    res = call(wrapped, "dictSuggest", elId=second)
    assert res == {"source": "商品名称", "joined": True}
    assert call(wrapped, "dictSuggest", elId=999999) == {"source": "", "joined": False}


# ---- 候補の一覧 ----


def test_header_is_shown_before_applying():
    """確認の一覧は適用する前に見るものなので、ヘッダかどうかもその時点で決める。"""
    page = Page(0, 200, 300, elements=[text("Total", 10, 200, weight=700)])
    s = open_session(page)
    call(s, "dictAdd", source="Total", target="合計")
    [row] = call(s, "planPage")["changes"]
    assert (row["state"], row["loc"]) == ("pending", "ヘッダ")


def test_plan_page(s):
    [row] = call(s, "planPage")["changes"]
    assert (row["source"], row["target"], row["loc"]) == ("Item No.", "品番", "ヘッダ")
    assert row["warning"] is None


@pytest.mark.parametrize(
    "els,source,target,warning",
    [
        ([text("Qty", 50, 40, w=40)], "Qty", "品番品番品番", "width_overflow"),
        ([text("Qty", 50, 40, w=60)], "Qty", "A\nB", "height_overflow"),
        (_two_lines(), "商品名称", "A\nB\nC", "height_overflow"),
        (_two_lines(14.4), "商品名称", "AAA\nBBB", None),  # 2 行を 2 行で置き換える
    ],
    ids=["too wide", "one line to two", "two lines to three", "same line count"],
)
def test_overflow_warning_before_and_after_replacing(els, source, target, warning):
    s = open_session(Page(0, 200, 300, elements=els))
    call(s, "dictAdd", source=source, target=target, joined=len(els) > 1)
    for state in ("pending", "applied"):
        rows = call(s, "planPage")["changes"]
        assert [(r["state"], r["warning"]) for r in rows] == [(state, warning)]
        call(s, "reapplyDictPage")


# ---- 置換 ----


def test_reapply_dict_covers_every_file_in_one_undo_step(s):
    s.docs.append(Document(source_path="図面.pdf", pages=[sample_page()]))
    bodies = [d.pages[0].elements[1] for d in s.docs]
    call(s, "dictAdd", source="A-1042", target="ボルト")
    assert call(s, "reapplyDict") == {"count": 2, "warnings": 0}
    assert [e.text for e in bodies] == ["ボルト"] * 2
    call(s, "undo")
    assert [e.text for e in bodies] == ["A-1042"] * 2


def test_reapply_dict_page_scopes_to_one_page(s):
    s.docs.append(Document(source_path="図面.pdf", pages=[sample_page()]))
    call(s, "dictAdd", source="A-1042", target="ボルト")
    assert call(s, "reapplyDictPage", fileIndex=1) == {"count": 1, "warnings": 0}
    assert s.docs[1].pages[0].elements[1].text == "ボルト"
    assert s.docs[0].pages[0].elements[1].text == "A-1042"


def test_reapply_joins_only_joined_entries(wrapped):
    """折り返した行をつないで照合するのは、つないで取り込んだ語 (joined) だけ。"""
    top, bottom = wrapped.docs[0].pages[0].elements
    call(wrapped, "dictAdd", source="商品名称", target="Product")
    assert call(wrapped, "reapplyDictPage")["count"] == 0
    assert top.text == "商品" and not bottom.deleted

    call(wrapped, "dictAdd", source="商品名称", target="Product", joined=True)
    assert call(wrapped, "reapplyDictPage")["count"] == 1
    assert top.text == "Product" and bottom.deleted
    assert _wrap_info(top) == (12, 2)
    call(wrapped, "undo")
    assert top.text == "商品" and not bottom.deleted


def test_apply_dict_match_applies_only_one_element(s):
    other = text("A-1042", 10, 70, w=60)
    s.docs[0].pages[0].elements.append(other)
    body = s.docs[0].pages[0].elements[1]
    call(s, "dictAdd", source="A-1042", target="ボルト")
    assert call(s, "applyDictMatch", elId=other.id)["count"] == 1
    assert (other.text, body.text) == ("ボルト", "A-1042")
    rows = _rows(s)
    assert (rows[body.id]["state"], rows[other.id]["state"]) == ("pending", "applied")
    assert call(s, "applyDictMatch", elId=999999)["count"] == 0


def test_manual_cover_is_not_a_dictionary_match(s):
    """手で追加した文字は、辞書の語と同じでも数えず、一覧に出さず、書き換えない。"""
    rect = {"x": 10, "y": 100, "w": 80, "h": 20}
    el_id = call(s, "addCover", rect=rect, text="A")["elId"]
    assert call(s, "state")["matches2"] == [[1, 0]]  # 見出しの分だけ
    call(s, "dictAdd", source="A", target="B")
    assert call(s, "state")["matches2"] == [[1, 0]]
    assert el_id not in _rows(s)
    call(s, "reapplyDictPage")
    cover = by_id(s, el_id)
    assert cover.text == "A" and cover.dict_match == DictMatch(source="", target="A")


# ---- 箇所ごとの「戻す」 ----


def test_revert_dict_match_keeps_the_row_as_a_candidate(s):
    body = s.docs[0].pages[0].elements[1]
    call(s, "dictAdd", source="A-1042", target="ボルト")
    assert call(s, "state")["matches2"] == [[1, 1]]
    call(s, "reapplyDictPage")
    assert call(s, "state")["matches2"] == [[2, 0]]
    assert [r["state"] for r in _rows(s).values()] == ["applied", "applied"]

    assert call(s, "revertDictMatch", elId=body.id)["reverted"] is True
    assert (body.text, body.dict_match, body.dict_revert) == ("A-1042", None, None)
    row = _rows(s)[body.id]
    assert row["state"] == "pending"
    assert (row["source"], row["target"]) == ("A-1042", "ボルト")
    assert call(s, "state")["matches2"] == [[1, 1]]
    # 置換していない文字には何もしない
    assert call(s, "revertDictMatch", elId=body.id)["reverted"] is False
    # 戻しはその場限りで、次の再適用でまた置換する
    assert call(s, "reapplyDictPage")["count"] == 1 and body.text == "ボルト"


def test_revert_dict_match_brings_the_wrapped_lines_back(wrapped):
    top, bottom = wrapped.docs[0].pages[0].elements
    call(wrapped, "dictAdd", source="商品名称", target="Product", joined=True)
    call(wrapped, "reapplyDictPage")
    call(wrapped, "revertDictMatch", elId=top.id)
    assert top.text == "商品" and not bottom.deleted
    assert (top.bbox, top.origin_y) == (Rect(50, 28, 20, 12), 40)
    assert top.wrap_align is None and _wrap_info(top) == (None, None)


def test_copied_replacement_is_not_revertable(wrapped):
    top = wrapped.docs[0].pages[0].elements[0]
    call(wrapped, "dictAdd", source="商品名称", target="Product", joined=True)
    call(wrapped, "reapplyDictPage")
    call(wrapped, "copyElements", elIds=[top.id])
    [clone_id] = call(wrapped, "pasteElements")["elIds"]
    rows = _rows(wrapped)
    assert rows[top.id]["revertable"] is True
    assert rows[clone_id]["state"] == "applied"
    assert rows[clone_id]["revertable"] is False
    call(wrapped, "reapplyDictPage")
    assert by_id(wrapped, clone_id).text == "Product"
