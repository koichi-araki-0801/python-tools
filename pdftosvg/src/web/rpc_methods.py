"""画面から呼ばれる関数 (RPC) の一覧と、状態・ページの表示・手順 2 の辞書・ページの解析。

HTTP の受け答えは ``server.py`` が行い、`dispatch` が名前から関数を選ぶ。各 ``_rpc_*`` 関数は
引数の dict を受け取り、JSON にできる dict を返す。ほかの手順の関数は次のファイルにある。

- ``rpc_edit.py``: 手順 3「選んで編集」
- ``rpc_export.py``: 手順 4「書き出し」
- ``rpc_common.py``: 共有する状態と引数の検査
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from dictionary import apply as dict_apply
from export.svg_exporter import ExportReport, page_to_svg
from model import text_style
from model.document import Document, Page
from model.elements import DictMatch, RectElement, TextElement
from model.figure_detect import detect_stewardship_figure
from model.text_wrap import element_overflow, normalize_newlines

from web import rpc_edit, rpc_export
from web.commands import ReplaceTextCommand
from web.rpc_common import (
    WebSession,
    edit_filter,
    find_text_element,
    has_ocr_layer,
    int_arg,
    is_move_blocked,
    live_texts,
    page_location,
    parse_clip,
    unfold_command,
)

_log = logging.getLogger("pdftosvg")


def _folded_ids(page: Page) -> set:
    """辞書の置換か行のつなぎで隠した後続行の id。利用者が削除したものではないので
    「削除した要素」から除く (`_rpc_removedList` と `_page_edit_counts` が共有する)。"""
    folded = set()
    for el in page.elements:  # 隠している行ごと消した文字も見る
        if isinstance(el, TextElement) and el.dict_revert is not None:
            folded.update(el.dict_revert.extra_ids)
    return folded


def _raw_edited(page: Page) -> List[TextElement]:
    """手で直した元の文字 (未削除)。"""
    return [e for e in live_texts(page) if text_style.is_raw_edited(e)]


def _page_edit_counts(page: Page) -> Tuple[int, int, int, int, int]:
    """手順 3 のページ件数 `[削除, 枠線, 文字追加, 文字修正]` と、回した角度。件数は `removedList` /
    `borderList` / `coverList` / `editedList` と同じ述語で数える。"""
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
    return removed, borders, covers, len(_raw_edited(page)), page.turn


def _human_size(n: int) -> str:
    if n >= 1024 * 1024:
        return f"{n / 1024 / 1024:.1f} MB"
    if n >= 1024:
        return f"{n / 1024:.0f} KB"
    return f"{n} B"


def _clipboard_payload(s: WebSession) -> Optional[dict]:
    clip = s.clipboard
    loc = clip and page_location(s, clip.file_id, clip.page)
    if not loc:
        return None
    return {
        "kind": clip.kind,
        "fileIndex": loc[0],
        "pageInFile": loc[1],
        "elIds": list(clip.ids),
    }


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
                "size": _human_size(d.byte_size),
            }
        )
        for pi, pg in enumerate(d.pages):
            pages.append({"fileIndex": fi, "pageInFile": pi})
            parsed.append(pg.parsed)
            if not pg.parsed:
                # 未解析のページは件数 0 として返す (ここで解析すると大きな PDF で待たせる)。
                # 画面は `parsePages` の応答でこの位置を書き換える。
                matches2.append([0, 0])
                edits3.append([0, 0, 0, 0, 0])
                scanned.append(False)
                move_blocked.append(False)
                continue
            # 手順 2: ページごとの置換済み・未置換の件数。手順 3: 削除・枠線・
            # 文字追加・文字修正の件数。
            # クライアントはページの確認状態を持たず、レール・右パネル・まとめをこの数から描く。
            matches2.append(list(s.match_counts(pg)))
            edits3.append(list(_page_edit_counts(pg)))
            # 手順2 の「置換対象外」: 文字要素を持たない純スキャンページ。辞書は構造的に
            # 当たらないので、クライアントはレールから外し全ページ該当なら手順 2 ごと省略する。
            # 不可視 OCR 文字のページは `is_scanned` ではない (辞書が当たりうる) ので含めない。
            scanned.append(bool(pg.is_scanned))
            move_blocked.append(is_move_blocked(pg))
    total = len(pages)
    # suggestJoin は state には含めない (クライアントの読者は
    # files/pages/total/matches2/edits3/scanned のみ。辞書設定は dictList 側ペイロードが正)。
    return {
        "files": files,
        "pages": pages,
        # 切り取り・コピーの置き場 (無ければ None)。位置は今の並びで引き直した値。
        "clipboard": _clipboard_payload(s),
        "matches2": matches2,
        "edits3": edits3,
        "scanned": scanned,
        # 手順 3 の「選んで編集」を使えないページ (スキャン画像・OCR 層つき)。`pages` と同じ順。
        "moveBlocked": move_blocked,
        # ページごとの解析済みの印 (`pages` と同じ順)。
        "parsed": parsed,
        "total": total,
        # 要素数の資源上限に当たって抽出を打ち切ったページ数 (`engine/pdf_engine.py`)。
        # 欠落を無言にしないための通知経路で、`app.js` の `reloadState` が出す。
        "truncated": sum(1 for d in s.docs for pg in d.pages if pg.truncated),
        # 解析で例外が出て、白紙にしたページ数 (`Page.failed`)。
        "failedPages": sum(1 for d in s.docs for pg in d.pages if pg.failed),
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
        "ocrPages": sum(1 for d in s.docs for pg in d.pages if has_ocr_layer(pg)),
        # ToUnicode の無いフォントの文字を戻せなかったページ数 (`Page.unreadable_text`)。
        # 化けた文字が残るので、`truncated` と同じ通知経路で必ず伝える。
        "unreadableText": sum(
            1 for d in s.docs for pg in d.pages if pg.unreadable_text
        ),
        # 表示できる形にできなかった画像のあるページ数 (`Page.unshown_images`)。
        "unshownImages": sum(1 for d in s.docs for pg in d.pages if pg.unshown_images),
    }


def _rpc_figureCandidates(s: WebSession, args: dict) -> dict:
    """指定ページのスチュワードシップ図の候補矩形 (0 または 1 件)。

    検出の想定外例外はページ単位で握って候補なしにする (1 ページで全体を止めない)。
    """
    pg = s.page(int_arg(args["fileIndex"]), int_arg(args["pageInFile"]))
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
        clip=parse_clip(args, pg),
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

    動かせないページ (`is_move_blocked`) では、見えている字の多くが画像なので、置換した文字と
    手で置いた文字だけにする。
    """
    can_edit = edit_filter(pg)
    return [e.id for e in pg.elements if can_edit(e)]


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
    # 連結済みテキストの下に元の 2 行目が再表示され、箇所単位の戻し (dict_revert) と食い違う。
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
    pg = s.page(int_arg(args["fileIndex"]), int_arg(args["pageInFile"]))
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
        "name": s.store.name,
        "unsaved": s.store.unsaved,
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
    s.store.delete(int_arg(args["id"]))
    return _dict_payload(s)


