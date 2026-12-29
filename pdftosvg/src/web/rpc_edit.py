"""手順 3「選んで編集」の RPC: 削除・移動・拡大縮小・貼り付け・枠線・文字の編集・元に戻す。

引数を検査し、`web/commands.py` の操作を作って `s.undo.push` に渡す。書き換えは操作の側で行う。
"""

from __future__ import annotations

import copy
import dataclasses
import math
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

from engine import pdf_engine
from model import cell_frame, fonts, region_cut, text_style
from model.document import Page
from model.elements import (
    DictMatch,
    Element,
    ManualStyle,
    Rect,
    RectElement,
    TextElement,
    cover_origin,
    local_box,
    new_element_id,
    sanitize_color,
    sanitize_text,
)
from model.text_wrap import cover_line_count, normalize_newlines

from web.commands import (
    AddElementsCommand,
    ChangeCommand,
    DeleteCommand,
    EditTextCommand,
    ExplodeRuleCommand,
    MoveCommand,
    RestoreCommand,
    ScaleCommand,
    TransferCommand,
    TrimRuleCommand,
    UnfollowCommand,
    UpdateBorderCommand,
    UpdateCoverCommand,
    clone_for_paste,
    fit_move,
    pinned_axes,
)
from web.reflow import ReflowCommand, can_reflow, fit_width
from web.rotate import RotateCommand, RotatePageCommand, picked_turn
from web.rpc_common import (
    Clipboard,
    WebSession,
    edit_filter,
    find_text_element,
    hidden_lines,
    id_set_arg,
    int_arg,
    is_move_blocked,
    page_arg,
    parse_areas,
    parse_rect_arg,
    unfold_command,
)


# ---- 編集 ----
def _rpc_applyDelete(s: WebSession, args: dict) -> dict:
    pg = page_arg(s, args)
    ids = id_set_arg(args)
    els = [e for e in pg.elements if e.id in ids and not e.deleted]
    if els:
        s.undo.push(DeleteCommand(pg, els))
        _drop_cut(s, pg)
    return {}


def _push_if_changed(s: WebSession, cmd: ChangeCommand) -> None:
    """値が 1 つも変わらない編集は積まない。積むと、次の Ctrl+Z が何も起きないように見える。"""
    if not cmd.changes_nothing():
        s.undo.push(cmd)


def _drop_cut(s: WebSession, pg: Page) -> None:
    """切り取り待ちの要素が 1 つも残っていなければ、置き場を空にする (残りがあれば、それは貼れる)。"""
    clip = s.clipboard
    if clip is None or clip.kind != "cut" or clip.page is not pg:
        return
    if not any(e.id in clip.ids for e in pg.live_elements()):
        s.clipboard = None


def _rpc_restoreElements(s: WebSession, args: dict) -> dict:
    """削除一覧の行ごとの「戻す」。指定要素だけを再表示する (Undo 可)。

    グローバルな ``undo`` は直近 1 件しか戻せず、複数回に分けて削除した後や別ページで
    削除した後に押すと無関係な操作を取り消す。要素 id で対象を固定する。
    """
    pg = page_arg(s, args)
    ids = id_set_arg(args)
    els = [e for e in pg.elements if e.id in ids and e.deleted]
    if els:
        s.undo.push(RestoreCommand(pg, els))
    return {}


_TOO_MANY_RULES = (
    "線が多すぎて、囲んだ分だけを切れません。"
    "「線や図形も消す」のチェックを外すと、文字だけを消せます。"
)


# 囲んだ分を切り取る線: (元の要素, 差し替える片の並び, そのうち範囲の中の片)
_RegionCut = Tuple[Element, List[Element], List[Element]]


def _cut_through(s: WebSession, pg: Page, rect: Rect) -> Tuple[List[_RegionCut], int]:
    """範囲削除で、範囲からはみ出す線を境目で切る計画と、切らずに残す「枠線」の枠の数。

    ページは書き換えない。切り取り待ちの線は切らない (切ると貼り付けで見つからない)。
    """
    cuts: List[_RegionCut] = []
    kept = 0
    pending = _cut_pending(s, pg)
    for el in pg.live_elements():
        if isinstance(el, TextElement) or el.id in pending:
            continue
        if not rect.picks(el.bbox) or rect.contains(el.bbox):
            continue
        cut = region_cut.cut_out(el, [rect], new_element_id)
        if cut is None:
            kept += 1
        elif cut[0]:
            pieces, [inside] = cut
            cuts.append((el, pieces, inside))
    return cuts, kept


def _is_swept(el: Element, rect: Rect, text_only: bool) -> bool:
    """範囲削除で丸ごと消す要素か。文字は少しでもかかれば、ほかは範囲に丸ごと入れば消す。"""
    if isinstance(el, TextElement):
        return rect.picks(el.bbox)
    return not text_only and rect.contains(el.bbox)


def _rpc_deleteRegion(s: WebSession, args: dict) -> dict:
    """ドラッグした矩形の中を消す (範囲削除)。文字は、少しでもかかれば消す。

    ``textOnly`` (省略時 true) が true なら、文字 (TextElement) だけを消す。false なら、線・図形・画像も
    消すが、範囲の外は変えない。矩形に丸ごと入るものは消し、はみ出す線は囲んだ分だけを切り取り
    (`region_cut.cut_out`)、はみ出す塗りと画像は残す (ページの背景やスキャン画像を失わないため)。
    はみ出す「枠線」の枠も残し (後から太さを変えられるように)、その数を ``kept`` で返す。
    """
    pg = page_arg(s, args)
    rect = parse_rect_arg(args, "rect", pg, inside_page=False)
    if rect is None:
        raise ValueError("範囲を指定してください。")
    text_only = _bool_arg(args, "textOnly", default=True)
    cuts, kept = ([], 0) if text_only else _cut_through(s, pg, rect)
    explode = [(el, pieces) for el, pieces, _inside in cuts]
    if cuts and not _fits(pg, _FramePlan(explode=explode)):
        raise ValueError(_TOO_MANY_RULES)
    gone = [e for e in pg.live_elements() if _is_swept(e, rect, text_only)]
    gone += [piece for _el, _pieces, inside in cuts for piece in inside]
    if gone:
        with s.undo.macro():
            for el, pieces in explode:
                s.undo.push(ExplodeRuleCommand(pg, el, pieces))
            s.undo.push(DeleteCommand(pg, gone))
        _drop_cut(s, pg)
    return {"deleted": len(gone), "kept": kept}


