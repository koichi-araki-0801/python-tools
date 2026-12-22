"""RPC メソッドの実体。

``WebSession`` が複数 PDF・辞書・Undo スタックを保持し、各 ``rpc_*`` 関数が
既存の engine/dictionary/export を薄く包んで JSON 化可能な dict を返す。
ファイルダイアログやスレッドを要する重い処理 (読み込み・書き出し) は Bridge 側で
扱い、ここには「純粋に状態を読む / モデルを更新する」メソッドだけを置く
(→ Qt を起動せずユニットテスト可能)。
"""

from __future__ import annotations

import base64
import copy
import dataclasses
import io
import json
import logging
import math
import os
import re
import shutil
import tempfile
import time
import uuid
import zipfile
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import config
from dictionary import apply as dict_apply
from dictionary.store import DictionaryStore
from engine import pdf_engine
from engine.pdf_engine import ElementBudget, PdfWriter, RasterBudget
from export import pdf_fonts
from export.pdf_layout import page_to_pdf_spec
from export.svg_exporter import ExportReport, page_to_svg
from model import fonts, text_style
from model.document import Document, Page
from model.elements import (
    DictMatch,
    Element,
    ManualStyle,
    Rect,
    RectElement,
    TextElement,
    cover_origin,
    local_box,
    sanitize_color,
    sanitize_text,
)
from model.figure_detect import detect_stewardship_figure
from model.text_wrap import cover_line_count, element_overflow, normalize_newlines

from web.commands import (
    AddElementCommand,
    DeleteCommand,
    EditTextCommand,
    MoveCommand,
    PasteCopyCommand,
    ReflowCommand,
    ReplaceTextCommand,
    RestoreCommand,
    RevertDictMatchCommand,
    ScaleCommand,
    TextEdit,
    TransferCommand,
    UpdateBorderCommand,
    UpdateCoverCommand,
    clone_for_paste,
    fit_move,
    pinned_axes,
)

_log = logging.getLogger("pdftosvg")


@dataclasses.dataclass
class _Clipboard:
    """切り取り・コピーの置き場 (1 件)。ページの位置ではなく ``file_id`` と ``Page`` で持つ
    (ファイルを外すと並びの番号がずれるため)。``snapshot`` は copy のときだけ持つ。"""

    kind: str
    file_id: int
    page: Page
    ids: List[int]
    snapshot: List[Element]


@dataclasses.dataclass
class _PdfJob:
    """PDF 書き出しの仕事 1 本。元ファイルごとに 1 本の PDF を ``folder`` へ書く。

    ``writer`` は書きかけのファイル (``file_index``) の書き手で、``last`` で閉じる。
    ``done`` は書き終えた PDF の (置き場のパス, 元ファイル名の stem, 利用者の名前) の並び。
    """

    job_id: str
    grayscale: bool
    folder: Path
    done: List[Tuple[Path, str, Optional[str]]] = dataclasses.field(
        default_factory=list
    )
    used_files: set = dataclasses.field(default_factory=set)
    file_index: Optional[int] = None
    writer: Optional[PdfWriter] = None
    pages: int = 0

    def discard(self) -> None:
        """書き手を閉じてから置き場を消す (Windows は開いたファイルを消せないため、この順)。

        閉じるときに例外が出ても、書き手を外して置き場を消す (例外はそのまま上げる)。
        """
        try:
            if self.writer is not None:
                self.writer.close()
        finally:
            self.writer = None
            shutil.rmtree(self.folder, ignore_errors=True)


class WebSession:
    """Web UI 1 セッション分の状態。"""

    def __init__(self, store: DictionaryStore, undo):
        self.store = store
        self.undo = undo  # QUndoStack (test では push() を持つ任意オブジェクト可)
        self.docs: List[Document] = []
        # クリック取り込み (dictSuggest) で折返し 2 行を連結するか。既定 OFF で、
        # チェックボックス ON のときだけ連結候補を返す (連結由来はエントリへ記録)。
        self.suggest_join: bool = False
        # 解析済みページの合計の予算。開いている全 PDF で共有し、ファイルを外したら戻す
        # (`engine/pdf_engine.py` の `_MAX_TOTAL_ELEMENTS` / `_MAX_TOTAL_RASTER_PIXELS`)。
        self.raster_budget = RasterBudget()
        self.element_budget = ElementBudget()
        self._next_file_id = 1
        # file_id -> [使った要素数, 使った画素数]。ファイルを外すときに予算へ戻す量。
        # ページの要素数から逆算しない (利用者が足した枠線・上書きは予算を使っていない)。
        self._taken: Dict[int, List[int]] = {}
        # id(page) -> (辞書の版番号, ページの指紋, [置換済み, 未置換])。`match_counts` 参照。
        self._match_cache: Dict[int, Tuple[int, int, Tuple[int, int]]] = {}
        # file_id -> まだ解析していないページの数。0 になったら開いたままの PDF を閉じる。
        self._unparsed: Dict[int, int] = {}
        self.clipboard: Optional[_Clipboard] = None
        # PDF 書き出しの仕事 (1 本だけ)。ファイルの増減で fileIndex がずれるので、そのときは捨てる。
        self.pdf_job: Optional[_PdfJob] = None

    def drop_pdf_job(self) -> None:
        """PDF 書き出しの仕事があれば捨て、置き場を消す。"""
        job, self.pdf_job = self.pdf_job, None
        if job is not None:
            job.discard()

    # ---- 参照ヘルパ ----
    def add_document(self, doc: Document) -> None:
        """開いた PDF を一覧の末尾へ足す。ファイルごとの固定の番号を振る。"""
        self.drop_pdf_job()
        doc.file_id = self._next_file_id
        self._next_file_id += 1
        self.docs.append(doc)

    def ensure_parsed(self, doc: Document, page_in_file: int) -> Page:
        """未解析のページを解析して差し替え、解析済みの `Page` を返す。

        ページを引数に取る RPC はすべて `page()` / `all_pages()` を通るので、画面が
        `parsePages` で解析し終える前のページに触っても、ここで先に解析される (安全網)。
        """
        pg = doc.pages[page_in_file]
        if pg.parsed:
            return pg
        self._unparsed.setdefault(
            doc.file_id, sum(1 for p in doc.pages if not p.parsed)
        )
        before = (self.element_budget.remaining, self.raster_budget.remaining)
        try:
            pg = doc.lazy.parse(page_in_file, self.raster_budget, self.element_budget)
        except Exception:  # noqa: BLE001
            # 1 ページが解析できなくても、ファイル全体を止めない。中身なしの劣化ページ
            # (`truncated`) に差し替えて先へ進む。例外のままにすると `parsePages` が毎回
            # 同じページで失敗し、後ろのページがいつまでも解析されない。
            _log.exception(
                "ページを解析できませんでした: %s p%d",
                doc.source_path,
                page_in_file + 1,
            )
            pg = Page(index=page_in_file, width_pt=0.0, height_pt=0.0, truncated=True)
        taken = self._taken.setdefault(doc.file_id, [0, 0])
        taken[0] += before[0] - self.element_budget.remaining
        taken[1] += before[1] - self.raster_budget.remaining
        doc.pages[page_in_file] = pg
        self._release_if_done(doc)
        return pg

    def _release_if_done(self, doc: Document) -> None:
        """ファイルの全ページを解析し終えたら、開いたままの PDF (元のバイト列ごと) を閉じて手放す。"""
        left = self._unparsed[doc.file_id] - 1
        self._unparsed[doc.file_id] = left
        if left > 0 or doc.lazy is None:
            return
        doc.lazy.close()
        doc.lazy = None

    def close(self) -> None:
        """終了時に、開いたままの PDF をすべて閉じる。"""
        self.drop_pdf_job()
        for d in self.docs:
            if d.lazy is not None:
                d.lazy.close()
                d.lazy = None

    def match_counts(self, page: Page) -> Tuple[int, int]:
        """`_page_match_counts` を、辞書とページが前回と同じなら覚えた値で返す。

        画面はほぼすべての編集の後で `state` を取り直し、`state` は全ページについて辞書の
        照合を回す。2,000 ページ級では 1 回数秒かかるため、辞書の版番号とページの指紋
        (`_page_fingerprint`) が前回と同じページは数え直さない。編集のたびに覚えた値を
        消す仕組みを各コマンドへ入れずに済むよう、指紋で照合する形にしている。
        """
        key = (self.store.version, _page_fingerprint(page))
        hit = self._match_cache.get(id(page))
        if hit is not None and hit[:2] == key:
            return hit[2]
        counts = _page_match_counts(page, self.store)
        self._match_cache[id(page)] = (key[0], key[1], counts)
        return counts

    def doc(self, file_index: int) -> Document:
        return self.docs[file_index]

    def page(self, file_index: int, page_in_file: int) -> Page:
        return self.ensure_parsed(self.docs[file_index], page_in_file)

    def all_pages(self):
        """(fileIndex, pageInFile, Page) を順に列挙。未解析のページは解析してから返す。"""
        for fi, d in enumerate(self.docs):
            for pi in range(len(d.pages)):
                yield fi, pi, self.ensure_parsed(d, pi)

    def remove_document(self, file_index: int) -> None:
        """PDF を一覧から外し、開いたままの文書を閉じて、解析済みの分の予算を戻す。"""
        self.drop_pdf_job()
        d = self.docs.pop(file_index)
        if self.clipboard is not None and self.clipboard.file_id == d.file_id:
            self.clipboard = None
        for pg in d.pages:
            self._match_cache.pop(id(pg), None)
        self._unparsed.pop(d.file_id, None)
        elements, pixels = self._taken.pop(d.file_id, (0, 0))
        self.element_budget.give_back(elements)
        self.raster_budget.give_back(pixels)
        if d.lazy is not None:
            d.lazy.close()


# ---- 状態のスナップショット ----


def _page_match_counts(page: Page, store: DictionaryStore) -> Tuple[int, int]:
    """手順 2 のページ件数 `[置換済み, 未置換]`。`_rpc_planPage` が返す行と同じ述語で数える
    (置換済み = `dict_match` を持つ文字要素、未置換 = 辞書に一致するが未適用の候補)。
    レールのタグ・件数カード・手順 4 のまとめはこの数から描くため、`planPage` の行数と
    ここの数が食い違うと画面の中で件数が合わなくなる。"""
    applied = sum(
        1
        for e in page.elements
        if isinstance(e, TextElement)
        and not e.deleted
        and not e.manual_cover
        and e.dict_match is not None
    )
    if not store.all():
        return applied, 0
    # 候補 (未置換) は `plan_replacements` の結果から直接数える。`_rpc_planPage` は候補を
    # 「`dict_match` が無い文字要素」の側からも絞るが、`_iter_replacements` が返す要素は
    # その条件を満たすものだけなので、再走査せずに数えても行数は一致する。
    pending = sum(
        1
        for rep in dict_apply.plan_replacements(page, store)
        if rep.element.dict_match is None
        and not rep.element.deleted
        and not rep.element.manual_cover
    )
    return applied, pending


