"""辞書 (元の語 → 置換後)。

メモリの中だけに持ち、起動のたびに空から始める。ファンドごとに辞書を使い分けるので、前の辞書の語が
残って混ざらないようにするためである。ファイルとの受け渡しは画面の「辞書の取込」「辞書の保存」で行い、
形は ``[{"source","target","enabled","joined"}]`` の JSON (``joined`` は折返し連結由来の印。キーが
無ければ False として読む)。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Dict, List, Literal, Optional

from model.text_wrap import normalize_newlines

from .normalize import normalize

# 辞書エントリ数の上限。取り込みは 1 ファイルで数十万件を投げ込めるうえ、エントリ数は
# 以後の全操作 (正規化・索引再構築・全文保存) の係数になるため、入口で頭を押さえる。
# 実運用の辞書は数百〜数千語で、上限は 1 桁以上の余裕がある。
MAX_DICT_ENTRIES = 20_000


@dataclass
class _ImportResult:
    """`import_json` の結果。取り込めた件数と、壊れていて捨てた件数。

    捨てた件数を返すのは「黙って消さない」ため (`docs/pdftosvg/src/設計正典.md`
    のセキュリティ節と同じ作法)。呼び出し側は利用者へ件数を見せること。
    """

    imported: int
    skipped: int


@dataclass
class _Mapping:
    """辞書 1 エントリ。`source_raw` は入力原文、`target` は置換後、`enabled` で適用可否。

    `joined` は「元の語が折返し 2 行の連結取り込み由来か」の記録。一括適用の連結照合
    (`lookup_wrap`) はこのフラグ付きエントリにのみ一致させ、単独行で登録した語が
    偶然連結形と一致して意図せず 2 行を畳む事故を防ぐ。
    """

    id: int
    source_raw: str
    target: str
    enabled: bool = True
    joined: bool = False


class DictionaryStore:
    """辞書の語の一覧と、正規化した語での検索。"""

    def __init__(self) -> None:
        self.name = ""  # 取り込んだファイルの名前 (取り込んでいなければ空)
        self._mappings: List[_Mapping] = []
        self._next_id = 1
        self._index: Dict[str, _Mapping] = {}  # source_norm -> _Mapping (enabled のみ)
        # source_norm -> _Mapping (無効の語も含む)。同じ語が既にあるかを調べる
        self._norm_index: Dict[str, _Mapping] = {}
        # 辞書の版番号 (`_rebuild_index` が進める) と、最後に保存したときの版番号。
        self.version = 0
        self._saved_version = 0

    @property
    def unsaved(self) -> bool:
        """「辞書の保存」をしていない変更があるか (閉じると消えるもの)。空なら無い。"""
        return bool(self._mappings) and self.version != self._saved_version

    def mark_saved(self) -> None:
        self._saved_version = self.version

    @staticmethod
    def _entry_from_json(item: object) -> "tuple[str, str, bool, bool] | None":
        """JSON の 1 要素を `(source, target, enabled, joined)` へ検証する (不正なら None)。

        `source`/`target` は文字列であることまで見る: 数値や null が入ると `normalize()` の `.strip()` が
        後段で落ち、壊れる場所が読み込みから照合へずれるだけで直らないため。
        旧形式 (`joined` キー無し) は非連結として読む (後方互換)。
        """
        if not isinstance(item, dict):
            return None
        src = item.get("source")
        target = item.get("target", "")
        if not isinstance(src, str) or not src.strip():
            return None
        if not isinstance(target, str):
            return None
        return (
            src,
            normalize_newlines(target),
            bool(item.get("enabled", True)),
            bool(item.get("joined", False)),
        )

    def _rebuild_index(self) -> None:
        """検索用の 2 つの索引を作り直す。"""
        self._index = {}
        self._norm_index = {}
        # 中身が変わる操作 (追加・更新・削除・取り込み) はすべてここを通るので、
        # ここで版番号を進める。`web/rpc_common` がページごとの一致数の覚え置きの照合に使う。
        self.version += 1
        for m in self._mappings:
            key = normalize(m.source_raw)
            if m.enabled:
                self._index[key] = m
            self._norm_index[key] = m

    # ── CRUD ──
    def add(
        self, source_raw: str, target: str, enabled: bool = True, joined: bool = False
    ) -> int:
        """新規エントリを追加し採番した `id` を返す。上限超過は `ValueError`。"""
        if len(self._mappings) >= MAX_DICT_ENTRIES:
            raise ValueError(
                f"辞書の登録件数が上限 ({MAX_DICT_ENTRIES} 件) に達しています。"
                "不要な語を削除してください。"
            )
        m = _Mapping(
            id=self._new_id(),
            source_raw=source_raw,
            target=target,
            enabled=enabled,
            joined=joined,
        )
        self._mappings.append(m)
        self._rebuild_index()
        return m.id

    def upsert(self, source_raw: str, target: str, joined: bool = False) -> int:
        """同じ正規化キーがあれば target と joined を更新、無ければ追加。無効だった語は有効にする。"""
        existing = self._norm_index.get(normalize(source_raw))
        if existing is not None:
            existing.target = target
            existing.source_raw = source_raw
            existing.joined = joined
            existing.enabled = True
            self._rebuild_index()
            return existing.id
        return self.add(source_raw, target, joined=joined)

    def delete(self, mid: int) -> None:
        """`id` が `mid` のエントリを削除する。"""
        self._mappings = [m for m in self._mappings if m.id != mid]
        if not self._mappings:
            self.name = ""  # 次に足す語は、前のファイルとは別の辞書になる
        self._rebuild_index()

    def all(self) -> List[_Mapping]:
        """全エントリを `source_raw` 昇順のコピーで返す (内部状態は不変)。"""
        return sorted(
            (
                _Mapping(m.id, m.source_raw, m.target, m.enabled, m.joined)
                for m in self._mappings
            ),
            key=lambda m: m.source_raw,
        )

    def lookup(self, text: str) -> Optional[str]:
        """正規化キー一致で target を返す (enabled のみ)。"""
        m = self._index.get(normalize(text))
        return m.target if m is not None else None

    def lookup_wrap(self, text: str) -> Optional[str]:
        """連結由来 (`joined=True`) エントリに限って target を返す (enabled のみ)。

        折返し 2 行の連結照合専用。単独行として登録した語が偶然連結形と一致しても
        ここでは引かず、意図して連結取り込みした語だけが 2 行畳み込みの対象になる。
        """
        m = self._index.get(normalize(text))
        return m.target if (m is not None and m.joined) else None

    # ── ファイルの取り込み (書き出しは `rpc_methods._rpc_dictJson`) ──
    def import_json(
        self, text: str, mode: Literal["replace", "add"], name: str = ""
    ) -> _ImportResult:
        """JSON の文字列 `text` を取り込み、取り込んだ件数と捨てた件数を返す。

        `mode` は今の語をどうするか。"replace" は全部入れ替え、"add" は足す (同じ語は書き換える)。
        読めないもの・使える語が 1 件も無いもの・上限を超えるものは ``ValueError`` で断る。検査を
        全部済ませてから中身を替えるので、断ったときに今の辞書は変わらない。
        """
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise ValueError(f"辞書ファイルを読み込めません: {exc}") from exc
        if not isinstance(data, list):
            raise ValueError("辞書ファイルではありません。")
        entries = [e for e in map(self._entry_from_json, data) if e is not None]
        if not entries:
            raise ValueError(
                "使える用語が 1 件もありません。辞書ファイルを確かめてください。"
            )

        clean = mode == "replace" or not self._mappings
        merged = {} if clean else {normalize(m.source_raw): m for m in self._mappings}
        for source, target, enabled, joined in entries:
            key = normalize(source)
            old = merged.get(key)
            merged[key] = _Mapping(
                id=old.id if old is not None else self._new_id(),
                source_raw=source.strip(),
                target=target.strip(),
                enabled=enabled,
                joined=joined,
            )
        if len(merged) > MAX_DICT_ENTRIES:
            raise ValueError(
                f"辞書の用語が多すぎます（取り込むと {len(merged)} 件 / 上限 {MAX_DICT_ENTRIES} 件）。"
            )

        self._mappings = list(merged.values())
        self._rebuild_index()
        if clean:
            self.name = name
            self.mark_saved()  # 中身は取り込んだファイルと同じ
        # 同じ語が重なっていれば後の 1 件だけを残すので、残った件数を返す
        words = {normalize(source) for source, *_rest in entries}
        return _ImportResult(imported=len(words), skipped=len(data) - len(entries))

    def _new_id(self) -> int:
        self._next_id += 1
        return self._next_id - 1