def _rpc_dictSuggest(s: WebSession, args: dict) -> dict:
    """クリックした文字要素から辞書「元の語」候補を返す。

    `suggest_join` が ON のとき、折返しで複数行に分かれた 1 文 (セル) はマッチャと
    同じ束ね方で連結した文字列を返すため、クリック 1 回で文全体を取り込める。
    `joined` は連結したかの印で、フロントが登録時にエントリの連結由来として渡し返す。
    OFF・単独行は当該行の文字列。
    対象が無ければ空文字 (クライアントはクリック行の textContent にフォールバック)。
    """
    pg = s.page(int_arg(args["fileIndex"]), int_arg(args["pageInFile"]))
    el = find_text_element(pg, int_arg(args["elId"]))
    if el is None:
        return {"source": "", "joined": False}
    source, joined = dict_apply.joined_candidate(pg, el, join_wrapped=s.suggest_join)
    return {"source": source, "joined": joined}


def _rpc_setSuggestJoin(s: WebSession, args: dict) -> dict:
    s.suggest_join = bool(args.get("value", False))
    return {"suggestJoin": s.suggest_join}


def _apply_plans(s: WebSession, plans: List[tuple]) -> dict:
    """(ページ, 置換) の並びを 1 Undo マクロで適用し {count, warnings} を返す。"""
    warnings = 0
    with s.undo.macro():
        for pg, rep in plans:
            match = DictMatch(source=rep.source, target=rep.target)
            s.undo.push(
                ReplaceTextCommand(pg, rep.element, match, rep.extras, rep.layout)
            )
            if rep.warning:  # 置換語が元の枠 (幅・高さ) を超える恐れ
                warnings += 1
                _log.warning(
                    "辞書置換 枠超過 (%s): %r → %r", rep.warning, rep.source, rep.target
                )
    return {"count": len(plans), "warnings": warnings}


def _rpc_reapplyDict(s: WebSession, _args: dict) -> dict:
    """全ファイル・全ページに辞書を適用 (Undo 可・1 マクロ)。置換件数を返す。"""
    plans = []
    for _fi, _pi, pg in s.all_pages():
        dict_apply.detect_headers(pg)  # 確認一覧の「ヘッダ/本文」表示 (loc) 用
        plans += [(pg, rep) for rep in dict_apply.plan_replacements(pg, s.store)]
    return _apply_plans(s, plans)