def _page_fingerprint(page: Page) -> int:
    """辞書の一致数 (`_page_match_counts`) を左右する、ページの文字要素の値の指紋。

    `dictionary/apply.py` の照合が見る値だけを入れる: 対象の絞り込み (`_text_elements` の
    deleted / manual_cover)、折返しの判定 (`_is_wrap_follower` の bbox / origin_y /
    font_size / stretch_x)、行の中の並び (origin_x)、照合する文字 (text)、置換済みか (dict_match)、
    文字の向き (rotation。向きのある文字は折返し連結から外れる)、手で文言を
    決めたか (`text_style.is_hand_worded`。決めた要素は置換し直さない)。
    照合が新しい値を見るようになったら、ここにも足すこと (足し忘れると覚えた古い件数が返る)。
    """
    return hash(
        tuple(
            (
                e.id,
                e.text,
                e.deleted,
                e.manual_cover,
                e.dict_match is None,
                e.bbox.x,
                e.bbox.y,
                e.bbox.w,
                e.bbox.h,
                e.origin_x,
                e.origin_y,
                e.font_size,
                e.stretch_x,
                e.rotation,
                text_style.is_hand_worded(e),
            )
            for e in page.elements
            if isinstance(e, TextElement)
        )
    )


def _folded_ids(page: Page) -> set:
    """辞書の折返し畳み込みで隠した後続行の id。利用者が削除したものではないので
    「削除した要素」から除く (`_rpc_removedList` と `_page_edit_counts` が共有する)。"""
    folded = set()
    for el in page.elements:
        if (
            isinstance(el, TextElement)
            and not el.deleted
            and el.dict_revert is not None
        ):
            folded.update(el.dict_revert.extra_ids)
    return folded


def _raw_edited(page: Page) -> List[TextElement]:
    """手で直した元の文字 (未削除)。"""
    return [
        e
        for e in page.elements
        if isinstance(e, TextElement) and not e.deleted and text_style.is_raw_edited(e)
    ]


def _page_edit_counts(page: Page) -> Tuple[int, int, int, int]:
    """手順 3 のページ件数 `[削除, 枠線, 文字追加, 文字修正]`。`removedList` / `borderList` /
    `coverList` / `editedList` と同じ述語で数える。"""
    folded = _folded_ids(page)
    removed = sum(1 for el in page.elements if el.deleted and el.id not in folded)
    borders = sum(
        1
        for e in page.elements
        if isinstance(e, RectElement) and e.manual_border and not e.deleted
    )
    covers = sum(
        1
        for e in page.elements
        if isinstance(e, TextElement) and e.manual_cover and not e.deleted
    )
    return removed, borders, covers, len(_raw_edited(page))


def _human_size(n: int) -> str:
    if n >= 1024 * 1024:
        return f"{n / 1024 / 1024:.1f} MB"
    if n >= 1024:
        return f"{n / 1024:.0f} KB"
    return f"{n} B"


def _file_size_str(doc: Document) -> str:
    # アップロード経由では実パスが無いので loader が付与した byte_size を使う。
    # 実パス読み込みの doc は getsize でフォールバックする。
    n = getattr(doc, "byte_size", None)
    if n is None:
        try:
            n = os.path.getsize(doc.source_path)
        except OSError:
            return ""
    return _human_size(n)


def _has_ocr_layer(pg: Page) -> bool:
    """不可視の OCR 文字層を持つか。手動の上書き (`manual_cover`) も `invisible` だが
    利用者が置いたものなので数えない。"""
    return any(
        isinstance(e, TextElement) and e.invisible and not e.manual_cover
        for e in pg.elements
    )


def _move_blocked(pg: Page) -> bool:
    """文字や線を動かせないページか (画像の背景が文字の位置を決めているため)。"""
    return pg.background is not None or pg.is_scanned or _has_ocr_layer(pg)


def _rpc_state(s: WebSession, _args: dict) -> dict:
    """ファイル・ページ一覧と、各ページの置換・編集の件数を返す。"""
    files = []
    pages = []
    matches2: List[List[int]] = []
    edits3: List[List[int]] = []
    scanned: List[bool] = []
    move_blocked: List[bool] = []
    parsed: List[bool] = []
    for fi, d in enumerate(s.docs):
        files.append(
            {
                "id": fi,
                # 解析を少しずつ頼む `parsePages` が使う固定の番号と、解析済みのページ数。
                "fileId": d.file_id,
                "parsed": sum(1 for pg in d.pages if pg.parsed),
                "name": Path(d.source_path).name,
                "pages": len(d.pages),
                "size": _file_size_str(d),
            }
        )
        for pi, pg in enumerate(d.pages):
            pages.append({"fileIndex": fi, "pageInFile": pi})
            parsed.append(pg.parsed)
            if not pg.parsed:
                # 未解析のページは件数 0 として返す (ここで解析すると大きな PDF で待たせる)。
                # 画面は `parsePages` の応答でこの位置を書き換える。
                matches2.append([0, 0])
                edits3.append([0, 0, 0])
                scanned.append(False)
                move_blocked.append(False)
                continue
            # 手順 2: ページごとの置換済み・未置換の件数。手順 3: 削除・枠線・上書きの件数。
            # クライアントはページの確認状態を持たず、レール・右パネル・まとめをこの数から描く。
            matches2.append(list(s.match_counts(pg)))
            edits3.append(list(_page_edit_counts(pg)))
            # 手順2 の「置換対象外」: 文字要素を持たない純スキャンページ。辞書は構造的に
            # 当たらないので、クライアントはレールから外し全ページ該当なら手順 2 ごと省略する。
            # 不可視 OCR 文字のページは `is_scanned` ではない (辞書が当たりうる) ので含めない。
            scanned.append(bool(pg.is_scanned))
            move_blocked.append(_move_blocked(pg))
    total = len(pages)
    clipboard = None
    if s.clipboard is not None:
        loc = _page_location(s, s.clipboard.file_id, s.clipboard.page)
        if loc is not None:
            clipboard = {
                "kind": s.clipboard.kind,
                "fileIndex": loc[0],
                "pageInFile": loc[1],
                "elIds": list(s.clipboard.ids),
            }
    # suggestJoin は state には含めない (クライアントの読者は
    # files/pages/total/matches2/edits3/scanned のみ。辞書設定は dictList 側ペイロードが正)。
    return {
        "files": files,
        "pages": pages,
        # 切り取り・コピーの置き場 (無ければ None)。位置は今の並びで引き直した値。
        "clipboard": clipboard,
        "matches2": matches2,
        "edits3": edits3,
        "scanned": scanned,
        # 手順 3 の移動ツールを使えないページ (スキャン画像・OCR 層つき)。`pages` と同じ順。
        "moveBlocked": move_blocked,
        # ページごとの解析済みの印 (`pages` と同じ順)。
        "parsed": parsed,
        # `scanned` の True の数。現状のクライアントは `scanned[]` から自前で数える。
        # 互換のため残す。
        "scannedPages": sum(1 for x in scanned if x),
        "total": total,
        # 要素数の資源上限に当たって抽出を打ち切ったページ数 (`engine/pdf_engine.py`)。
        # 欠落を無言にしないための通知経路で、`app.js` の `reloadState` が出す。
        "truncated": sum(1 for d in s.docs for pg in d.pages if pg.truncated),
        # 背景を生成できなかったスキャンページ数 (`engine/pdf_engine.py` の
        # `_render_background` が `None` を返した分 = ラスタ上限・文書予算の超過)。
        # このページは白紙同然で書き出されるので、`truncated` と同じ経路で必ず伝える。
        # モデルに印を持たせず導出するのは、状態が 2 か所へ分かれて食い違うのを避けるため。
        "noBackground": sum(
            1
            for d in s.docs
            for pg in d.pages
            if pg.is_scanned and pg.background is None
        ),
        # 不可視の OCR 文字層 (画像 + 透明な文字) を持つページ数。置換箇所が画像の上に矩形で
        # 上書きされることを利用者へ伝えるための通知経路 (`truncated` と同じ)。手動の上書き
        # (`manual_cover`) も `invisible` だが利用者が置いたものなので数えない。
        "ocrPages": sum(1 for d in s.docs for pg in d.pages if _has_ocr_layer(pg)),
        # ToUnicode の無いフォントの文字を戻せなかったページ数 (`Page.unreadable_text`)。
        # 化けた文字が残るので、`truncated` と同じ通知経路で必ず伝える。
        "unreadableText": sum(
            1 for d in s.docs for pg in d.pages if pg.unreadable_text
        ),
    }