def _movable_page(s: WebSession, args: dict) -> Page:
    pg = page_arg(s, args)
    if is_move_blocked(pg):
        raise ValueError("スキャンした画像のページでは、文字や線を動かせません。")
    return pg


def _selected_elements(pg: Page, args: dict) -> List[Element]:
    """画面で選んだ要素 (`elIds`)。1 つも無いか、消えた要素が混ざっていれば `ValueError`。

    ページの重なり順に返す。動かすときは渡した順に前へ重ねるので、選んだ順のままだと、同じ `z` の
    塗りと枠線が入れ替わる。
    """
    ids = id_set_arg(args)
    els = [e for e in pg.live_elements() if e.id in ids]
    if not ids or len(els) != len(ids):
        raise ValueError("対象の要素が見つかりません。")
    return els


def _union_bbox(els) -> Optional[Rect]:
    return Rect.around([e.bbox for e in els]) if els else None


def _rect_payload(r: Optional[Rect]) -> Optional[dict]:
    return None if r is None else {"x": r.x, "y": r.y, "w": r.w, "h": r.h}


def _rpc_selectRegion(s: WebSession, args: dict) -> dict:
    """ドラッグした矩形に完全に入る live 要素の id と、その外接矩形を返す (読み取りのみ)。

    ``drawnIds`` は、画面に描かれた大きさで矩形に入った要素の id。短い訳語に置換した文字は
    元の文字列の箱を持ち続けるので、箱だけで判定すると見えている文字を囲んでも選べない。
    live でない id は黙って落とす (描き直しと行き違うことがある)。見えている字が画像のページでは、
    ``rect`` で選べるのは直せる文字だけ (``drawnIds`` の元の文字は、消すために選べる)。``drawnIds`` があれば
    ``rect`` は省ける (クリックで選ぶときと、Undo の後に選択を作り直すとき)。
    """
    pg = page_arg(s, args)
    rect = parse_rect_arg(args, "rect", pg, inside_page=False)
    drawn = id_set_arg(args, "drawnIds")
    if rect is None and not drawn:
        raise ValueError("範囲を指定してください。")
    can_edit = edit_filter(pg)
    blocked = is_move_blocked(pg)

    def in_rect(e: Element) -> bool:
        if rect is None or not rect.contains(e.bbox):
            return False
        return not blocked or can_edit(e)

    els = [e for e in pg.live_elements() if e.id in drawn or in_rect(e)]
    payload = _sel_payload(pg, els)
    return {
        "elIds": [e.id for e in els],
        **payload,
        "reflow": not blocked and payload["reflow"],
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
    """選んだ要素を平行移動する (Undo 可)。ページ外へ出る分は丸め、実際の量を返す。

    表の中の文字なら、囲むセルの枠も切り出して一緒に動かす。`areas` (囲んで選んだ範囲) があれば、
    範囲を通る線も切り出して一緒に動かす (`_plan_lines`)。前に切り出した線は、相手の文字が全部
    `elIds` にあれば付いて行く (`_followers`)。`noFrames: true` (Alt を押しながらの移動) なら、
    どれも付けない。返す `elIds` は、一緒に動いた枠や線の id (画面が選択へ加える)。
    """
    pg = _movable_page(s, args)
    dx = _num_arg(args.get("dx"))
    dy = _num_arg(args.get("dy"))
    els = _selected_elements(pg, args)
    no_frames = _bool_arg(args, "noFrames", default=False)
    areas = parse_areas(args, pg)
    ids = {e.id for e in els}
    lines = _followers(pg, els)
    plan = _FramePlan()
    if not no_frames:
        els = _in_page_order(pg, els + lines)
        plan = _plan_lines(s, pg, els, areas)
    # 丸めは切り出す前に、切り出す予定の枠も含めて求める (0 になったら、枠も切らない)
    dx, dy = _clamp_move(_move_box(els + _moving_pieces(plan)), pg, dx, dy)
    if dx == 0 and dy == 0:
        return {"dx": 0, "dy": 0}
    MoveCommand(pg, els, dx, dy)  # 動かせない要素なら、枠を切る前にここで ValueError
    with s.undo.macro():
        pieces = _detach_frames(s, pg, plan)
        s.undo.push(MoveCommand(pg, els + pieces, dx, dy))
        parted = lines if no_frames else [e for e in els if _is_alone(e, ids)]
        _push_if_changed(s, UnfollowCommand(pg, parted))
    return {
        "dx": dx,
        "dy": dy,
        "elIds": [e.id for e in els + pieces if e.id not in ids],
        **_sel_payload(pg, els + pieces),
    }


def _in_page_order(pg: Page, els: List[Element]) -> List[Element]:
    ids = {e.id for e in els}
    return [e for e in pg.live_elements() if e.id in ids]


def _followers(pg: Page, els: List[Element]) -> List[Element]:
    """`els` の文字に付いて行く線 (`Element.follows`) のうち、`els` に無いもの。

    付いて行く相手の文字が、消したものを除いて全部 `els` にあるときだけ付いて行く (列の数字を 1 つ
    だけ動かしたときに、列の線を全部持っていかないように)。`els` に付いて行く線が 1 本でもあれば、
    無い線は利用者が Ctrl+クリックで外したものなので、付けない。
    """
    ids = {e.id for e in els}
    if any(e.follows and e.follows & ids for e in els):
        return []
    marked = [e for e in pg.live_elements() if e.follows and e.id not in ids]
    if not marked:
        return []
    texts = {e.id for e in pg.live_elements() if isinstance(e, TextElement)}
    return [e for e in marked if e.follows & texts and e.follows & texts <= ids]


def _is_alone(line: Element, ids: Set[int]) -> bool:
    """文字に付いて行くはずの線が、その文字を 1 つも選ばずに選ばれているか。"""
    return bool(line.follows) and not line.follows & ids


def _move_box(els: List[Element]) -> Optional[Rect]:
    """ページに収める計算に使う箱。文字に付いて行く線は数えない (紙の端まで届く線があると、文字まで
    動かなくなる)。"""
    ids = {e.id for e in els}
    return _union_bbox([e for e in els if not e.follows or _is_alone(e, ids)])


def _sel_payload(pg: Page, els: List[Element]) -> dict:
    """選択の応答に入れる箱と、行を分け直せるか。`textBox` は文字だけの箱で、画面が、囲んだときの
    場所に文字がいるかを見る。"""
    texts = [e for e in els if isinstance(e, TextElement)]
    return {
        "bbox": _rect_payload(_union_bbox(els)),
        "moveBox": _rect_payload(_move_box(els)),
        "textBox": _rect_payload(_union_bbox(texts)),
        "reflow": can_reflow(pg, els),
    }


# ── セルの枠と、囲んだ範囲の線 ──

# 囲んだ範囲の幅か高さの、この割合に届かない線は切らない
_MIN_SHARE = 0.5


@dataclasses.dataclass
class _FramePlan:
    """枠を切り出す計画。`cuts` は (罫線, 元の場所に残る片, 動かす片)。片は `cell_frame.split_rule` が
    返したもの。セルの塗りは切らずに丸ごと動かすので (塗り, [], [塗り]) の行で入れ、線より前に
    置く (`_plan_frames`)。囲んだ範囲の線 (`_enclosed_cuts`) も、`explode` で分けた片を同じ形の行で
    入れる。`marks` は (罫線, 印 `frame_for` だけを替えた写し) で、古い枠の印を外す
    (`cell_frame.stale_marks`)。`explode` は、切る前に線に分けるパスや矩形と、その片。"""

    cuts: List[Tuple[Element, List[Element], List[Element]]] = dataclasses.field(
        default_factory=list
    )
    marks: List[Tuple[Element, Element]] = dataclasses.field(default_factory=list)
    # (パスや枠線付きの矩形, 片)。切る前に線に分ける (`cell_frame.split_drawn`)
    explode: List[Tuple[Element, List[Element]]] = dataclasses.field(
        default_factory=list
    )
    framed: Set[int] = dataclasses.field(default_factory=set)  # 枠を切り出す文字の id


def _plan_lines(
    s: WebSession, pg: Page, els: List[Element], areas: List[Rect]
) -> _FramePlan:
    """選んだ文字と一緒に動かす線の計画。セルの枠と、囲んだ範囲 `areas` を通る線を切り出す。

    範囲で切るのは、セルの枠に入っていない文字を囲んだ範囲だけ。片を足すとページの要素数の上限を
    超えるなら、範囲では切らない。
    """
    plan = _plan_frames(s, pg, els)
    if not areas:
        return plan
    framed = plan.framed | cell_frame.framed_texts(els)
    bare = [e for e in els if isinstance(e, TextElement) and e.id not in framed]
    groups = [(a, {t.id for t in bare if a.picks(t.bbox)}) for a in areas]
    groups = [(area, own) for area, own in groups if own]
    if not groups:
        return plan
    skip = {e.id for e in els} | _cut_pending(s, pg)
    skip |= {r.id for r, *_ in plan.cuts} | {el.id for el, _parts in plan.explode}
    if framed:  # セルの表の枠や格子を切らないよう、横線だけを切る
        skip |= {e.id for e in pg.live_elements() if not cell_frame.is_flat_rule(e)}
    cuts = _enclosed_cuts(pg, groups, skip)
    both = dataclasses.replace(
        plan,
        cuts=plan.cuts + [(p, [], [p]) for *_, inside in cuts for p in inside],
        explode=plan.explode + [(el, pieces) for el, pieces, _inside in cuts],
    )
    return both if _fits(pg, both) else plan


def _enclosed_cuts(
    pg: Page, groups: List[Tuple[Rect, Set[int]]], skip: Set[int]
) -> List[_RegionCut]:
    """囲んだ範囲を通る線を、範囲の境目で切る計画 (縦線の無い表の列を動かすときなど)。

    `groups` は (範囲, 囲んだ文字の id)。切った線には、同じ範囲の文字に付いて行く印
    (`Element.follows`) を付ける。範囲の幅か高さの半分 (`_MIN_SHARE`) に届かない線は、囲みが少し
    かかっただけ (図のつなぎ線の端や、隣のセルの線) とみなして切らない。横線は、短い切れ端も一緒に
    動くよう、広げた範囲 (`cell_frame.widened`) で切るが、切るかどうかは元の範囲で決める。
    """
    areas = [area for area, _own in groups]
    wide = [cell_frame.widened(area, pg, own, areas) for area, own in groups]
    shares = [_MIN_SHARE] * len(areas)
    wide_shares = [_MIN_SHARE * a.w / w.w for a, w in zip(areas, wide)]
    cuts: List[_RegionCut] = []
    for el in pg.live_elements():
        if isinstance(el, TextElement) or el.id in skip:
            continue
        if any(a.contains(el.bbox) for a in areas):
            continue
        cut = region_cut.cut_out(el, areas, new_element_id, shares)
        if cut and cut[0] and cell_frame.is_flat_rule(el):
            cut = region_cut.cut_out(el, wide, new_element_id, wide_shares)
        if not cut or not cut[0]:
            continue
        pieces, insides = cut
        for (_area, own), inside in zip(groups, insides):
            for piece in inside:
                piece.follows = frozenset(own)
                if piece.id == el.id:
                    # 元の id のまま動かすと、取り消した後の選択に、選んでいない元の線が入る
                    piece.id = new_element_id()
        cuts.append((el, pieces, [p for inside in insides for p in inside]))
    return cuts


def _plan_frames(s: WebSession, pg: Page, els: List[Element]) -> _FramePlan:
    """選んだ文字を囲むセルの枠を、罫線から切り出す計画。ページは書き換えない。

    次の 2 つで差し替えたページの見本 (`view`。要素の並びだけが違う) の上でセルを探して切る。
    ページを書き換えるのは、移動が実際に起きるときだけ (`_detach_frames`)。

    1. 古い枠の印を外した写し (`cell_frame.stale_marks`)。
    2. パスや枠線付きの矩形を、線に分けた片 (`_split_candidates`)。分けてみるのは、セルの辺に
       なりうる要素だけ (ページの全部を毎回分けると遅い) で、その上でセルを探し、片が枠に使われた
       ものだけを実際に分ける (`explode`)。

    片を足すとページの要素数の上限 (`MAX_PAGE_ELEMENTS`) を超えるなら、枠は切らない (文字だけ動く)。
    """
    if not any(isinstance(e, TextElement) for e in els):
        return _FramePlan()
    ids = {e.id for e in els}
    # 罫線になりうる要素が全部選択に入っていれば (Ctrl+A など)、切るものは無い。セルを探すと重い
    if not any(_draws_rules(e) and e.id not in ids for e in pg.live_elements()):
        return _FramePlan()
    originals = {e.id: e for e in pg.live_elements()}
    copies = {
        i: _with_marks(originals[i], marks)
        for i, marks in cell_frame.stale_marks(pg, els).items()
    }
    view = dataclasses.replace(pg, elements=[copies.get(e.id, e) for e in pg.elements])
    texts = [e for e in els if isinstance(e, TextElement)]
    parts_of, owners = _split_candidates(view, ids | _cut_pending(s, pg), texts)
    if parts_of:
        swapped = [x for e in view.elements for x in parts_of.get(e.id, (e, [e]))[1]]
        view = dataclasses.replace(view, elements=swapped)
    cells = cell_frame.cells_for(view, els)
    # 見本の要素 (印を外した写し・分けた片) と、移動のときに書き換える本物の要素
    shown = {e.id: e for e in view.live_elements()}
    real = {**shown, **{i: originals[i] for i in copies}}
    cuts = cell_frame.plan_cuts(cells, ids)
    # セルの塗りは切らずに丸ごと動かす: 片 1 つ (元の要素そのもの) を動かす行として入れる。線より
    # 先に動かして、移動後も線の下に置く (`MoveCommand` は z の順、同じ z なら並びの順に前面へ上げる)
    fills = {c.fill.id: real[c.fill.id] for c in cells if c.fill is not None}
    used = {
        parent.id: parts_of[parent.id]
        for i in [*cuts, *fills]
        for parent in owners.get(i, [])
    }
    plan = _FramePlan(
        cuts=[(f, [], [f]) for f in fills.values()]
        + [
            (real[i], *cell_frame.split_rule(shown[i], c, new_element_id))
            for i, c in cuts.items()
        ],
        # 切る罫線の印は、外した後の印から作った片 (`split_rule`) が持つ
        marks=[(originals[i], c) for i, c in copies.items() if i not in cuts],
        explode=list(used.values()),
        framed={i for c in cells for i in c.owners},
    )
    return plan if _fits(pg, plan) else _FramePlan()


def _fits(pg: Page, plan: _FramePlan) -> bool:
    """切った片を足しても、ページの要素数の上限に収まるか。"""
    added = sum(len(stays) + len(moves) - 1 for _r, stays, moves in plan.cuts)
    added += sum(len(parts) - 1 for _el, parts in plan.explode)
    return len(pg.elements) + added <= pdf_engine.MAX_PAGE_ELEMENTS


def _draws_rules(el: Element) -> bool:
    """罫線を描く要素か。セル探し (`cell_frame.cells_for`) と同じく `rule_lines` で見る。"""
    return bool(cell_frame.rule_lines(el, False) or cell_frame.rule_lines(el, True))


def _cut_pending(s: WebSession, pg: Page) -> set:
    """ページ `pg` の切り取り待ちの要素の id。表ごと動かす要素と同じく、線に分けない (分けると
    貼り付けで見つからない)。コピーの置き場は写しを持つので、コピーした要素は分けてよい。"""
    clip = s.clipboard
    if clip and clip.kind == "cut" and clip.page is pg:
        return set(clip.ids)
    return set()


# 線に分ける候補: パスや矩形の id -> (その要素, 片)、片の id -> その片を枠に使ったら分ける要素
_Splits = Tuple[Dict[int, Tuple[Element, List[Element]]], Dict[int, List[Element]]]


def _split_candidates(pg: Page, kept: set, texts: List[TextElement]) -> _Splits:
    """線に分けて切れる、パスや枠線付きの矩形 (`cell_frame.split_drawn`) と、その片。

    分けてみるのは、動かす文字 (`texts`) のセルの辺になりうる要素 (`cell_frame.may_frame`) だけ。`kept` の
    要素 (動かす対象と、切り取り待ちの要素。`_plan_frames`) は分けない。隣り合う矩形のセルの境目の
    ように、同じ所に同じ線が 2 本できるときは 1 本にまとめる (2 本のまま切ると、片方が元の場所に
    残る)。残すのは上に描かれる側の線で、下の側を残すと、上の側の塗りに半分隠れる。まとめた線を
    枠に使ったら、両方の元の要素を分ける。
    """
    near = [
        el
        for el in pg.live_elements()
        if el.id not in kept
        and not cell_frame.is_cuttable(el)
        and any(cell_frame.may_frame(el, t, pg) for t in texts)
    ]
    # 上に描かれる要素から見る (z の大きい順。同じ z なら並びの後ろが上)
    near.reverse()
    near.sort(key=lambda e: e.z, reverse=True)
    parts_of: Dict[int, Tuple[Element, List[Element]]] = {}
    owners: Dict[int, List[Element]] = {}
    seen: Dict[tuple, Element] = {}
    for el in near:
        parts = cell_frame.split_drawn(el)
        if not parts:
            continue
        pieces = []
        for part in parts:
            key = cell_frame.line_key(part)
            twin = seen.get(key) if key else None
            if twin is not None:
                owners[twin.id].append(el)
                continue
            if key:
                seen[key] = part
            pieces.append(part)
            owners[part.id] = [el]
        parts_of[el.id] = (el, pieces)
    return parts_of, owners


def _with_marks(rule: Element, marks: frozenset) -> Element:
    """印 (`frame_for`) だけを `marks` に替えた写し (同じ id)。"""
    out = copy.copy(rule)
    out.frame_for = marks or None
    return out


def _moving_pieces(plan: _FramePlan) -> List[Element]:
    """計画のうち、動かす片 (位置を測るためのもの。元の id の片は、まだ元の要素とは別物)。"""
    return [p for _rule, _stays, moves in plan.cuts for p in moves]


def _detach_frames(s: WebSession, pg: Page, plan: _FramePlan) -> List[Element]:
    """計画どおりに罫線を縮め (`TrimRuleCommand`)、新しい片を足し (`AddElementsCommand`)、古い枠の
    印を外し、動かす片を返す。呼ぶのはマクロの中 (文字の移動と 1 回の Undo で戻るように)。

    元の id の片は、元の要素そのものを縮めて使う。足した片は要素の予算 (`take_elements`) を
    使わない (枠線の追加と同じ扱い)。
    """
    for el, parts in plan.explode:
        s.undo.push(ExplodeRuleCommand(pg, el, parts))
    movers: List[Element] = []
    added: List[Element] = []
    for rule, stays, moves in plan.cuts:
        for piece in stays + moves:
            if piece.id == rule.id:
                _push_if_changed(s, TrimRuleCommand(pg, rule, piece))
            else:
                added.append(piece)
        movers += [rule if p.id == rule.id else p for p in moves]
    for rule, marked in plan.marks:
        _push_if_changed(s, TrimRuleCommand(pg, rule, marked))
    if added:
        s.undo.push(AddElementsCommand(pg, added))
    return movers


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
    pg = _movable_page(s, args)
    ox, oy, sx, sy = (
        _num_arg(args.get(k), "拡大縮小") for k in ("ox", "oy", "sx", "sy")
    )
    if sx <= 0 or sy <= 0:
        raise ValueError("拡大縮小の比は 0 より大きい数値で指定してください。")
    els = _selected_elements(pg, args)
    u = _union_bbox(els)
    pin_x, pin_y = pinned_axes(els, u)
    sx, sy = _clamp_scale(u, pg, ox, oy, 1.0 if pin_x else sx, 1.0 if pin_y else sy)
    if sx == 1.0 and sy == 1.0:
        return {"sx": 1, "sy": 1}
    s.undo.push(ScaleCommand(pg, els, ox, oy, sx, sy))
    return {
        "sx": sx,
        "sy": sy,
        **_sel_payload(pg, els),
    }


def _rpc_reflowText(s: WebSession, args: dict) -> dict:
    """折り返した文字の箱を横 x0〜x1 に引き直し、行を分け直す (Undo 可)。

    元の文字の行を 2 つ以上選んでいれば 1 つにつなぐ。残った要素の id と新しい箱、つないだ行の数
    (つながなければ 0) を返す。
    """
    pg = _movable_page(s, args)
    x0, x1 = (_num_arg(args.get(k), "幅") for k in ("x0", "x1"))
    els = _selected_elements(pg, args)
    if not can_reflow(pg, els):
        raise ValueError("この選択は行を分け直せません。")
    x0, x1 = fit_width(els, _union_bbox(els), pg.width_pt, x0, x1)
    head = min(els, key=lambda e: e.origin_y)
    if len(els) > 1 or (head.bbox.x, head.bbox.w) != (x0, x1 - x0):
        s.undo.push(ReflowCommand(pg, els, x0, x1))
        _drop_cut(s, pg)
    return {
        "elIds": [head.id],
        **_sel_payload(pg, [head]),
        "reflow": True,
        "joined": len(els) if len(els) > 1 else 0,
    }


def _rpc_rotateElements(s: WebSession, args: dict) -> dict:
    """選んだ要素を、合わせた箱の真ん中で時計回りに 90 度回す (Undo 可)。

    はみ出す分は中へ寄せる。紙に収まらない長さなら何もせず `turned: false` を返す。
    """
    pg = _movable_page(s, args)
    els = _selected_elements(pg, args)
    q = picked_turn(pg, _union_bbox(els))
    if q is None:
        return {"turned": False}
    s.undo.push(RotateCommand(pg, els, q))
    return {
        "turned": True,
        **_sel_payload(pg, els),
    }


def _rpc_rotatePage(s: WebSession, args: dict) -> dict:
    """ページを中身ごと、時計回りに `turn` 度 (90 / 180 / 270) 回す (Undo 1 回で戻る)。"""
    turn = args.get("turn")
    if isinstance(turn, bool) or turn not in (90, 180, 270):
        raise ValueError(f"回す角度の指定が正しくありません: {turn!r}")
    pg = _movable_page(s, args)
    with s.undo.macro():
        for _ in range(int(turn) // 90):
            s.undo.push(RotatePageCommand(pg))
    return {"turn": pg.turn}


_PASTE_OFFSET_PT = 10.0  # 同じページへコピーを貼るときの右下へのずらし


def _set_clipboard(s: WebSession, kind: str, args: dict) -> dict:
    """copy / cut 共通。検証は `moveElements` と同じ (動かせないページ → 対象の生存)。"""
    pg = _movable_page(s, args)
    els = sorted(_selected_elements(pg, args), key=lambda e: e.z)
    # copy はこの時点の写しを持つ (あとで元を編集しても貼る中身は変わらない)。
    snapshot = [copy.deepcopy(e) for e in els] if kind == "copy" else []
    file_id = s.docs[int_arg(args["fileIndex"])].file_id
    ids, areas = [e.id for e in els], parse_areas(args, pg)
    spots = {e.id: copy.copy(e.bbox) for e in els}
    s.clipboard = Clipboard(kind, file_id, pg, ids, snapshot, areas, spots)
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


def _paste_cut(s: WebSession, clip: Clipboard, dst: Page) -> dict:
    live = {e.id: e for e in clip.page.live_elements()}
    els = [live[i] for i in clip.ids if i in live]
    if not els:
        s.clipboard = None
        raise ValueError("対象の要素が見つかりません。")
    if dst is clip.page:
        s.clipboard = None
        return {"elIds": [], "cleared": True}
    # セルの枠か、囲んだ範囲の線も切り出して持っていく (`_rpc_moveElements` と同じ)
    areas = clip.areas if all(clip.spots[e.id] == e.bbox for e in els) else []
    els = _in_page_order(clip.page, els + _followers(clip.page, els))
    plan = _plan_lines(s, clip.page, els, areas)
    _check_paste_room(dst, len(els) + len(_moving_pieces(plan)))
    dx, dy = fit_move(_move_box(els + _moving_pieces(plan)), dst, 0.0, 0.0)
    TransferCommand(
        clip.page, dst, els, dx, dy
    )  # 動かせない要素なら、枠を切る前に ValueError
    with s.undo.macro():
        moved = els + _detach_frames(s, clip.page, plan)
        s.undo.push(TransferCommand(clip.page, dst, moved, dx, dy))
    s.clipboard = None
    return {
        "elIds": [e.id for e in moved],
        "cleared": True,
        **_sel_payload(dst, moved),
    }


def _paste_copy(s: WebSession, clip: Clipboard, dst: Page, file_id: int) -> dict:
    n = len(clip.snapshot)
    _check_paste_room(dst, n)
    off = _PASTE_OFFSET_PT if dst is clip.page else 0.0
    dx, dy = fit_move(_move_box(clip.snapshot), dst, off, off)
    top_z = max((e.z for e in dst.elements), default=0)
    clones = clone_for_paste(clip.snapshot, dx, dy, top_z)
    if not s.take_elements(file_id, n):  # Undo しても予算は戻さない
        raise ValueError("このページの要素数が上限を超えるため、貼り付けられません。")
    s.undo.push(AddElementsCommand(dst, clones))
    return {
        "elIds": [c.id for c in clones],
        "cleared": False,
        **_sel_payload(dst, clones),
    }


def _rpc_pasteElements(s: WebSession, args: dict) -> dict:
    """置き場の要素を指定ページへ貼る。cut は移動、copy は複製 (どちらも Undo 可)。"""
    clip = s.clipboard
    if clip is None:
        raise ValueError("貼り付けるものがありません。")
    dst = page_arg(s, args)
    file_id = s.docs[int(args["fileIndex"])].file_id
    if file_id != clip.file_id:
        raise ValueError("別の PDF へは貼り付けられません。")
    if is_move_blocked(dst):
        raise ValueError("スキャンした画像のページには貼り付けられません。")
    if clip.kind == "cut":
        return _paste_cut(s, clip, dst)
    return _paste_copy(s, clip, dst, file_id)


def _border_width(args: dict) -> float:
    """``args["width"]`` を枠線の太さ (pt) にする。外部由来なので範囲を見る —
    ``float()`` は ``inf`` / ``nan`` を通し、``fmt_num`` がそれを書いて SVG が壊れる。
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
    pg = page_arg(s, args)
    rect = parse_rect_arg(args, "rect", pg)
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
    s.undo.push(AddElementsCommand(pg, [el]))
    return {}


def _is_manual_border(el: Element) -> bool:
    return isinstance(el, RectElement) and el.manual_border


def _is_manual_cover(el: Element) -> bool:
    return isinstance(el, TextElement) and el.manual_cover


def _placed_element(pg: Page, el_id, is_kind: Callable[[Element], bool]) -> Element:
    """利用者が置いた要素 (枠線・追加した文字) を id で引く。無ければ ``ValueError``。"""
    missing = f"対象の要素が見つかりません（{el_id!r}）。"
    try:
        eid = int(el_id)
    except (TypeError, ValueError):
        raise ValueError(missing) from None
    for e in pg.elements:
        if e.id == eid and is_kind(e) and not e.deleted:
            return e
    raise ValueError(missing)


def _rpc_borderList(s: WebSession, args: dict) -> dict:
    """ページ上の枠線 (未削除) を要素の並び順で返す。UI のオーバーレイの元データ
    (表示 SVG から座標を拾わず、モデルを正にする)。"""
    pg = page_arg(s, args)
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
    pg = page_arg(s, args)
    el = _placed_element(pg, args.get("elId"), _is_manual_border)
    rect = parse_rect_arg(args, "rect", pg)
    color = sanitize_color(args["color"]) if "color" in args else None
    width = _border_width(args) if "width" in args else None
    if rect is None and color is None and width is None:
        raise ValueError("範囲・色・太さのいずれかを指定してください。")
    _push_if_changed(s, UpdateBorderCommand(pg, el, rect, color, width))
    return {}


# 手動の上書きの置換語の上限文字数 (外部由来の入力なので上限を置く)。
_MAX_COVER_TEXT_CHARS = 200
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

    クライアントが送る値なので信用しない: `parse_rect_arg` と同じ方針で、文字列以外が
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
        normalize_newlines(sanitize_text(text)).strip()[:_MAX_COVER_TEXT_CHARS].strip()
    )


def _bool_arg(args: dict, key: str, *, default: bool) -> bool:
    value = args.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"{key} は true か false で指定してください。")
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
    pg = page_arg(s, args)
    rect = parse_rect_arg(args, "rect", pg)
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
    s.undo.push(AddElementsCommand(pg, [el]))
    return {"elId": el.id}


def _rpc_coverList(s: WebSession, args: dict) -> dict:
    """ページ上の手動の上書き (未削除) を要素の並び順で返す。UI のオーバーレイの元データ
    (表示 SVG から座標を拾わず、モデルを正にする)。"""
    pg = page_arg(s, args)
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
    pg = page_arg(s, args)
    el = _placed_element(pg, args.get("elId"), _is_manual_cover)
    rect = parse_rect_arg(args, "rect", pg)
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
    _push_if_changed(s, UpdateCoverCommand(pg, el, rect, text, font_size))
    return {}


# ---- 文字の編集 (文言と書体・大きさ・太さ・背景の四角) ----
_EDIT_SIZE_MIN = 4.0  # 手で決める文字の大きさの範囲 (pt)
_EDIT_SIZE_MAX = 72.0
_BOLD_WEIGHT = 700
_REGULAR_WEIGHT = 400
_EDIT_SCOPES = ("one", "page", "all")
_NOT_EDITABLE = "この文字は直せません。画像の中の文字は「文字追加」で直してください。"
_NO_BOLD_FONT = "太字の無い書体の箇所が含まれています。"
_EMPTY_TEXT = "文字は空にできません。消すときは「削除」を使ってください。"
_BOX_LOCKED = "画像の上に描いた文字の四角は外せません。"
_NOT_REVERTABLE = "元の文字に戻せるのは、直した元の文字だけです。"
_ALL_DICT_ONLY = "すべてのページへ当てられるのは、辞書で置き換えた文字だけです。"


def _edit_target(pg: Page, el_id) -> TextElement:
    el = find_text_element(pg, int_arg(el_id))
    if el is None or not edit_filter(pg)(el):
        raise ValueError(_NOT_EDITABLE)
    return el


def _same_word(pg: Page, el: TextElement) -> List[TextElement]:
    """`el` と文言が同じ編集対象 (自分を含む、ページの並び順)。空の上書きは自分だけ。"""
    if not el.text:
        return [el]
    can_edit = edit_filter(pg)
    return [e for e in pg.elements if can_edit(e) and e.text == el.text]


def _is_dict_text(e: TextElement) -> bool:
    """辞書で置き換えた文字か (元の文字と、「文字追加」で置いた文字は含まない)。"""
    return e.dict_match is not None and not e.manual_cover


def _same_dict_word(
    pages: Iterable[Page], el: TextElement
) -> List[Tuple[Page, List[TextElement]]]:
    """各ページの、`el` と文言が同じ辞書置換の文字 (編集できるものだけ)。空のページは入れない。
    空の上書きは自分だけ (`_same_word` と同じ)。

    全ページの走査を軽くするため、先に文言だけで探し、当たったページだけ `edit_filter` を作る。
    """
    out: List[Tuple[Page, List[TextElement]]] = []
    for pg in pages:
        if not el.text:
            if any(e is el for e in pg.elements):
                out.append((pg, [el]))
            continue
        hits = [
            e
            for e in pg.elements
            if isinstance(e, TextElement) and e.text == el.text and _is_dict_text(e)
        ]
        if not hits:
            continue
        can_edit = edit_filter(pg)
        hits = [e for e in hits if can_edit(e)]
        if hits:
            out.append((pg, hits))
    return out


def _all_count(s: WebSession, el: TextElement) -> Optional[int]:
    """全ファイルの全ページで文言が同じ辞書置換の数。未解析のページが残れば None。

    ここで解析を起こさない (`all_pages` を呼ばない)。
    """
    if not _is_dict_text(el):
        return 0
    pages = [pg for d in s.docs for pg in d.pages]
    if not all(pg.parsed for pg in pages):
        return None
    return sum(len(els) for _pg, els in _same_dict_word(pages, el))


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
    pg = page_arg(s, args)
    el = _edit_target(pg, args.get("elId"))
    ms = el.manual_style or ManualStyle()
    return {
        "elId": el.id,
        "text": el.text,
        "family": ms.family,
        "size": ms.size,
        "bold": None if ms.weight is None else ms.weight >= fonts.BOLD_MIN_WEIGHT,
        "origBold": el.bold,
        # 「元のフォント」を選んだときに太字を選べるか (手の書体ではなく元の書体で決める)
        "origBoldAllowed": text_style.allows_bold(el.font_family),
        "sameCount": len(_same_word(pg, el)),
        "allCount": _all_count(s, el),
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
        if bold is True and not text_style.allows_bold(family or el.font_family):
            raise ValueError(_NO_BOLD_FONT)
    return ManualStyle(family, size, weight)


def _text_edit(el: TextElement, ch: dict) -> dict:
    """要素 1 つへ書く項目 (項目名 -> 値)。置換文字の `font_size` などの元の値は書き換えない
    (辞書の照合が見るため)。「文字追加」の文言を変えるときだけ、大きさを計算し直す。"""
    style: Optional[ManualStyle] = _edited_style(el, ch)
    if text_style.is_raw_text(el) and style == ManualStyle():
        style = None  # 元の文字は、手の値が何も無ければ「直していない」に戻す
    new = {"manual_style": style, "cover_box": _edited_box(el, ch)}
    text = ch.get("text", el.text)
    if not text and not el.manual_cover:
        raise ValueError(_EMPTY_TEXT)
    _check_visible(text, ch.get("coverBox", text_style.has_cover_box(el)))
    if "text" not in ch:
        return new
    new["text"] = text
    if text_style.is_raw_text(el):
        return new
    source = el.dict_match.source if el.dict_match is not None else ""
    new["dict_match"] = DictMatch(source=source, target=text)
    if el.manual_cover:
        new["original_text"] = text
        new["font_size"] = _cover_font_size(el.bbox, text, el.rotation, el.stretch_x)
    return new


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

    行をつないだ文字は、つなぐ前の行へ戻す。つなぐ前に手で直していた行も、全部元へ戻す。
    """
    pg = page_arg(s, args)
    el = _edit_target(pg, args.get("elId"))
    if not text_style.is_raw_edited(el):
        raise ValueError(_NOT_REVERTABLE)
    with s.undo.macro():
        hidden = []
        if text_style.is_joined_raw(el):
            hidden = hidden_lines(pg, el)
            s.undo.push(unfold_command(pg, el))
        # つないでいたら、つなぐ前に手で直していた後続行も元へ戻す
        edits = [
            (e, {"text": e.original_text, "manual_style": None, "cover_box": None})
            for e in (el, *hidden)
        ]
        s.undo.push(EditTextCommand(pg, edits))
    return {}


def _page_edits(
    el: TextElement, targets: List[TextElement], ch: dict
) -> List[Tuple[TextElement, dict]]:
    """`targets` へ当てる値を先に求める。1 つでも弾かれたら `ValueError` で何も変えない。"""
    edits = []
    for t in targets:
        part = ch
        locked = t is not el and text_style.is_cover_box_locked(t)
        if locked and ch.get("coverBox") is False:
            # まとめての適用では、四角を外せない文字の四角だけを飛ばす
            part = {k: v for k, v in ch.items() if k != "coverBox"}
        if part:
            edits.append((t, _text_edit(t, part)))
    return edits


def _edit_all_pages(s: WebSession, el: TextElement, ch: dict) -> dict:
    """`scope="all"`: 全ファイルの全ページの、文言が同じ辞書置換の文字へ当てる (Undo 1 回)。"""
    if not _is_dict_text(el):
        raise ValueError(_ALL_DICT_ONLY)
    groups = _same_dict_word((p for _fi, _pi, p in s.all_pages()), el)
    planned = [(pg, _page_edits(el, els, ch)) for pg, els in groups]
    with s.undo.macro():
        for pg, edits in planned:
            _push_if_changed(s, EditTextCommand(pg, edits))
    return {"count": sum(len(edits) for _pg, edits in planned)}


def _rpc_editText(s: WebSession, args: dict) -> dict:
    """文字を手で直す (Undo 1 回で戻る)。``scope="page"`` は押した時点で
    選んだ要素と文言が同じ編集対象すべてへ、``changes`` にある項目だけを当てる。
    ``scope="all"`` は同じことを、辞書で置き換えた文字だけについて全ページへ当てる。"""
    pg = page_arg(s, args)
    el = _edit_target(pg, args.get("elId"))
    scope = args.get("scope")
    if scope not in _EDIT_SCOPES:
        raise ValueError("適用の範囲の指定が正しくありません。")
    ch = _edit_changes(args.get("changes"))
    if scope == "all":
        return _edit_all_pages(s, el, ch)
    targets = [el] if scope == "one" else _same_word(pg, el)
    edits = _page_edits(el, targets, ch)
    _push_if_changed(s, EditTextCommand(pg, edits))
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


# 画面から呼ぶ名前 -> 関数 (`rpc_methods.py` が 1 つの表に合わせる)
HANDLERS: Dict[str, Callable[[WebSession, dict], dict]] = {
    "applyDelete": _rpc_applyDelete,
    "restoreElements": _rpc_restoreElements,
    "deleteRegion": _rpc_deleteRegion,
    "selectRegion": _rpc_selectRegion,
    "moveElements": _rpc_moveElements,
    "scaleElements": _rpc_scaleElements,
    "reflowText": _rpc_reflowText,
    "rotateElements": _rpc_rotateElements,
    "rotatePage": _rpc_rotatePage,
    "copyElements": _rpc_copyElements,
    "cutElements": _rpc_cutElements,
    "pasteElements": _rpc_pasteElements,
    "clearClipboard": _rpc_clearClipboard,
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
    "undo": _rpc_undo,
    "redo": _rpc_redo,
}
