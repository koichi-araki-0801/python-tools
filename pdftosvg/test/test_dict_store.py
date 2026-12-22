"""辞書 (`dictionary/store.py`) と、照合の前に文字をそろえる `normalize` の単体テスト。"""

import json

import pytest
from dictionary import store as store_module
from dictionary.normalize import normalize
from dictionary.store import DictionaryStore


@pytest.fixture
def s():
    return DictionaryStore()


def _json(*words, **more):
    """`(元の語, 置換後)` の並びを、辞書ファイルの中身にする。"""
    return json.dumps([{"source": a, "target": b, **more} for a, b in words])


def _words(s):
    return {m.source_raw: m.target for m in s.all()}


@pytest.mark.parametrize(
    "text,key",
    [
        ("ＡＢＣ１２３", "ABC123"),
        ("  売上   高 ", "売上 高"),
        ("Abc", "Abc"),  # 大文字と小文字は区別する
        ("カタカナ", "カタカナ"),
    ],
)
def test_normalize(text, key):
    assert normalize(text) == key


def test_lookup_ignores_fullwidth_and_disabled_words(s):
    s.add("ABC", "エービーシー")
    s.add("Total", "合計", enabled=False)
    assert s.lookup("ＡＢＣ") == "エービーシー"
    assert s.lookup("Total") is None


def test_upsert_rewrites_the_same_word(s):
    s.upsert("商品名称", "Product")
    assert s.lookup_wrap("商品名称") is None  # 手で入れた語は、行をつなぐ照合に使わない
    s.upsert("商品名称", "Goods", joined=True)
    assert s.lookup("商品名称") == s.lookup_wrap("商品名称") == "Goods"
    assert len(s.all()) == 1


@pytest.mark.parametrize("mode", ["replace", "add"])
def test_import_replaces_or_adds(s, mode):
    s.add("Total", "合算")
    s.add("Date", "日付")
    result = s.import_json(_json(("Total", "合計"), ("Qty", "数量")), mode)
    assert (result.imported, result.skipped) == (2, 0)
    want = {"Total": "合計", "Qty": "数量"}
    assert _words(s) == (want if mode == "replace" else {**want, "Date": "日付"})


def test_import_reads_every_field(s):
    text = _json(("商品名称", "A\r\nB"), joined=True)
    s.import_json(text, "replace")
    assert s.lookup_wrap("商品名称") == "A\nB"
    s.import_json(_json(("商品名称", "x"), enabled=False), "add")
    assert s.lookup("商品名称") is None  # 無効にした語は、取り込んでも無効のまま
    s.import_json(_json(("Old", "旧")), "replace")  # `joined` の無い古い形のファイル
    assert s.lookup("Old") == "旧" and s.lookup_wrap("Old") is None


def test_import_skips_broken_items(s):
    items = ["x", {"source": "A", "target": "あ"}, 42, None, {"source": 5}]
    items += [{"source": "B", "target": 9}, {"target": "空"}]
    items += [{"source": "Ａ", "target": "い"}]  # 同じ語。後のほうを残す
    result = s.import_json(json.dumps(items), "replace")
    assert (result.imported, result.skipped) == (1, 6)
    assert _words(s) == {"Ａ": "い"}


@pytest.mark.parametrize("mode", ["replace", "add"])
@pytest.mark.parametrize(
    "text",
    [
        "{ this is not json",
        '{"source": "A"}',  # 一覧でない
        '"abc"',
        "[]",
        '["oops", {"target": "空"}]',  # 使える語が無い
        _json(*((f"w{i}", "x") for i in range(4))),  # 上限 (3 件) を超える
    ],
    ids=["not json", "object", "string", "empty", "nothing usable", "too many"],
)
def test_refused_import_changes_nothing(s, monkeypatch, mode, text):
    monkeypatch.setattr(store_module, "MAX_DICT_ENTRIES", 3)
    s.add("keep", "残す")
    before = s.version
    with pytest.raises(ValueError):
        s.import_json(text, mode)
    assert _words(s) == {"keep": "残す"} and s.version == before


def test_entry_cap_counts_the_result(s, monkeypatch):
    monkeypatch.setattr(store_module, "MAX_DICT_ENTRIES", 2)
    text = _json(("a", "1"), ("b", "2"))
    s.import_json(text, "replace")
    s.import_json(text, "add")  # 同じ語は増えない
    s.import_json(_json(("c", "3"), ("d", "4")), "replace")  # 今の件数は足さない
    with pytest.raises(ValueError, match="上限"):
        s.add("e", "5")
    assert _words(s) == {"c": "3", "d": "4"}


def test_import_rebuilds_the_index_once(s, monkeypatch):
    """1 件ごとに作り直すと、件数の 2 乗の時間がかかる。"""
    rebuilds = []
    rebuild = s._rebuild_index
    monkeypatch.setattr(s, "_rebuild_index", lambda: (rebuilds.append(1), rebuild()))
    s.import_json(_json(*((f"w{i}", "x") for i in range(300))), "replace")
    assert len(rebuilds) == 1 and s.lookup("w299") == "x"


def test_version_changes_with_the_words(s):
    """ページごとの一致数の控えが、版番号で古くなったかを見分ける。"""
    versions = [s.version]
    word = s.add("alpha", "アルファ")
    versions.append(s.version)
    s.delete(word)
    versions.append(s.version)
    s.import_json(_json(("beta", "ベータ")), "add")
    versions.append(s.version)
    assert len(set(versions)) == 4


def test_unsaved_until_saved_or_loaded(s):
    """閉じると消える変更があるか。ファイルと同じ中身と、空の辞書は「未保存」にしない。"""
    assert not s.unsaved
    s.add("A", "あ")
    assert s.unsaved
    s.mark_saved()
    assert not s.unsaved
    s.import_json(_json(("B", "い")), "add")  # どのファイルとも違う組み合わせになる
    assert s.unsaved
    s.import_json(_json(("C", "う")), "replace")
    assert not s.unsaved
    s.upsert("C", "え")
    assert s.unsaved
    for m in s.all():
        s.delete(m.id)
    assert not s.unsaved
    s.import_json(_json(("D", "お")), "add")  # 空の辞書に足すのは、入れ替えと同じ
    assert not s.unsaved


def test_name_follows_the_file_that_was_loaded_first(s):
    s.import_json(_json(("A", "あ")), "replace", "ファンドA.json")
    s.import_json(_json(("B", "い")), "add", "共通.json")
    assert s.name == "ファンドA.json"
    s.import_json(_json(("C", "う")), "replace", "ファンドC.json")
    assert s.name == "ファンドC.json"
    for m in s.all():
        s.delete(m.id)
    assert s.name == ""  # 空にしたら、前のファイルの名前で保存しない