def _int_arg(value) -> int:
    """クライアントが送る整数引数を int にする。変換できなければ日本語の ``ValueError``。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValueError(f"数値の指定が正しくありません: {value!r}") from None


def _id_set_arg(args: dict, key: str = "elIds") -> set:
    """``args[key]`` を要素 id の集合にする。配列以外 (文字列など) は ``ValueError``。"""
    raw = args.get(key, [])
    if not isinstance(raw, (list, tuple)):
        raise ValueError(
            f"要素の指定が正しくありません（{key} は配列で指定してください）。"
        )
    return {_int_arg(i) for i in raw}


def _parse_rect_arg(
    args: dict, key: str, pg: Page, *, inside_page: bool = True
) -> Optional[Rect]:
    """``args[key]`` の ``{x, y, w, h}`` をページ座標の矩形にする。無ければ None。

    クライアントが送る値なので信用しない: 数値 4 つ・有限・正の寸法を常に要求し、
    外れたら ``ValueError`` (ディスパッチャが ``{ok:false, error}`` にする)。
    ``inside_page=False`` は矩形自体が成果物に残らない用途 (範囲削除の選択) のためで、
    ページの外まで引いた選択も許す。
    """
    c = args.get(key)
    if c is None:
        return None
    if not isinstance(c, dict):
        raise ValueError(
            f"範囲の指定が正しくありません（{key}）。x・y・w・h を持つ値が必要です。"
        )
    try:
        x, y, w, h = (float(c[k]) for k in ("x", "y", "w", "h"))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(
            f"範囲の指定が正しくありません（{key}）。x・y・w・h は数値で指定してください。"
        ) from exc
    if any(not math.isfinite(v) for v in (x, y, w, h)):
        raise ValueError(
            f"範囲の指定が正しくありません（{key}）。有限の数値で指定してください。"
        )
    if w <= 0 or h <= 0:
        raise ValueError(
            f"範囲の指定が正しくありません（{key}）。幅と高さは正の値にしてください。"
        )
    if inside_page:
        if x < 0 or y < 0:
            raise ValueError(
                f"範囲の指定が正しくありません（{key}）。ページの内側で指定してください。"
            )
        if x + w > pg.width_pt + 0.5 or y + h > pg.height_pt + 0.5:
            raise ValueError(
                f"範囲の指定が正しくありません（{key}）。ページの内側で指定してください。"
            )
    return Rect(x, y, w, h)


def _parse_clip(args: dict, pg: Page) -> Optional[Rect]:
    """``clip`` 引数をページ座標の矩形にする (`_parse_rect_arg` の別名)。"""
    return _parse_rect_arg(args, "clip", pg)


def _rpc_figureCandidates(s: WebSession, args: dict) -> dict:
    """指定ページのスチュワードシップ図の候補矩形 (0 または 1 件)。

    検出の想定外例外はページ単位で握って候補なしにする (1 ページで全体を止めない)。
    """
    pg = s.page(_int_arg(args["fileIndex"]), _int_arg(args["pageInFile"]))
    try:
        r = detect_stewardship_figure(pg)
    except Exception:  # noqa: BLE001
        _log.exception("figure detection failed")
        r = None
    return {"rects": [] if r is None else [{"x": r.x, "y": r.y, "w": r.w, "h": r.h}]}


def _rpc_pageSvg(s: WebSession, args: dict) -> dict:
    pg = s.page(args["fileIndex"], args["pageInFile"])
    report = ExportReport()
    svg = page_to_svg(
        pg,
        annotate=True,
        grayscale=bool(args.get("grayscale")),
        clip=_parse_clip(args, pg),
        report=report,
    )
    return {
        "svg": svg,
        "width": pg.width_pt,
        "height": pg.height_pt,
        # 上書き矩形の色を画像から採れず白へ倒した件数 (黙って白抜きにしない)。
        "coverFallback": report.cover_fallback,
        # 文言や書体を直せる文字の id。動かせないページでは、選べるのもこれだけにする
        "textIds": _editable_ids(pg),
    }


def _editable_ids(pg: Page) -> List[int]:
    """画面で文言や書体を直せる文字の id。

    動かせないページ (`_move_blocked`) では、見えている字の多くが画像なので、置換した文字と
    手で置いた文字だけにする。
    """
    can_edit = _edit_filter(pg)
    return [e.id for e in pg.elements if can_edit(e)]


def _edit_filter(pg: Page) -> Callable[[Element], bool]:
    """このページで直せる文字かを答える関数 (欄・まとめての適用・選択が同じ条件を使う)。"""
    blocked = _move_blocked(pg)

    def can_edit(e: Element) -> bool:
        if not isinstance(e, TextElement) or not text_style.is_edit_target(e):
            return False
        return not (blocked and text_style.is_raw_text(e))

    return can_edit


def _rpc_planPage(s: WebSession, args: dict) -> dict:
    """確認一覧の行。置換済み (`applied`) と未適用の候補 (`pending` = 戻した箇所・まだ
    当てていない箇所) を要素の出現順に混ぜて返す。UI はこの順で通し番号を振り、ページ上の
    番号マーカーと対応させる。"""
    pg = s.page(args["fileIndex"], args["pageInFile"])
    pending = {rep.element.id: rep for rep in dict_apply.plan_replacements(pg, s.store)}
    changes = []
    for el in pg.elements:
        # 手動の上書きは辞書置換ではなく、戻すの対象でもない。
        if not isinstance(el, TextElement) or el.deleted or el.manual_cover:
            continue
        loc = "ヘッダ" if el.is_header else "本文"
        if el.dict_match is not None:
            changes.append(
                {
                    "elId": el.id,
                    "source": el.dict_match.source,
                    "target": el.dict_match.target,
                    "loc": loc,
                    # 置換語が収め先の箱を超える恐れ ("width_overflow" / "height_overflow")。
                    "warning": element_overflow(el),
                    "state": "applied",
                    # 複製した置換は元の文字へ戻す材料 (`dict_revert`) を持たない。
                    "revertable": el.dict_revert is not None,
                }
            )
        elif el.id in pending:
            rep = pending[el.id]
            changes.append(
                {
                    "elId": el.id,
                    "source": rep.source,
                    "target": rep.target,
                    "loc": loc,
                    "warning": rep.warning,
                    "state": "pending",
                }
            )
    return {"changes": changes}


_KIND_LABEL = {
    "text": "文字",
    "line": "罫線",
    "rect": "四角",
    "path": "図形",
    "image": "画像",
}


def _rpc_removedList(s: WebSession, args: dict) -> dict:
    pg = s.page(args["fileIndex"], args["pageInFile"])
    # 辞書の折返し畳み込みで隠した後続行は利用者が削除したものではない。ここで戻せると
    # 連結済みテキストの下に旧 2 行目が再表示され、箇所単位の戻し (dict_revert) と食い違う。
    folded = _folded_ids(pg)
    removed = []
    for el in pg.elements:
        if not el.deleted or el.id in folded:
            continue
        label = _KIND_LABEL.get(el.kind, "要素")
        if isinstance(el, TextElement):
            snippet = el.text.strip()[:16]
            kind_label = "文字追加" if el.manual_cover else "文字"
            label = f"{kind_label}「{snippet}」" if snippet else kind_label
        removed.append({"elId": el.id, "kind": el.kind, "label": label})
    return {"removed": removed}


def _rpc_editedList(s: WebSession, args: dict) -> dict:
    """手で直した元の文字の一覧 (「このページの編集」の行)。"""
    pg = s.page(_int_arg(args["fileIndex"]), _int_arg(args["pageInFile"]))
    return {
        "edited": [
            {
                "elId": e.id,
                "text": e.text,
                "original": e.original_text,
                "joined": text_style.is_joined_raw(e),
            }
            for e in _raw_edited(pg)
        ]
    }


# ---- 辞書 ----


def _dict_payload(s: WebSession) -> dict:
    return {
        "entries": [
            {
                "id": m.id,
                "source": m.source_raw,
                "target": m.target,
                "enabled": m.enabled,
                "joined": m.joined,
            }
            for m in s.store.all()
        ],
        "suggestJoin": s.suggest_join,
        # 起動時に辞書ファイルから捨てた件数 / 丸ごと読めなかったか。壊れた要素を黙って
        # 消さず利用者へ通知するための経路 (`app.js` が 1 度だけトーストで出す)。
        "loadSkipped": s.store.load_skipped,
        "loadFailed": s.store.load_failed,
    }


def _rpc_dictList(s: WebSession, _args: dict) -> dict:
    return _dict_payload(s)


def _rpc_dictAdd(s: WebSession, args: dict) -> dict:
    src = (args.get("source") or "").strip()
    # IME の全角空白などの前後の空白は語の一部にしない (幅の推定と書き出しがずれる)。
    tgt = normalize_newlines(args.get("target") or "").strip()
    if src:
        # joined はクリック取り込みが連結候補を返したときにフロントが立てる
        # (連結照合の対象にするかの記録。手入力は常に False)。
        s.store.upsert(src, tgt, joined=bool(args.get("joined", False)))
    return _dict_payload(s)


def _rpc_dictDelete(s: WebSession, args: dict) -> dict:
    s.store.delete(_int_arg(args["id"]))
    return _dict_payload(s)


def _rpc_dictSuggest(s: WebSession, args: dict) -> dict:
    """クリックした文字要素から辞書「元の語」候補を返す。

    `suggest_join` が ON のとき、折返しで複数行に分かれた 1 文 (セル) はマッチャと
    同じ束ね方で連結した文字列を返すため、クリック 1 回で文全体を取り込める。
    `joined` は連結したかの印で、フロントが登録時にエントリの連結由来として渡し返す。
    OFF・単独行は当該行の文字列。
    対象が無ければ空文字 (クライアントはクリック行の textContent にフォールバック)。
    """
    pg = s.page(_int_arg(args["fileIndex"]), _int_arg(args["pageInFile"]))
    el = _find_text_element(pg, _int_arg(args["elId"]))
    if el is None:
        return {"source": "", "joined": False}
    source, joined = dict_apply.joined_candidate(pg, el, join_wrapped=s.suggest_join)
    return {"source": source, "joined": joined}


def _rpc_setSuggestJoin(s: WebSession, args: dict) -> dict:
    s.suggest_join = bool(args.get("value", False))
    return {"suggestJoin": s.suggest_join}


def _apply_plans(s: WebSession, plans) -> dict:
    """plans を 1 Undo マクロで適用し {count, warnings} を返す (全ファイル/1ページ共有)。"""
    if not plans:
        return {"count": 0, "warnings": 0}
    warnings = 0
    s.undo.beginMacro()
    for rep in plans:
        s.undo.push(
            ReplaceTextCommand(
                rep.element,
                rep.target,
                DictMatch(source=rep.source, target=rep.target),
                new_bbox=rep.new_bbox,
                wrap_align=rep.align,
                baseline_y=rep.baseline_y,
                extras=rep.extras,
                line_pitch=rep.line_pitch,
                first_baseline=rep.first_baseline,
                line_count=rep.line_count,
            )
        )
        if rep.extras:  # 折返しヘッダの 2 行目以降を描画から除外
            s.undo.push(DeleteCommand(rep.extras))
        if rep.warning:  # 置換語が元の枠 (幅・高さ) を超える恐れ
            warnings += 1
            _log.warning(
                "辞書置換 枠超過 (%s): %r → %r", rep.warning, rep.source, rep.target
            )
    s.undo.endMacro()
    return {"count": len(plans), "warnings": warnings}


def _rpc_reapplyDict(s: WebSession, _args: dict) -> dict:
    """全ファイル・全ページに辞書を再適用 (Undo 可・1 マクロ)。置換件数を返す。"""
    plans = []
    for _fi, _pi, pg in s.all_pages():
        dict_apply.detect_headers(pg)  # 確認一覧の「ヘッダ/本文」表示 (loc) 用
        plans.extend(dict_apply.plan_replacements(pg, s.store))
    return _apply_plans(s, plans)


def _rpc_reapplyDictPage(s: WebSession, args: dict) -> dict:
    """指定ページにのみ辞書を再適用 (Undo 可・1 マクロ)。置換件数を返す。"""
    pg = s.page(_int_arg(args["fileIndex"]), _int_arg(args["pageInFile"]))
    dict_apply.detect_headers(pg)  # 確認一覧の「ヘッダ/本文」表示 (loc) 用
    plans = dict_apply.plan_replacements(pg, s.store)
    return _apply_plans(s, plans)


def _find_text_element(pg: Page, el_id: int) -> Optional[TextElement]:
    return next(
        (
            e
            for e in pg.elements
            if e.id == el_id and isinstance(e, TextElement) and not e.deleted
        ),
        None,
    )


def _rpc_revertDictMatch(s: WebSession, args: dict) -> dict:
    """辞書置換を 1 箇所だけ置換前へ戻す (Undo 可)。復元情報が無ければ no-op。
    戻しはその場限りで、次の再適用ではまた置換される (恒久除外のフラグは持たない)。"""
    pg = s.page(_int_arg(args["fileIndex"]), _int_arg(args["pageInFile"]))
    el = _find_text_element(pg, _int_arg(args["elId"]))
    if el is None or el.dict_revert is None:
        return {"reverted": False}
    s.undo.push(_unfold_command(pg, el))
    return {"reverted": True}


def _unfold_command(pg: Page, el: TextElement) -> RevertDictMatchCommand:
    """`el` を、置換する前か行をつなぐ前へ戻すコマンド。"""
    ids = set(el.dict_revert.extra_ids)
    extras = [e for e in pg.elements if e.id in ids and isinstance(e, TextElement)]
    return RevertDictMatchCommand(el, extras)


def _rpc_applyDictMatch(s: WebSession, args: dict) -> dict:
    """指定要素 1 件だけ辞書を当てる (Undo 可・1 マクロ)。候補でなければ no-op。"""
    pg = s.page(_int_arg(args["fileIndex"]), _int_arg(args["pageInFile"]))
    el_id = _int_arg(args["elId"])
    plans = [
        rep
        for rep in dict_apply.plan_replacements(pg, s.store)
        if rep.element.id == el_id
    ]
    return _apply_plans(s, plans)


# ---- 編集 ----


def _rpc_applyDelete(s: WebSession, args: dict) -> dict:
    pg = s.page(args["fileIndex"], args["pageInFile"])
    ids = _id_set_arg(args)
    els = [e for e in pg.elements if e.id in ids and not e.deleted]
    if els:
        s.undo.push(DeleteCommand(els))
        clip = s.clipboard
        # 切り取り待ちの要素を消したら、貼れないものが置き場に残らないようにする
        if clip is not None and clip.kind == "cut" and clip.page is pg:
            if any(i in ids for i in clip.ids):
                s.clipboard = None
    return {}


def _rpc_restoreElements(s: WebSession, args: dict) -> dict:
    """削除一覧の行ごとの「戻す」。指定要素だけを再表示する (Undo 可)。

    グローバルな ``undo`` は直近 1 件しか戻せず、複数回に分けて削除した後や別ページで
    削除した後に押すと無関係な操作を取り消す。要素 id で対象を固定する。
    """
    pg = s.page(args["fileIndex"], args["pageInFile"])
    ids = _id_set_arg(args)
    els = [e for e in pg.elements if e.id in ids and e.deleted]
    if els:
        s.undo.push(RestoreCommand(els))
    return {}


def _bbox_hits(bbox: Rect, rect: Rect) -> bool:
    """要素 bbox が矩形 rect に重なるか。ゼロ寸法 (罫線/点) は内包判定で拾う。"""
    if bbox.w == 0 and bbox.h == 0:
        return rect.x <= bbox.x <= rect.x1 and rect.y <= bbox.y <= rect.y1
    return bbox.intersects(rect)


def _rpc_deleteRegion(s: WebSession, args: dict) -> dict:
    """ドラッグした矩形に重なる live 要素をまとめて削除する (範囲削除)。

    ``textOnly`` (省略時 true) が true なら文字 (TextElement) だけを消し、罫線・図形・
    手動の枠線は残す。false なら範囲内の全要素を消す。
    """
    pg = s.page(args["fileIndex"], args["pageInFile"])
    rect = _parse_rect_arg(args, "rect", pg, inside_page=False)
    if rect is None:
        raise ValueError("範囲を指定してください。")
    text_only = args.get("textOnly", True)
    if not isinstance(text_only, bool):
        raise ValueError("textOnly は true か false で指定してください。")
    els = [
        e
        for e in pg.live_elements()
        if _bbox_hits(e.bbox, rect) and (not text_only or isinstance(e, TextElement))
    ]
    if els:
        s.undo.push(DeleteCommand(els))
    return {"deleted": len(els)}


def _bbox_inside(bbox: Rect, rect: Rect) -> bool:
    """要素 bbox が矩形 rect に完全に収まるか (かすめるだけの要素は含めない)。"""
    return (
        rect.x <= bbox.x
        and rect.y <= bbox.y
        and bbox.x + bbox.w <= rect.x1
        and bbox.y + bbox.h <= rect.y1
    )


def _union_bbox(els) -> Optional[Rect]:
    if not els:
        return None
    x0 = min(e.bbox.x for e in els)
    y0 = min(e.bbox.y for e in els)
    x1 = max(e.bbox.x + e.bbox.w for e in els)
    y1 = max(e.bbox.y + e.bbox.h for e in els)
    return Rect(x0, y0, x1 - x0, y1 - y0)


def _rect_payload(r: Optional[Rect]) -> Optional[dict]:
    return None if r is None else {"x": r.x, "y": r.y, "w": r.w, "h": r.h}


def _rpc_selectRegion(s: WebSession, args: dict) -> dict:
    """ドラッグした矩形に完全に入る live 要素の id と、その外接矩形を返す (読み取りのみ)。

    ``drawnIds`` は、画面に描かれた大きさで矩形に入った要素の id。短い訳語に置換した文字は
    元の文字列の箱を持ち続けるので、箱だけで判定すると見えている文字を囲んでも選べない。
    live でない id は黙って落とす (描き直しと行き違うことがある)。``drawnIds`` があれば
    ``rect`` は省ける (クリックで選ぶときと、Undo の後に選択を作り直すとき)。
    """
    pg = s.page(_int_arg(args["fileIndex"]), _int_arg(args["pageInFile"]))
    rect = _parse_rect_arg(args, "rect", pg, inside_page=False)
    drawn = _id_set_arg(args, "drawnIds")
    if rect is None and not drawn:
        raise ValueError("範囲を指定してください。")
    els = [
        e
        for e in pg.live_elements()
        if e.id in drawn or (rect is not None and _bbox_inside(e.bbox, rect))
    ]
    if _move_blocked(pg):  # 見えている字が画像のページでは、直せる文字だけを選ばせる
        can_edit = _edit_filter(pg)
        els = [e for e in els if can_edit(e)]
    return {
        "elIds": [e.id for e in els],
        "bbox": _rect_payload(_union_bbox(els)),
        "reflow": not _move_blocked(pg) and dict_apply.can_reflow(els),
    }


def _num_arg(value, what: str = "移動量") -> float:
    """``what`` の値を有限の数値にする。bool と非数は日本語の ``ValueError``。"""
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise ValueError(f"{what}の指定が正しくありません: {value!r}")
    return float(value)


def _clamp_move(u: Rect, pg: Page, dx: float, dy: float) -> Tuple[float, float]:
    """外接矩形 u がページ内に収まる範囲へ dx / dy を丸める。もとからはみ出している向きへ
    無理に押し戻しはしない (上下限に 0 を含める)。"""
    dx = max(min(-u.x, 0.0), min(max(pg.width_pt - u.x - u.w, 0.0), dx))
    dy = max(min(-u.y, 0.0), min(max(pg.height_pt - u.y - u.h, 0.0), dy))
    return dx, dy


def _rpc_moveElements(s: WebSession, args: dict) -> dict:
    """選んだ要素を平行移動する (Undo 可)。ページ外へ出る分は丸め、実際の量を返す。"""
    pg = s.page(_int_arg(args["fileIndex"]), _int_arg(args["pageInFile"]))
    if _move_blocked(pg):
        raise ValueError("スキャンした画像のページでは、文字や線を動かせません。")
    dx = _num_arg(args.get("dx"))
    dy = _num_arg(args.get("dy"))
    ids = _id_set_arg(args)
    live = {e.id: e for e in pg.live_elements()}
    if not ids or any(i not in live for i in ids):
        raise ValueError("対象の要素が見つかりません。")
    els = [live[i] for i in ids]
    dx, dy = _clamp_move(_union_bbox(els), pg, dx, dy)
    if dx == 0 and dy == 0:
        return {"dx": 0, "dy": 0}
    s.undo.push(MoveCommand(pg, els, dx, dy))
    return {"dx": dx, "dy": dy}


# 拡大縮小したあとの長い辺の下限 (pt)。画面の `geometry.js` の `MIN_SIZE_PT` と同じ値に保つ。
_SCALE_MIN_PT = 4.0


def _axis_cap(lo: float, hi: float, o: float, size: float) -> float:
    """区間 lo〜hi を点 o のまわりに s 倍しても 0〜size に収まる最大の s (1 以上)。

    端 e は o + (e - o) * s へ動く。もとからはみ出している端は数えない (押し戻さない)。
    """
    cap = math.inf
    if hi > o and hi <= size:
        cap = min(cap, (size - o) / (hi - o))
    if lo < o and lo >= 0:
        cap = min(cap, o / (o - lo))
    return max(cap, 1.0)


def _axis_floor(length: float) -> float:
    return min(1.0, _SCALE_MIN_PT / length) if length > 0 else 1.0


def _clamp_scale(
    u: Rect, pg: Page, ox: float, oy: float, sx: float, sy: float
) -> Tuple[float, float]:
    """箱 u がページに収まり、小さくなりすぎない比へ丸める。

    縦横が同じ比なら、きつい方に合わせて同じ比のまま丸める。別々なら軸ごとに丸め、
    長さの無い軸 (水平線の縦など) は 1 にする。画面の `scaleLimit` と同じ式に保つ。
    """
    cap_x = _axis_cap(u.x, u.x1, ox, pg.width_pt)
    cap_y = _axis_cap(u.y, u.y1, oy, pg.height_pt)
    if sx == sy:
        s = max(_axis_floor(max(u.w, u.h)), min(cap_x, cap_y, sx))
        return (s, s) if max(u.w, u.h) > 0 else (1.0, 1.0)
    return (
        max(_axis_floor(u.w), min(cap_x, sx)) if u.w > 0 else 1.0,
        max(_axis_floor(u.h), min(cap_y, sy)) if u.h > 0 else 1.0,
    )


def _rpc_scaleElements(s: WebSession, args: dict) -> dict:
    """選んだ要素を点 (ox, oy) を基準に拡大縮小する (Undo 可)。

    ページの外へ出る分と小さくなりすぎる分は丸め、実際の比と、動いた後の箱の和を返す。
    """
    pg = s.page(_int_arg(args["fileIndex"]), _int_arg(args["pageInFile"]))
    if _move_blocked(pg):
        raise ValueError("スキャンした画像のページでは、文字や線を動かせません。")
    ox, oy, sx, sy = (
        _num_arg(args.get(k), "拡大縮小") for k in ("ox", "oy", "sx", "sy")
    )
    if sx <= 0 or sy <= 0:
        raise ValueError("拡大縮小の比は 0 より大きい数値で指定してください。")
    ids = _id_set_arg(args)
    live = {e.id: e for e in pg.live_elements()}
    if not ids or any(i not in live for i in ids):
        raise ValueError("対象の要素が見つかりません。")
    els = [live[i] for i in ids]
    u = _union_bbox(els)
    pin_x, pin_y = pinned_axes(els, u)
    sx, sy = _clamp_scale(u, pg, ox, oy, 1.0 if pin_x else sx, 1.0 if pin_y else sy)
    if sx == 1.0 and sy == 1.0:
        return {"sx": 1, "sy": 1}
    s.undo.push(ScaleCommand(pg, els, ox, oy, sx, sy))
    return {
        "sx": sx,
        "sy": sy,
        "bbox": _rect_payload(_union_bbox(els)),
        "reflow": dict_apply.can_reflow(els),
    }


def _fit_reflow(u: Rect, pg: Page, x0: float, x1: float, least: float) -> Rect:
    """引き直した横の範囲をページ内に収め、`least` より狭くしない。

    狭すぎるときは、引いていない側の辺を動かさない。もとからはみ出している端は押し戻さない。
    """
    x0 = max(min(0.0, u.x), x0)
    x1 = min(max(pg.width_pt, u.x1), x1)
    if x1 - x0 < least:
        if abs(x0 - u.x) > abs(x1 - u.x1):
            x0 = x1 - least
        else:
            x1 = x0 + least
    return Rect(x0, u.y, x1 - x0, u.h)


def _rpc_reflowText(s: WebSession, args: dict) -> dict:
    """折り返した文字の箱を横 x0〜x1 に引き直し、行を分け直す (Undo 可)。

    元の文字の行を 2 つ以上選んでいれば 1 つにつなぐ。残った要素の id と新しい箱を返す。
    """
    pg = s.page(_int_arg(args["fileIndex"]), _int_arg(args["pageInFile"]))
    if _move_blocked(pg):
        raise ValueError("スキャンした画像のページでは、文字や線を動かせません。")
    x0, x1 = (_num_arg(args.get(k), "幅") for k in ("x0", "x1"))
    ids = _id_set_arg(args)
    live = {e.id: e for e in pg.live_elements()}
    if not ids or any(i not in live for i in ids):
        raise ValueError("対象の要素が見つかりません。")
    els = [live[i] for i in ids]
    if not dict_apply.can_reflow(els):
        raise ValueError("この選択は行を分け直せません。")
    least = max(text_style.draw_size(e) * e.stretch_x for e in els)
    box = _fit_reflow(_union_bbox(els), pg, x0, x1, least)
    cmd = ReflowCommand(pg, els, box.x, box.x1)
    s.undo.push(cmd)
    clip = s.clipboard
    if clip is not None and clip.kind == "cut" and clip.page is pg:
        # 切り取り待ちの行をつないで隠したら、貼れないものが置き場に残らないようにする
        if any(e.id in clip.ids for e in cmd.extras):
            s.clipboard = None
    head = cmd.head
    return {"elIds": [head.id], "bbox": _rect_payload(head.bbox), "reflow": True}


_PASTE_OFFSET_PT = 10.0  # 同じページへコピーを貼るときの右下へのずらし


def _page_location(
    s: WebSession, file_id: int, page: Page
) -> Optional[Tuple[int, int]]:
    """``file_id`` の文書の中で ``page`` が今どの位置にあるか (fileIndex, pageInFile)。"""
    for fi, d in enumerate(s.docs):
        if d.file_id != file_id:
            continue
        for pi, cand in enumerate(d.pages):
            if cand is page:
                return fi, pi
    return None


def _set_clipboard(s: WebSession, kind: str, args: dict) -> dict:
    """copy / cut 共通。検証は `moveElements` と同じ (動かせないページ → 対象の生存)。"""
    fi = _int_arg(args["fileIndex"])
    pg = s.page(fi, _int_arg(args["pageInFile"]))
    if _move_blocked(pg):
        raise ValueError("スキャンした画像のページでは、文字や線を動かせません。")
    ids = _id_set_arg(args)
    live = {e.id: e for e in pg.live_elements()}
    if not ids or any(i not in live for i in ids):
        raise ValueError("対象の要素が見つかりません。")
    els = sorted((live[i] for i in ids), key=lambda e: e.z)
    # copy はこの時点の写しを持つ (あとで元を編集しても貼る中身は変わらない)。
    snapshot = [copy.deepcopy(e) for e in els] if kind == "copy" else []
    s.clipboard = _Clipboard(
        kind, s.docs[fi].file_id, pg, [e.id for e in els], snapshot
    )
    return {}


def _rpc_copyElements(s: WebSession, args: dict) -> dict:
    return _set_clipboard(s, "copy", args)


def _rpc_cutElements(s: WebSession, args: dict) -> dict:
    return _set_clipboard(s, "cut", args)


def _rpc_clearClipboard(s: WebSession, _args: dict) -> dict:
    s.clipboard = None
    return {}


def _check_paste_room(dst: Page, count: int) -> None:
    if len(dst.elements) + count > pdf_engine.MAX_PAGE_ELEMENTS:
        raise ValueError("このページの要素数が上限を超えるため、貼り付けられません。")


def _paste_cut(s: WebSession, clip: _Clipboard, dst: Page) -> dict:
    live = {e.id: e for e in clip.page.live_elements()}
    els = [live[i] for i in clip.ids if i in live]
    if not els:
        s.clipboard = None
        raise ValueError("対象の要素が見つかりません。")
    if dst is clip.page:
        s.clipboard = None
        return {"elIds": [], "cleared": True}
    _check_paste_room(dst, len(els))
    dx, dy = fit_move(_union_bbox(els), dst, 0.0, 0.0)
    s.undo.push(TransferCommand(clip.page, dst, els, dx, dy))
    s.clipboard = None
    return {
        "elIds": [e.id for e in els],
        "cleared": True,
        "bbox": _rect_payload(_union_bbox(els)),
        "reflow": dict_apply.can_reflow(els),
    }


def _paste_copy(s: WebSession, clip: _Clipboard, dst: Page, file_id: int) -> dict:
    n = len(clip.snapshot)
    _check_paste_room(dst, n)
    off = _PASTE_OFFSET_PT if dst is clip.page else 0.0
    dx, dy = fit_move(_union_bbox(clip.snapshot), dst, off, off)
    top_z = max((e.z for e in dst.elements), default=0)
    clones = clone_for_paste(clip.snapshot, dx, dy, top_z)
    if not s.element_budget.take(n):
        raise ValueError("このページの要素数が上限を超えるため、貼り付けられません。")
    # Undo しても予算は戻さない (ファイルを外すと戻る)。
    s._taken.setdefault(file_id, [0, 0])[0] += n
    s.undo.push(PasteCopyCommand(dst, clones))
    return {
        "elIds": [c.id for c in clones],
        "cleared": False,
        "bbox": _rect_payload(_union_bbox(clones)),
        "reflow": dict_apply.can_reflow(clones),
    }


def _rpc_pasteElements(s: WebSession, args: dict) -> dict:
    """置き場の要素を指定ページへ貼る。cut は移動、copy は複製 (どちらも Undo 可)。"""
    clip = s.clipboard
    if clip is None:
        raise ValueError("貼り付けるものがありません。")
    fi = _int_arg(args["fileIndex"])
    dst = s.page(fi, _int_arg(args["pageInFile"]))
    file_id = s.docs[fi].file_id
    if file_id != clip.file_id:
        raise ValueError("別の PDF へは貼り付けられません。")
    if _move_blocked(dst):
        raise ValueError("スキャンした画像のページには貼り付けられません。")
    if clip.kind == "cut":
        return _paste_cut(s, clip, dst)
    return _paste_copy(s, clip, dst, file_id)


def _rpc_removeFile(s: WebSession, args: dict) -> dict:
    """追加済み PDF を 1 つ一覧から取り除く。Undo 履歴は旧 doc の要素を参照する
    ため無効化する (アップロードと同方針)。クライアントは直後に state を取り直す。"""
    fi = _int_arg(args["fileIndex"])
    if 0 <= fi < len(s.docs):
        s.undo.clear()
        s.remove_document(fi)
    return {}


def _border_width(args: dict) -> float:
    """``args["width"]`` を枠線の太さ (pt) にする。外部由来なので範囲を見る —
    ``float()`` は ``inf`` / ``nan`` を通し、``_fmt`` がそれを書いて SVG が壊れる。
    未指定 (``None``) だけを既定 1.0 とみなす (``or`` だと明示的な ``0`` が「未指定」に
    化けて範囲検査をすり抜ける)。``addBorder`` と ``updateBorder`` が同じ検査を共有する
    (片方だけ緩むのを防ぐ)。"""
    raw = args.get("width")
    try:
        width = float(raw) if raw is not None else 1.0
    except (TypeError, ValueError):
        width = math.nan
    if not math.isfinite(width) or not (
        _BORDER_WIDTH_MIN <= width <= _BORDER_WIDTH_MAX
    ):
        raise ValueError(
            f"枠線の太さは {_BORDER_WIDTH_MIN}〜{_BORDER_WIDTH_MAX} の数値で指定してください: {raw!r}"
        )
    return width


def _rpc_addBorder(s: WebSession, args: dict) -> dict:
    """ドラッグした矩形に塗りなしの枠線 (RectElement) を 1 つ追加する (Undo 可)。"""
    pg = s.page(args["fileIndex"], args["pageInFile"])
    rect = _parse_rect_arg(args, "rect", pg)
    if rect is None:
        raise ValueError("範囲を指定してください。")
    # 外部由来の色は必ず ``sanitize_color`` を通す (入口)。出口の ``_paint`` にも同じ検証が
    # あるのは、入口だけだと別の入口が生えたときに漏れるため。
    color = sanitize_color(args.get("color") or "#000000")
    width = _border_width(args)
    z = max((e.z for e in pg.elements), default=0) + 1
    el = RectElement(
        bbox=rect,
        z=z,
        rect=rect,
        stroke=color,
        fill=None,
        stroke_width=width,
        manual_border=True,
    )
    s.undo.push(AddElementCommand(pg, el))
    return {}


def _manual_border(pg: Page, el_id) -> RectElement:
    """ページ上の未削除の枠線 (利用者が置いたもの) を id で引く。それ以外は ``ValueError``。"""
    try:
        eid = int(el_id)
    except (TypeError, ValueError):
        raise ValueError(f"対象の要素が見つかりません（{el_id!r}）。") from None
    for e in pg.elements:
        if (
            e.id == eid
            and isinstance(e, RectElement)
            and e.manual_border
            and not e.deleted
        ):
            return e
    raise ValueError(f"対象の要素が見つかりません（{el_id!r}）。")


def _rpc_borderList(s: WebSession, args: dict) -> dict:
    """ページ上の枠線 (未削除) を要素の並び順で返す。UI のオーバーレイの元データ
    (表示 SVG から座標を拾わず、モデルを正にする)。"""
    pg = s.page(args["fileIndex"], args["pageInFile"])
    borders = [
        {
            "elId": e.id,
            "rect": {"x": e.bbox.x, "y": e.bbox.y, "w": e.bbox.w, "h": e.bbox.h},
            "color": e.stroke or "#000000",
            "width": e.stroke_width,
        }
        for e in pg.elements
        if isinstance(e, RectElement) and e.manual_border and not e.deleted
    ]
    return {"borders": borders}


def _rpc_updateBorder(s: WebSession, args: dict) -> dict:
    """枠線の矩形 (`rect`)・色 (`color`)・太さ (`width`) のどれか以上を変える (Undo 可)。

    3 つとも省かれた呼び出しは拒否する。受け入れると変化の無い 1 段が Undo スタックへ積まれ、
    次の Ctrl+Z が「何も起きない」ように見える (`updateCover` と同じ方針)。
    """
    pg = s.page(args["fileIndex"], args["pageInFile"])
    el = _manual_border(pg, args.get("elId"))
    rect = _parse_rect_arg(args, "rect", pg)
    color = sanitize_color(args["color"]) if "color" in args else None
    width = _border_width(args) if "width" in args else None
    if rect is None and color is None and width is None:
        raise ValueError("範囲・色・太さのいずれかを指定してください。")
    s.undo.push(UpdateBorderCommand(el, rect, color, width))
    return {}


# 手動の上書きの置換語の上限文字数 (外部由来の入力なので上限を置く)。
MAX_COVER_TEXT_CHARS = 200

# 枠線の太さの範囲 (pt)。正典は `resources/web/index.html` の `#border-width` の `min` / `max` で、
# クライアントはその属性を読んで検査する。サーバは HTML を読めないので同じ値をここに持つ。
# 片方だけ変えると、UI で打てる値がサーバで拒否される (または逆)。
_BORDER_WIDTH_MIN = 0.5
_BORDER_WIDTH_MAX = 20.0


def _cover_font_size(
    rect: Rect, text: str, rotation: int = 0, stretch_x: float = 1.0
) -> float:
    """上書きの文字サイズ。1 行なら高さの 0.7 倍 (4〜200pt に丸める)。折り返す語は、
    行数 n に対して `rect.h * 0.7 / n` で n 行以内に収まる最初の n を採る。

    改行で分けた段数が n の下限になる。4pt に張り付いたらそこで止める。高さと幅は
    `local_box(rect, rotation)` (横に戻した箱) のもので、幅は組むときの幅 (伸び率で割る)。
    """
    box = local_box(rect, rotation)
    box_w = box.w / stretch_x
    n = max(1, text.count("\n") + 1)
    while True:
        size = min(200.0, max(4.0, box.h * 0.7 / n))
        if size <= 4.0 or cover_line_count(text, size, box_w) <= n:
            return size
        n += 1


def _cover_rotation(pg: Page, rect: Rect) -> int:
    """`rect` と重なる文字要素のうち重なり面積が最大のものの `rotation`。無ければ 0。

    削除済みと手動の上書きは数えない。面積が同じならページの並びで先のものを採る。
    """
    best_area = 0.0
    best = 0
    for e in pg.elements:
        if not isinstance(e, TextElement) or e.deleted or e.manual_cover:
            continue
        w = min(rect.x1, e.bbox.x1) - max(rect.x, e.bbox.x)
        h = min(rect.y1, e.bbox.y1) - max(rect.y, e.bbox.y)
        if w <= 0 or h <= 0 or w * h <= best_area:
            continue
        best_area = w * h
        best = e.rotation
    return best


def _cover_text(args: dict) -> str:
    """``args["text"]`` を上書きの語へ整形する。無い・``None`` なら空 (矩形だけの上書き)。

    クライアントが送る値なので信用しない: `_parse_rect_arg` と同じ方針で、文字列以外が
    明示的に渡されたら ``str()`` で黙って文字列化せず ``ValueError`` にする (数値・配列・
    オブジェクトの上書き語を許すと保存後の `text` が意図と食い違う。falsy な `0` が
    "or" 判定で空文字へ化けるのも同じ理由で避ける)。
    """
    text = args.get("text")
    if text is None:
        text = ""
    elif not isinstance(text, str):
        raise ValueError("追加する文字の指定が正しくありません。")
    # 切り詰めた末尾が改行や空白で終わると空の末尾行が残るので、切った後にも strip する。
    return (
        normalize_newlines(sanitize_text(text)).strip()[:MAX_COVER_TEXT_CHARS].strip()
    )


def _manual_cover(pg: Page, el_id) -> TextElement:
    try:
        eid = int(el_id)
    except (TypeError, ValueError):
        raise ValueError(f"対象の要素が見つかりません（{el_id!r}）。") from None
    for e in pg.elements:
        if (
            e.id == eid
            and isinstance(e, TextElement)
            and e.manual_cover
            and not e.deleted
        ):
            return e
    raise ValueError(f"対象の要素が見つかりません（{el_id!r}）。")


def _bool_arg(args: dict, key: str, *, default: bool) -> bool:
    value = args.get(key, default)
    if not isinstance(value, bool):
        raise ValueError("背景の四角の指定が正しくありません。")
    return value


def _check_visible(text: str, has_box: bool) -> None:
    """文字も四角も無いものは、見えず選べもしないので作らせない。"""
    if not text and not has_box:
        raise ValueError("文字が空欄のときは、背景の四角を外せません。")


def _rpc_addCover(s: WebSession, args: dict) -> dict:
    """ドラッグした矩形へ手動の上書き (背景色の矩形 + 置換語) を 1 つ置く (Undo 可)。

    要素は「不可視かつ置換済み扱いの `TextElement`」で、描画は自動置換と同じ経路
    (`svg_exporter._cover_svg`) を通る。辞書置換ではないので `dict_revert` は持たない。
    """
    pg = s.page(args["fileIndex"], args["pageInFile"])
    rect = _parse_rect_arg(args, "rect", pg)
    if rect is None:
        raise ValueError("範囲を指定してください。")
    text = _cover_text(args)
    # 四角を付けない指定だけを持つ (None = 既定の「付ける」)
    cover_box = None if _bool_arg(args, "coverBox", default=True) else False
    _check_visible(text, cover_box is None)
    mapped = fonts.map_font(
        "sans-serif", text
    )  # フォント名は無いので文字種の既定へ倒す
    z = max((e.z for e in pg.elements), default=0) + 1
    rotation = _cover_rotation(pg, rect)  # 下の文字の向きを継ぐ
    origin_x, origin_y = cover_origin(rect, rotation)
    el = TextElement(
        bbox=rect,
        z=z,
        text=text,
        font_family=mapped.family,
        font_size=_cover_font_size(rect, text, rotation),
        weight=mapped.weight,
        italic=mapped.italic,
        origin_x=origin_x,
        origin_y=origin_y,
        invisible=True,
        manual_cover=True,
        dict_match=DictMatch(source="", target=text),
        rotation=rotation,
        cover_box=cover_box,
    )
    s.undo.push(AddElementCommand(pg, el))
    return {"elId": el.id}


def _rpc_coverList(s: WebSession, args: dict) -> dict:
    """ページ上の手動の上書き (未削除) を要素の並び順で返す。UI のオーバーレイの元データ
    (表示 SVG から座標を拾わず、モデルを正にする)。"""
    pg = s.page(args["fileIndex"], args["pageInFile"])
    covers = [
        {
            "elId": e.id,
            "rect": {"x": e.bbox.x, "y": e.bbox.y, "w": e.bbox.w, "h": e.bbox.h},
            "text": e.text,
            "coverBox": text_style.has_cover_box(e),
        }
        for e in pg.elements
        if isinstance(e, TextElement) and e.manual_cover and not e.deleted
    ]
    return {"covers": covers}


def _rpc_updateCover(s: WebSession, args: dict) -> dict:
    """手動の上書きの矩形 (`rect`) と置換語 (`text`) のどちらか以上を変える (Undo 可)。"""
    pg = s.page(args["fileIndex"], args["pageInFile"])
    el = _manual_cover(pg, args.get("elId"))
    rect = _parse_rect_arg(args, "rect", pg)
    text = _cover_text(args) if "text" in args else None
    if rect is None and text is None:
        raise ValueError("範囲か文字のどちらかを指定してください。")
    if text is not None:
        _check_visible(text, text_style.has_cover_box(el))
    font_size = _cover_font_size(
        rect or el.bbox,
        el.text if text is None else text,
        el.rotation,
        # 枠を引き直したら伸び率は捨てる (`UpdateCoverCommand`)
        el.stretch_x if rect is None else 1.0,
    )
    s.undo.push(UpdateCoverCommand(el, rect, text, font_size))
    return {}


# ---- 文字の編集 (文言と書体・大きさ・太さ・背景の四角) ----

_EDIT_SIZE_MIN = 4.0  # 手で決める文字の大きさの範囲 (pt)
_EDIT_SIZE_MAX = 72.0
_BOLD_WEIGHT = 700
_REGULAR_WEIGHT = 400
_BOLD_MIN_WEIGHT = 600  # これ以上を太字とみなす (`TextElement.bold` と同じ)
_EDIT_SCOPES = ("one", "page")
_NOT_EDITABLE = "この文字は直せません。画像の中の文字は「文字追加」で直してください。"
_NO_BOLD_FONT = "太字の無い書体の箇所が含まれています。"
_EMPTY_TEXT = "文字は空にできません。消すときは「削除」を使ってください。"
_BOX_LOCKED = "画像の上に描いた文字の四角は外せません。"
_NOT_REVERTABLE = "元の文字に戻せるのは、直した元の文字だけです。"


def _edit_target(pg: Page, el_id) -> TextElement:
    el = _find_text_element(pg, _int_arg(el_id))
    if el is None or not _edit_filter(pg)(el):
        raise ValueError(_NOT_EDITABLE)
    return el


def _same_word(pg: Page, el: TextElement) -> List[TextElement]:
    """`el` と文言が同じ編集対象 (自分を含む、ページの並び順)。空の上書きは自分だけ。"""
    if not el.text:
        return [el]
    can_edit = _edit_filter(pg)
    return [e for e in pg.elements if can_edit(e) and e.text == el.text]


def _rpc_textFontChoices(_s: WebSession, _args: dict) -> dict:
    """書体の選択肢。先頭は「元のフォント」(family=None)。bold = 太字を選べるか。"""
    head = {"family": None, "label": "元のフォント（既定）", "bold": True}
    rest = [
        {"family": f.family, "label": f.label, "bold": f.has_bold}
        for f in fonts.EDIT_FONTS
    ]
    return {"fonts": [head, *rest]}


def _rpc_editableText(s: WebSession, args: dict) -> dict:
    """編集欄に出す今の値。family / size / bold の None は「元のフォント」「自動」。
    origBoldAllowed = 元の書体で太字を選べるか (「元のフォント」の太字の可否)。"""
    pg = s.page(_int_arg(args["fileIndex"]), _int_arg(args["pageInFile"]))
    el = _edit_target(pg, args.get("elId"))
    ms = el.manual_style or ManualStyle()
    return {
        "elId": el.id,
        "text": el.text,
        "family": ms.family,
        "size": ms.size,
        "bold": None if ms.weight is None else ms.weight >= _BOLD_MIN_WEIGHT,
        "origBold": el.bold,
        # 「元のフォント」を選んだときに太字を選べるか (手の書体ではなく元の書体で決める)
        "origBoldAllowed": text_style.allows_bold(el, el.font_family),
        "sameCount": len(_same_word(pg, el)),
        "coverBox": text_style.has_cover_box(el),
        "coverBoxLocked": text_style.is_cover_box_locked(el),
        "canRevert": text_style.is_raw_edited(el),
    }


def _edit_changes(raw) -> dict:
    """``changes`` を検査して、渡された鍵だけの dict にする (クライアントの値は信用しない)。"""
    if not isinstance(raw, dict):
        raise ValueError("変更の指定が正しくありません。")
    out: dict = {}
    if "text" in raw:
        if not isinstance(raw["text"], str):
            raise ValueError("文言が文字列ではありません。")
        out["text"] = _cover_text(raw)
    if "family" in raw:
        family = raw["family"]
        if family is not None and (
            not isinstance(family, str) or fonts.edit_font(family) is None
        ):
            raise ValueError("書体の指定が正しくありません。")
        out["family"] = family
    if "size" in raw:
        size = raw["size"]
        if size is not None:
            if isinstance(size, bool) or not isinstance(size, (int, float)):
                raise ValueError("文字の大きさの指定が正しくありません。")
            if not _EDIT_SIZE_MIN <= size <= _EDIT_SIZE_MAX:
                raise ValueError("文字の大きさは 4〜72 pt で指定してください。")
            size = float(size)
        out["size"] = size
    if "bold" in raw:
        bold = raw["bold"]
        if bold is not None and not isinstance(bold, bool):
            raise ValueError("太字の指定が正しくありません。")
        out["bold"] = bold
    if "coverBox" in raw:
        out["coverBox"] = _bool_arg(raw, "coverBox", default=False)
    if not out:
        raise ValueError("変更する項目がありません。")
    return out


def _edited_style(el: TextElement, ch: dict) -> ManualStyle:
    """``ch`` にある項目だけを今の手の値へ重ねる。太さは ``bold`` を変えたときだけ書く
    (太字の無い書体で細く描くのは `text_style.draw_weight` が描くときに抑える)。"""
    old = el.manual_style or ManualStyle()
    family = ch["family"] if "family" in ch else old.family
    size = ch["size"] if "size" in ch else old.size
    weight = old.weight
    if "bold" in ch:
        bold = ch["bold"]
        weight = None if bold is None else (_BOLD_WEIGHT if bold else _REGULAR_WEIGHT)
        if bold is True and not text_style.allows_bold(el, family or el.font_family):
            raise ValueError(_NO_BOLD_FONT)
    return ManualStyle(family, size, weight)


def _text_edit(el: TextElement, ch: dict) -> TextEdit:
    """要素 1 つの編集後の値。置換文字の `font_size` などの元の値は書き換えない
    (辞書の照合が見るため)。上書きの文言を変えるときだけ大きさを計算し直す。"""
    style: Optional[ManualStyle] = _edited_style(el, ch)
    if text_style.is_raw_text(el) and style == ManualStyle():
        style = None  # 元の文字は、手の値が何も無ければ「直していない」に戻す
    new = dataclasses.replace(
        TextEdit.of(el), manual_style=style, cover_box=_edited_box(el, ch)
    )
    text = ch.get("text", el.text)
    if not text and not el.manual_cover:
        raise ValueError(_EMPTY_TEXT)
    has_box = ch.get("coverBox", text_style.has_cover_box(el))
    _check_visible(text, has_box)
    if "text" not in ch:
        return new
    if text_style.is_raw_text(el):
        return dataclasses.replace(new, text=text)
    source = el.dict_match.source if el.dict_match is not None else ""
    match = DictMatch(source=source, target=text)
    if not el.manual_cover:
        return dataclasses.replace(new, text=text, dict_match=match)
    size = _cover_font_size(el.bbox, text, el.rotation, el.stretch_x)
    return dataclasses.replace(
        new, text=text, original_text=text, dict_match=match, font_size=size
    )


def _edited_box(el: TextElement, ch: dict) -> Optional[bool]:
    """背景の四角の新しい値。既定と同じになる指定は None (既定) で持つ。"""
    if "coverBox" not in ch:
        return el.cover_box
    want = ch["coverBox"]
    if not want and text_style.is_cover_box_locked(el):
        raise ValueError(_BOX_LOCKED)
    plain = dataclasses.replace(el, cover_box=None)
    return None if text_style.has_cover_box(plain) == want else want


def _rpc_revertText(s: WebSession, args: dict) -> dict:
    """手で直した元の文字を、元の文言と書体へ戻す (Undo 可)。位置と拡大縮小は戻さない。

    行をつないだ文字は、つなぐ前の行へ戻す。先頭の行を先に手で直していたら、それも戻す。
    """
    pg = s.page(_int_arg(args["fileIndex"]), _int_arg(args["pageInFile"]))
    el = _edit_target(pg, args.get("elId"))
    if not text_style.is_raw_edited(el):
        raise ValueError(_NOT_REVERTABLE)
    s.undo.beginMacro()
    if text_style.is_joined_raw(el):
        s.undo.push(_unfold_command(pg, el))
    old = dataclasses.replace(
        TextEdit.of(el), text=el.original_text, manual_style=None, cover_box=None
    )
    s.undo.push(EditTextCommand(pg, [(el, old)]))
    s.undo.endMacro()
    return {}


def _rpc_editText(s: WebSession, args: dict) -> dict:
    """文字を手で直す (Undo 1 回で戻る)。``scope="page"`` は押した時点で
    選んだ要素と文言が同じ編集対象すべてへ、``changes`` にある項目だけを当てる。"""
    pg = s.page(_int_arg(args["fileIndex"]), _int_arg(args["pageInFile"]))
    el = _edit_target(pg, args.get("elId"))
    scope = args.get("scope")
    if scope not in _EDIT_SCOPES:
        raise ValueError("適用の範囲の指定が正しくありません。")
    ch = _edit_changes(args.get("changes"))
    targets = [el] if scope == "one" else _same_word(pg, el)
    # 全要素の値を先に求める。1 つでも弾かれたら何も変えない。
    edits = []
    for t in targets:
        part = ch
        locked = t is not el and text_style.is_cover_box_locked(t)
        if locked and ch.get("coverBox") is False:
            # まとめての適用では、四角を外せない文字の四角だけを飛ばす
            part = {k: v for k, v in ch.items() if k != "coverBox"}
        if part:
            edits.append((t, _text_edit(t, part)))
    s.undo.push(EditTextCommand(pg, edits))
    return {"count": len(edits)}


def _pages_touched(s: WebSession, cmd) -> List[dict]:
    """コマンドが触ったページを {fileIndex, pageInFile} に直す (画面の描き直し用)。"""
    out: List[dict] = []
    for pg in getattr(cmd, "pages", ()):
        for fi, d in enumerate(s.docs):
            for pi, cand in enumerate(d.pages):
                if cand is pg:
                    out.append({"fileIndex": fi, "pageInFile": pi})
    return out


def _rpc_undo(s: WebSession, _args: dict) -> dict:
    cmd = s.undo.undo() if s.undo.canUndo() else None
    return {"pages": _pages_touched(s, cmd)}


def _rpc_redo(s: WebSession, _args: dict) -> dict:
    cmd = s.undo.redo() if s.undo.canRedo() else None
    return {"pages": _pages_touched(s, cmd)}


# ---- 書き出しファイル名 (利用者の名前を整えるのはサーバだけ。画面に同じ規則を持たない) ----

_FILE_NAME_MAX = 116  # 利用者の名前の上限 (".pdf" を足して 120 文字)
_FILE_NAME_BAD = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]')
# Windows がファイル名に使わせない装置名 (大文字小文字を問わない)。
_RESERVED_NAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL"]
    + [f"COM{i}" for i in range(1, 10)]
    + [f"LPT{i}" for i in range(1, 10)]
)


def _trim_name(s: str) -> str:
    """前後の空白と末尾のピリオドを落とす (Windows は末尾のピリオドと空白を黙って消す)。"""
    s = s.strip()
    while s.endswith("."):
        s = s[:-1].rstrip()
    return s


def _clean_name(user: object, ext: str) -> str:
    """利用者の名前から拡張子 ``ext`` と使えない文字を除く。文字列でなければ空にする。"""
    if not isinstance(user, str):
        return ""
    s = _trim_name(user)  # 前後の空白で拡張子の判定を外さないよう、先に落とす
    if s.lower().endswith(ext):
        s = s[: -len(ext)]
    s = _trim_name(_FILE_NAME_BAD.sub("_", s))
    return _trim_name(s[:_FILE_NAME_MAX])


def _avoid_reserved(name: str) -> str:
    return "_" + name if name.upper() in _RESERVED_NAMES else name


# ---- 書き出し (SVG 文字列を返す。ファイル保存はブラウザの FSA が行う) ----


def _rpc_exportSvg(s: WebSession, args: dict) -> dict:
    """指定ページの SVG 文字列と推奨ファイル名を返す (annotate なし=書き出し用。``page_to_svg`` の docstring 参照)。

    ``clip`` があれば ``_fig<k>``、``grayscale`` なら ``_gray`` をファイル名に足す。
    Downloads でカラー版の ``_p<N>.svg`` と衝突させないため。利用者の名前 ``name`` は、
    ``nameAs`` が ``"file"`` ならそのままファイル名に、``"prefix"`` (既定) なら元ファイル名の
    代わりに使う。整えて空になる名前は無いものとして扱う。
    """
    fi = _int_arg(args["fileIndex"])
    pi = _int_arg(args["pageInFile"])
    d = s.doc(fi)
    pg = s.page(fi, pi)
    grayscale = bool(args.get("grayscale"))
    clip = _parse_clip(args, pg)
    name_as = args.get("nameAs", "prefix")
    if name_as not in ("file", "prefix"):
        raise ValueError(f"nameAs の指定が正しくありません: {name_as}")
    user = _clean_name(args.get("name"), ".svg")
    name = f"{user or Path(d.source_path).stem}_p{pi + 1}"
    if clip is not None:
        name += f"_fig{_int_arg(args.get('figIndex', 1))}"
    if grayscale:
        name += "_gray"
    if user and name_as == "file":
        name = _avoid_reserved(user)
    report = ExportReport()
    svg = page_to_svg(pg, grayscale=grayscale, clip=clip, report=report)
    return {"svg": svg, "name": name + ".svg", "coverFallback": report.cover_fallback}


# ---- ZIP 集約 (複数 SVG の一括保存) ----


def _unique_entry_name(name: str, used: set[str]) -> str:
    """ZIP 内で一意なエントリ名を返し、``used`` へ登録する。

    推奨ファイル名は ``<元ファイル名>_pN.svg`` なので、**同名の PDF を複数選ぶと名前が
    丸ごと重なる**。``zipfile`` は同名エントリを警告だけで受け入れてしまい、展開時に
    片方が失われるため、拡張子の手前へ ``_2`` から始まる連番を足して避ける。
    """
    if name not in used:
        used.add(name)
        return name
    stem, dot, ext = name.rpartition(".")
    if not dot:  # 拡張子が無い名前は末尾へ足す
        stem, ext = name, ""
    suffix = "." + ext if dot else ""
    n = 2
    while f"{stem}_{n}{suffix}" in used:
        n += 1
    unique = f"{stem}_{n}{suffix}"
    used.add(unique)
    return unique


def _rpc_zipEntries(_s: WebSession, args: dict) -> dict:
    """``{name, text}`` のリストを ZIP 1 本へ固め base64 で返す。

    複数 SVG を個別ダウンロードすると N 回の保存が走り、Edge の連続ダウンロード確認にも
    阻まれるため、標準ライブラリ ``zipfile`` でサーバ側集約する (追加依存なし)。進捗表示の
    ため SVG 変換自体はクライアントが ``exportSvg`` をページごとに呼び、集めた結果だけを
    ここへ渡す (ローカル HTTP なので往復コストは無視できる)。

    利用者の名前 ``name`` があれば、整えた ZIP のファイル名を ``name`` で返す
    (``grayscale`` なら ``_gray`` を挟む)。無ければ返さず、画面が既定の名前を付ける。
    """
    entries = args.get("entries") or []
    buf = io.BytesIO()
    used: set[str] = set()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for e in entries:
            zf.writestr(_unique_entry_name(str(e["name"]), used), str(e["text"]))
    res = {
        "zipBase64": base64.b64encode(buf.getvalue()).decode("ascii"),
        "count": len(entries),
    }
    user = _clean_name(args.get("name"), ".svg")
    if user:
        res["name"] = user + ("_gray_svg.zip" if args.get("grayscale") else "_svg.zip")
    return res


# ---- PDF 書き出し (開始 -> ページ追加 -> 完了。PDF はサーバの一時フォルダに置く) ----
#
# PDF はブラウザから送り返させない (RPC の本文上限 `server.MAX_RPC_BYTES` を超えるため)。
# 1 回の `exportPdfAdd` は `server.lock` を握ったまま書くので、件数を絞って他の RPC を
# 長く待たせない。

_PDF_ITEMS_MAX = 200  # 1 回の exportPdfAdd で受け付けるページの数


def _pdf_file_name(user: Optional[str], stem: str, grayscale: bool) -> str:
    """書き出す PDF のファイル名。利用者の名前を整え、空なら ``<stem>_抽出`` にする。"""
    name = _clean_name(user, ".pdf")
    if not name:
        name = _clean_name(f"{stem}_抽出_gray" if grayscale else f"{stem}_抽出", ".pdf")
    return _avoid_reserved(name) + ".pdf"


def _pdf_job_arg(s: WebSession, args: dict) -> _PdfJob:
    """``args["jobId"]`` が今の仕事を指すことを確かめて返す。"""
    job = s.pdf_job
    if job is None or args.get("jobId") != job.job_id:
        raise ValueError("PDF の書き出しが見つかりません。もう一度書き出してください。")
    return job


def _rpc_exportPdfBegin(s: WebSession, args: dict) -> dict:
    """PDF 書き出しの仕事を始める。前の仕事は捨てる。"""
    s.drop_pdf_job()
    folder = Path(tempfile.mkdtemp(prefix="pdf-export-", dir=config.run_tmp_dir()))
    s.pdf_job = _PdfJob(uuid.uuid4().hex, bool(args.get("grayscale")), folder)
    return {"jobId": s.pdf_job.job_id}


def _pdf_items_arg(args: dict) -> list:
    items = args.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= _PDF_ITEMS_MAX:
        raise ValueError(
            f"書き出すページの指定が正しくありません（1〜{_PDF_ITEMS_MAX} 件）。"
        )
    for it in items:
        if not isinstance(it, dict):
            raise ValueError("書き出すページの指定が正しくありません。")
    return items


def _pdf_file_arg(s: WebSession, job: _PdfJob, args: dict) -> int:
    """``fileIndex`` を確かめる。書きかけの別ファイルや、書き終えたファイルへの追加は誤り。"""
    fi = _int_arg(args.get("fileIndex"))
    if not 0 <= fi < len(s.docs):
        raise ValueError(f"ファイルの指定が正しくありません: {fi}")
    if job.file_index is not None and fi != job.file_index:
        raise ValueError("前のファイルを書き終える前に、別のファイルが指定されました。")
    if job.file_index is None and fi in job.used_files:
        raise ValueError("書き終えたファイルが、もう一度指定されました。")
    return fi


def _rpc_exportPdfAdd(s: WebSession, args: dict) -> dict:
    """1 つの元ファイルのページを PDF へ足す。``last`` でそのファイルの PDF を書き終える。

    同じファイルの続きは同じ書き手へ足す。ページの指定は全件を描画命令にしてから足すので、
    途中の指定が誤っていれば 1 ページも足さない。``pages`` と ``coverFallback`` はこの回の分。
    ``name`` は ``last`` の回だけ読み、名前を決めるのは元ファイルの本数が分かる
    ``exportPdfEnd`` (2 本以上なら既定の名前)。
    """
    job = _pdf_job_arg(s, args)
    fi = _pdf_file_arg(s, job, args)
    items = _pdf_items_arg(args)
    if job.pages + len(items) > pdf_engine.MAX_PAGES:
        raise ValueError(
            f"1 つの PDF に書き出せるのは {pdf_engine.MAX_PAGES} ページまでです。"
        )
    report = ExportReport()
    specs = []
    for it in items:
        pi = _int_arg(it.get("pageInFile"))
        if not 0 <= pi < len(s.doc(fi).pages):
            raise ValueError(f"ページの指定が正しくありません: {pi + 1}")
        pg = s.page(fi, pi)
        clip = _parse_clip(it, pg)
        specs.append(
            page_to_pdf_spec(pg, grayscale=job.grayscale, clip=clip, report=report)
        )
    if job.writer is None:
        job.writer = PdfWriter(pdf_fonts.font_bytes)
        job.file_index = fi
        job.used_files.add(fi)
    path = job.folder / f"{len(job.done)}.pdf"
    try:
        job.writer.add_pages(specs)
        if args.get("last"):
            job.writer.finish(path)
    except Exception:
        # 書きかけの書き手は中身が半端なので、仕事ごと捨てる (残すと続きを足せてしまう)。
        s.drop_pdf_job()
        raise
    job.pages += len(specs)
    if args.get("last"):
        job.writer.close()
        job.writer = None
        job.file_index = None
        job.pages = 0
        name = args.get("name")
        stem = Path(s.doc(fi).source_path).stem
        job.done.append((path, stem, name if isinstance(name, str) else None))
    return {"pages": len(specs), "coverFallback": report.cover_fallback}


def _rpc_exportPdfEnd(s: WebSession, args: dict) -> dict:
    """書き終えた PDF を返して仕事を終える。1 本ならその PDF、複数なら ZIP。"""
    job = _pdf_job_arg(s, args)
    if job.writer is not None or not job.done:
        raise ValueError("PDF の書き出しが終わっていません。")
    try:
        if len(job.done) == 1:
            path, stem, user = job.done[0]
            data = path.read_bytes()
            name = _pdf_file_name(user, stem, job.grayscale)
        else:
            buf = io.BytesIO()
            used: set[str] = set()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for path, stem, _user in job.done:
                    entry = _pdf_file_name(None, stem, job.grayscale)
                    zf.write(path, _unique_entry_name(entry, used))
            data = buf.getvalue()
            name = "pdf_export_gray.zip" if job.grayscale else "pdf_export.zip"
        count = len(job.done)
    finally:
        s.drop_pdf_job()
    return {
        "base64": base64.b64encode(data).decode("ascii"),
        "name": name,
        "count": count,
    }


def _rpc_exportPdfAbort(s: WebSession, args: dict) -> dict:
    """途中の失敗・取り消しで仕事を捨てる。``jobId`` が今の仕事でなければ何もしない。"""
    if s.pdf_job is not None and args.get("jobId") == s.pdf_job.job_id:
        s.drop_pdf_job()
    return {}


# ---- 辞書 JSON (文字列ベース。ファイル保存/読込はブラウザの FSA が行う) ----


def _rpc_dictJson(s: WebSession, _args: dict) -> dict:
    """現在の辞書を共有用 JSON 文字列 (実体ファイルと同形式) で返す。"""
    data = [
        {
            "source": m.source_raw,
            "target": m.target,
            "enabled": m.enabled,
            "joined": m.joined,
        }
        for m in s.store.all()
    ]
    return {"json": json.dumps(data, ensure_ascii=False, indent=2), "count": len(data)}


def _rpc_dictImportJson(s: WebSession, args: dict) -> dict:
    """JSON 文字列から辞書を取り込む。取り込み件数・捨てた件数と一覧を返す。

    件数上限を超える取り込みは `import_json` が `ValueError` を投げ、dispatch 経由で
    `{ok:false, error}` として利用者へ出る (黙って一部だけ取り込まない)。
    """
    text = args.get("json") or ""
    fd, tmp = tempfile.mkstemp(suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        result = s.store.import_json(Path(tmp))
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    payload = _dict_payload(s)
    payload["imported"] = result.imported
    payload["skipped"] = result.skipped
    return payload


# `parsePages` 1 回で解析する量の上限。画面は応答を受けるたびに次を頼むので、1 回を短く
# 保つほどクリックや表示の RPC が待たされない (RPC は `server.lock` の中で 1 本ずつ走る)。
# 会社 PC の実測で 1 ページ平均 8 ms・最大 35 ms (PyMuPDF の処理のみ)。
_PARSE_BUDGET_SEC = 0.15
_PARSE_MAX_PAGES = 50


def _find_doc_by_id(s: WebSession, file_id: int) -> Tuple[int, Optional[Document]]:
    for fi, d in enumerate(s.docs):
        if d.file_id == file_id:
            return fi, d
    return -1, None


def _parsed_page_info(s: WebSession, pi: int, pg: Page) -> dict:
    """`parsePages` の応答の 1 ページ分。`state` の各列の同じ位置と同じ値を返す。"""
    return {
        "pageInFile": pi,
        "matches2": list(s.match_counts(pg)),
        "edits3": list(_page_edit_counts(pg)),
        "scanned": bool(pg.is_scanned),
        "moveBlocked": _move_blocked(pg),
    }


def _rpc_parsePages(s: WebSession, args: dict) -> dict:
    """未解析のページを先頭から順に、時間の予算か件数の上限まで解析し、その件数を返す。

    画面は応答を受けるたびに次を頼み、全ページの解析を少しずつ進める。少なくとも 1 ページは
    解析する (予算が小さくても進むように)。ファイルは一覧の番号でなく固定の `fileId` で
    指す (解析の途中で別のファイルを外すと番号がずれるため)。見つからなければ `missing`。
    """
    file_id = _int_arg(args["fileId"])
    fi, d = _find_doc_by_id(s, file_id)
    if d is None:
        return {"fileId": file_id, "missing": True}
    start = time.perf_counter()
    infos = []
    for pi, pg in enumerate(d.pages):
        if pg.parsed:
            continue
        if infos and (
            len(infos) >= _PARSE_MAX_PAGES
            or time.perf_counter() - start >= _PARSE_BUDGET_SEC
        ):
            break
        infos.append(_parsed_page_info(s, pi, s.ensure_parsed(d, pi)))
    return {
        "fileId": file_id,
        "fileIndex": fi,
        "parsed": sum(1 for pg in d.pages if pg.parsed),
        "total": len(d.pages),
        "pages": infos,
    }


# メソッド名 → 関数。load (アップロード) は server.py が、ファイル保存はブラウザが扱う。
_HANDLERS: Dict[str, Callable[[WebSession, dict], dict]] = {
    "parsePages": _rpc_parsePages,
    "state": _rpc_state,
    "figureCandidates": _rpc_figureCandidates,
    "pageSvg": _rpc_pageSvg,
    "planPage": _rpc_planPage,
    "removedList": _rpc_removedList,
    "dictList": _rpc_dictList,
    "dictAdd": _rpc_dictAdd,
    "dictDelete": _rpc_dictDelete,
    "dictSuggest": _rpc_dictSuggest,
    "dictJson": _rpc_dictJson,
    "dictImportJson": _rpc_dictImportJson,
    "exportSvg": _rpc_exportSvg,
    "zipEntries": _rpc_zipEntries,
    "exportPdfBegin": _rpc_exportPdfBegin,
    "exportPdfAdd": _rpc_exportPdfAdd,
    "exportPdfEnd": _rpc_exportPdfEnd,
    "exportPdfAbort": _rpc_exportPdfAbort,
    "setSuggestJoin": _rpc_setSuggestJoin,
    "reapplyDict": _rpc_reapplyDict,
    "reapplyDictPage": _rpc_reapplyDictPage,
    "revertDictMatch": _rpc_revertDictMatch,
    "applyDictMatch": _rpc_applyDictMatch,
    "applyDelete": _rpc_applyDelete,
    "restoreElements": _rpc_restoreElements,
    "deleteRegion": _rpc_deleteRegion,
    "selectRegion": _rpc_selectRegion,
    "moveElements": _rpc_moveElements,
    "scaleElements": _rpc_scaleElements,
    "reflowText": _rpc_reflowText,
    "copyElements": _rpc_copyElements,
    "cutElements": _rpc_cutElements,
    "pasteElements": _rpc_pasteElements,
    "clearClipboard": _rpc_clearClipboard,
    "removeFile": _rpc_removeFile,
    "addBorder": _rpc_addBorder,
    "borderList": _rpc_borderList,
    "updateBorder": _rpc_updateBorder,
    "addCover": _rpc_addCover,
    "coverList": _rpc_coverList,
    "updateCover": _rpc_updateCover,
    "textFontChoices": _rpc_textFontChoices,
    "editableText": _rpc_editableText,
    "editText": _rpc_editText,
    "revertText": _rpc_revertText,
    "editedList": _rpc_editedList,
    "undo": _rpc_undo,
    "redo": _rpc_redo,
}


def dispatch(session: WebSession, method: str, args: Optional[dict]) -> dict:
    """純粋メソッドを実行して結果 dict を返す。未知メソッドは KeyError。"""
    handler = _HANDLERS[method]
    return handler(session, args or {})
