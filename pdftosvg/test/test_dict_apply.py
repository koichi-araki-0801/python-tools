"""辞書の当て方 (`dictionary/apply.py`): 折り返した行の束ね・置換案・見出しの推定。

折り返した行をつないで照合するのは、つないだ語として登録した項目 (`joined=True`) だけ。
単独行で登録した語が、偶然つないだ形と一致しても 2 行を畳まない。
"""

import pytest
from dictionary import apply as dict_apply
from dictionary.store import DictionaryStore
from model.document import Page
from model.elements import DictMatch, Rect, TextElement

from .builders import apply_dict, text


def _page(*elements) -> Page:
    return Page(0, 300.0, 200.0, elements=list(elements))


def _line(s, y, x=50, w=20, **kw) -> TextElement:
    """1 行の文字。`y` はベースライン。"""
    return text(s, x, y, w=w, **kw)


@pytest.fixture
def store(tmp_path):
    return DictionaryStore(tmp_path / "d.json")


# ---- 折り返した行をつないで置換する ----


@pytest.mark.parametrize(
    "lines, source, align, box",
    [
        # 和文は区切り無し、欧文は空白でつなぐ
        ([("商品", 50, 20), ("名称", 50, 20)], "商品名称", "left", (50, 20)),
        ([("Product", 50, 20), ("Name", 50, 20)], "Product Name", "left", (50, 20)),
        # 揃っている辺から、元の行揃えを決める
        ([("Grand", 40, 40), ("Total", 50, 20)], "Grand Total", "center", (40, 40)),
        ([("Grand", 40, 40), ("Total", 60, 20)], "Grand Total", "right", (40, 40)),
    ],
)
@pytest.mark.parametrize("y", [40, 120], ids=["見出し", "本文"])
def test_joined_lines_become_one_word(store, lines, source, align, box, y):
    top, bottom = (_line(s, y + 12 * i, x=x, w=w) for i, (s, x, w) in enumerate(lines))
    store.add(source, "置換語", joined=True)
    assert apply_dict(_page(top, bottom), store) == 1
    assert (top.text, top.dict_match.source) == ("置換語", source)
    assert bottom.deleted is True
    # 箱は 2 行の全体。縦は最後の行のベースラインに揃える
    assert top.bbox == Rect(box[0], y - 12, box[1], 24)
    assert (top.origin_y, top.wrap_align) == (y + 12, align)
    first_and_pitch = (top.wrap_first_baseline, top.line_pitch, top.wrap_line_count)
    assert first_and_pitch == (y, 12, 2)


def test_single_line_word_is_replaced(store):
    word = _line("Qty", 40)
    store.add("Qty", "数量")
    assert apply_dict(_page(word), store) == 1
    assert (word.text, word.wrap_align, word.line_pitch) == ("数量", None, None)
    assert (word.wrap_first_baseline, word.wrap_line_count) == (None, None)


_COVER = dict(
    invisible=True, manual_cover=True, dict_match=DictMatch(source="", target="名称")
)


@pytest.mark.parametrize(
    "y, kw, joined",
    [
        (52, {}, False),  # 単独行として登録した語
        (40 + 12 * 1.6, {}, True),  # 行間が広い
        (52, _COVER, True),  # 利用者が置いた文字は巻き込まない
    ],
)
def test_lines_are_not_joined(store, y, kw, joined):
    top, bottom = _line("商品", 40), _line("名称", y, **kw)
    store.add("商品名称", "Product", joined=joined)
    assert apply_dict(_page(top, bottom), store) == 0
    assert (top.text, bottom.text) == ("商品", "名称")
    assert not top.deleted and not bottom.deleted


@pytest.mark.parametrize(
    "lines, clicked, join, expected",
    [
        ([("商品", 40), ("名称", 52)], 0, True, ("商品名称", True)),
        ([("商品", 40), ("名称", 52)], 1, True, ("商品名称", True)),  # どの行でも同じ
        ([("Product", 40), ("Name", 52)], 0, True, ("Product Name", True)),
        ([("商品", 40), ("名称", 52)], 0, False, ("商品", False)),
        ([("商品", 40), ("名称", 52)], 1, False, ("名称", False)),
        ([("商品", 40), ("名称", 59.2)], 0, True, ("商品", False)),  # 行間が広い
        ([("Qty", 40)], 0, True, ("Qty", False)),
    ],
)
def test_joined_candidate(lines, clicked, join, expected):
    els = [_line(s, y) for s, y in lines]
    got = dict_apply.joined_candidate(_page(*els), els[clicked], join_wrapped=join)
    assert got == expected


def test_rotated_word_is_measured_in_the_unrotated_box(store):
    # 縦長の箱の幅 16.5 には収まらないが、回転前の箱の幅 98.7 には収まる
    label = text("Hello World 12345", 113, 700, rotation=90)
    label.bbox = Rect(100, 601.3, 16.5, 98.7)
    store.add("Hello World 12345", "置換語")
    (plan,) = dict_apply.plan_replacements(_page(label), store)
    assert plan.warning is None


def test_rotated_text_is_not_header():
    # 太字・最上段のどちらにも当たる文字。既に付いた印も外す
    label = _line("縦ラベル", 15, rotation=270, weight=700, is_header=True)
    dict_apply.detect_headers(_page(label))
    assert label.is_header is False


# ---- 行の束ね ----


@pytest.mark.parametrize(
    "lines, groups",
    [
        ([(20, {}), (32, {}), (44, {})], [[0, 1, 2]]),
        ([(20, {}), (32, {"stretch_x": 1.5})], [[0], [1]]),  # 横の伸び率が違う
        ([(20, {"rotation": 90}), (32, {"rotation": 90})], [[0], [1]]),
        # 横書き 2 行の間に向きのある文字が挟まっても、横書きはつながる
        ([(34, {}), (27, {"rotation": 90}), (20, {})], [[2, 0], [1]]),
    ],
)
def test_wrap_groups(lines, groups):
    els = [_line(f"行{i}", y, **kw) for i, (y, kw) in enumerate(lines)]
    assert dict_apply._wrap_groups(els) == [[els[i] for i in g] for g in groups]


@pytest.mark.parametrize(
    "step_x, step_y, limit",
    [
        (0, 100.0, 2),  # 縦に離れたら打ち切る
        (0.001, 0, 8),  # 同じ高さに並ぶときは MAX_WRAP_SCAN で諦める
    ],
)
def test_wrap_scan_is_bounded(monkeypatch, step_x, step_y, limit):
    """要素を大量に並べたページでも、1 要素あたりの判定の回数が要素数に比例しない。"""
    monkeypatch.setattr(dict_apply, "MAX_WRAP_SCAN", 8)
    checks = []
    original = dict_apply.is_wrap_follower

    def counting(top, below):
        checks.append(1)
        return original(top, below)

    monkeypatch.setattr(dict_apply, "is_wrap_follower", counting)
    els = [_line(f"t{i}", 12 + i * step_y, x=i * step_x) for i in range(400)]
    assert len(dict_apply._wrap_groups(els)) == 400
    assert len(checks) <= limit * len(els)


def test_rotated_elements_do_not_use_the_scan_limit():
    a, b = _line("上の行", 20), _line("下の行", 34)
    rotated = [
        _line("縦", 27, x=200 + i, w=12, rotation=90)
        for i in range(dict_apply.MAX_WRAP_SCAN)
    ]
    groups = dict_apply._wrap_groups([a, b, *rotated])
    assert groups[0] == [a, b]
    assert len(groups) == 1 + len(rotated)