def _rpc_reapplyDictPage(s: WebSession, args: dict) -> dict:
    """指定ページにのみ辞書を適用 (Undo 可・1 マクロ)。置換件数を返す。"""
    pg = s.page(int_arg(args["fileIndex"]), int_arg(args["pageInFile"]))
    dict_apply.detect_headers(pg)  # 確認一覧の「ヘッダ/本文」表示 (loc) 用
    plans = [(pg, rep) for rep in dict_apply.plan_replacements(pg, s.store)]
    return _apply_plans(s, plans)


def _rpc_revertDictMatch(s: WebSession, args: dict) -> dict:
    """辞書置換を 1 箇所だけ置換前へ戻す (Undo 可)。復元情報が無ければ no-op。
    戻しはその場限りで、次に適用するとまた置換される (恒久除外のフラグは持たない)。"""
    pg = s.page(int_arg(args["fileIndex"]), int_arg(args["pageInFile"]))
    el = find_text_element(pg, int_arg(args["elId"]))
    if el is None or el.dict_revert is None:
        return {"reverted": False}
    s.undo.push(unfold_command(pg, el))
    return {"reverted": True}


def _rpc_applyDictMatch(s: WebSession, args: dict) -> dict:
    """指定要素 1 件だけ辞書を当てる (Undo 可・1 マクロ)。候補でなければ no-op。"""
    pg = s.page(int_arg(args["fileIndex"]), int_arg(args["pageInFile"]))
    el_id = int_arg(args["elId"])
    plans = [
        (pg, rep)
        for rep in dict_apply.plan_replacements(pg, s.store)
        if rep.element.id == el_id
    ]
    return _apply_plans(s, plans)


def _rpc_removeFile(s: WebSession, args: dict) -> dict:
    """追加済み PDF を 1 つ一覧から取り除く。Undo 履歴は外した文書の要素を参照する
    ため無効化する (アップロードと同方針)。クライアントは直後に state を取り直す。"""
    fi = int_arg(args["fileIndex"])
    if 0 <= fi < len(s.docs):
        s.undo.clear()
        s.remove_document(fi)
    return {}


# ---- 辞書のファイルとの受け渡し (保存と読み込みはブラウザが行う) ----
def _rpc_dictJson(s: WebSession, _args: dict) -> dict:
    """今の辞書を、ファイルに保存する JSON の文字列で返す。"""
    data = [
        {
            "source": m.source_raw,
            "target": m.target,
            "enabled": m.enabled,
            "joined": m.joined,
        }
        for m in s.store.all()
    ]
    s.store.mark_saved()
    text = json.dumps(data, ensure_ascii=False, indent=2)
    return {**_dict_payload(s), "json": text, "count": len(data)}


_DICT_NAME_MAX = 255


def _rpc_dictImportJson(s: WebSession, args: dict) -> dict:
    """ファイルの中身 `json` を辞書に取り込む。取り込んだ件数・捨てた件数と一覧を返す。

    `mode` は、今の辞書を入れ替える ("replace") か、足す ("add") か。
    """
    mode = args.get("mode")
    if mode not in ("replace", "add"):
        raise ValueError("辞書の取り込み方の指定が正しくありません。")
    name = str(args.get("name") or "")[:_DICT_NAME_MAX]
    result = s.store.import_json(str(args.get("json") or ""), mode, name)
    counts = {"imported": result.imported, "skipped": result.skipped}
    return {**_dict_payload(s), **counts}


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
        "moveBlocked": is_move_blocked(pg),
    }


def _rpc_parsePages(s: WebSession, args: dict) -> dict:
    """未解析のページを先頭から順に、時間の予算か件数の上限まで解析し、その件数を返す。

    画面は応答を受けるたびに次を頼み、全ページの解析を少しずつ進める。少なくとも 1 ページは
    解析する (予算が小さくても進むように)。ファイルは一覧の番号でなく固定の `fileId` で
    指す (解析の途中で別のファイルを外すと番号がずれるため)。見つからなければ `missing`。
    """
    file_id = int_arg(args["fileId"])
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


# 画面から呼ぶ名前 -> 関数。PDF の読み込みは server.py が、ファイルの保存はブラウザが行う。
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
    "setSuggestJoin": _rpc_setSuggestJoin,
    "reapplyDict": _rpc_reapplyDict,
    "reapplyDictPage": _rpc_reapplyDictPage,
    "revertDictMatch": _rpc_revertDictMatch,
    "applyDictMatch": _rpc_applyDictMatch,
    "removeFile": _rpc_removeFile,
    "editedList": _rpc_editedList,
    **rpc_edit.HANDLERS,
    **rpc_export.HANDLERS,
}


def dispatch(session: WebSession, method: str, args: Optional[dict]) -> dict:
    """純粋メソッドを実行して結果 dict を返す。未知メソッドは KeyError。"""
    handler = _HANDLERS[method]
    return handler(session, args or {})
