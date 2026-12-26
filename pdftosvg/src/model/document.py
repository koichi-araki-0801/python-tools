"""Document / Page コンテナ。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

from .elements import Element, Rect


@dataclass
class RasterBackground:
    """スキャンページ等のラスタ背景。"""

    png_bytes: bytes
    rect: Rect


@dataclass
class Page:
    index: int
    width_pt: float
    height_pt: float
    is_scanned: bool = False
    background: Optional[RasterBackground] = None
    # 利用者が中身ごと回した角度 (時計回り。0 / 90 / 180 / 270)。大きさと要素は回した後の値を持つ
    turn: int = 0
    elements: List[Element] = field(default_factory=list)
    # 要素数の資源上限に当たって抽出を打ち切ったか (`engine/pdf_engine.py` の
    # `MAX_PAGE_ELEMENTS` / `_MAX_TOTAL_ELEMENTS`)。UI が「一部を読み飛ばした」と伝える
    # ための印で、無言で欠落させないために持つ。
    truncated: bool = False
    # 解析で例外が出て、中身を取り出せなかったか。白紙のまま書き出すので、`truncated` と同じ
    # 通知経路で伝える。
    failed: bool = False
    # ToUnicode の無いフォントの文字を Unicode へ戻せなかったか (戻す元のフォントが見つからない・
    # 幅が合わない・GID が表に無い)。化けた文字が残っている印で、`web/rpc_methods.py` の
    # `_rpc_state` が `unreadableText` として数え `app.js` がトーストで伝える
    # (`truncated` と同じ通知経路。無言で化けさせない)。
    unreadable_text: bool = False
    # 表示できる形にできなかった画像があるか (`engine/image_bytes.py`)。透明な部分が黒くなるか、
    # 画像が出ないので、`truncated` と同じ通知経路で伝える。
    unshown_images: bool = False
    # 解析済みか。大きな PDF は開くときに解析せず、未解析のページを index だけ持つ空の
    # `Page` として並べておき、使うときに解析した `Page` へ差し替える
    # (`web/rpc_common.WebSession.ensure_parsed`)。
    parsed: bool = True

    def live_elements(self) -> List[Element]:
        """削除されていない要素 (z 昇順)。"""
        items = [e for e in self.elements if not e.deleted]
        return sorted(items, key=lambda e: e.z)

    def export_rect(self) -> Rect:
        """書き出し領域 (ページ全体)。"""
        return Rect(0, 0, self.width_pt, self.height_pt)


@dataclass
class Document:
    source_path: str
    pages: List[Page] = field(default_factory=list)
    # 開いたままの PDF (`engine.pdf_engine._LazyPdf`)。未解析のページを解析するのに使う。
    # 型は object で持つ (model から engine の型を参照しない)。全ページ解析済みなら None でよい。
    lazy: Optional[object] = None
    # ファイルごとの固定の番号。一覧の並び (fileIndex) は途中のファイルを外すとずれるので、
    # 解析を少しずつ頼む RPC (`parsePages`) はこちらでファイルを指す。
    file_id: int = 0
    byte_size: int = 0  # 元の PDF の大きさ (ファイルカードの表示用)
