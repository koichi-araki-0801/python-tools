"""編集操作のコマンド群。モデル (Page/Element) を直接更新する。

:class:`web.undo_stack.UndoStack` が push のときに ``redo()`` を実行し、``undo()`` /
``redo()`` で戻す・やり直す。
"""

from __future__ import annotations

import dataclasses
from typing import Dict, List, Optional, Sequence, Tuple

from model.cell_frame import RULE_MAX_THICKNESS, is_thin_fill
from model.document import Page
from model.elements import (
    DictMatch,
    DictRevertInfo,
    Element,
    ImageElement,
    LineElement,
    PathElement,
    Rect,
    RectElement,
    TextElement,
    cover_origin,
    fresh_copy,
    revert_info_of,
)
from model.geometry_ops import AxisMap, map_path_d

# 書き換えの 1 件: (対象, 項目名, 前の値, 後の値)
_Change = Tuple[object, str, object, object]


class ChangeCommand:
    """値の書き換えだけでできている操作の土台。

    作るときに `_set` で「どの項目を何にするか」を並べておけば、やり直しと取り消しはここが
    まとめて行う。操作を足すときや、要素に項目を足すときに、取り消しの処理を別に書かなくてよい。
    `pages` は、取り消したときに画面が「ページ n の操作を取り消しました」と知らせるページ。
    """

    def __init__(self, page: Page, *more: Page):
        self.pages: tuple = (page, *more)
        self._changes: List[_Change] = []

    def _set(self, obj: object, **values) -> None:
        for name, value in values.items():
            self._changes.append((obj, name, getattr(obj, name), value))

    def changes_nothing(self) -> bool:
        """書き換える値が、どれも今と同じか。"""
        return all(before == after for _obj, _name, before, after in self._changes)

    def redo(self) -> None:
        _apply(self._changes)

    def undo(self) -> None:
        for obj, name, before, _after in reversed(self._changes):
            setattr(obj, name, before)


def _apply(changes: List[_Change]) -> None:
    for obj, name, _before, after in changes:
        setattr(obj, name, after)


class DeleteCommand(ChangeCommand):
    """要素を消す (リストには残し、``deleted`` を立てる)。"""

    def __init__(self, page: Page, elements: Sequence[Element]):
        super().__init__(page)
        for el in elements:
            self._set(el, deleted=True)


class RestoreCommand(ChangeCommand):
    """消した要素を再び出す。一覧の行ごとの「戻す」が使い、指定した要素だけを対象にする。"""

    def __init__(self, page: Page, elements: Sequence[Element]):
        super().__init__(page)
        for el in elements:
            self._set(el, deleted=False)


def _remove(elements: List[Element], items: Sequence[Element]) -> None:
    """`items` の要素をページの並び `elements` から外す (要素そのもので見る。id は見ない)。"""
    gone = {id(e) for e in items}
    elements[:] = [e for e in elements if id(e) not in gone]


class AddElementsCommand:
    """要素をページの末尾へ足す (枠線・文字の追加と、コピーの貼り付け)。取り消しで取り除く。

    取り消しで ``deleted`` を立てるだけにすると、足す前には無かった「削除」が編集の一覧に残る。
    """

    def __init__(self, page: Page, elements: Sequence[Element]):
        self.pages = (page,)
        self._page = page
        self._added = list(elements)

    def redo(self) -> None:
        self._page.elements.extend(self._added)

    def undo(self) -> None:
        _remove(self._page.elements, self._added)


class ExplodeRuleCommand:
    """パスや枠線付きの矩形・罫線 `el` を、ページの並びの同じ位置で片 `parts` に置き換える
    (`model/cell_frame.py` の `split_drawn`・`model/region_cut.py` の `cut_out`)。取り消しで `el` (同じ id) に戻す。

    1 つのマクロに何本も積むので、置き換える位置は作るときの番号でなく、実行するときに要素そのもの
    で探す (前に積んだ置き換えで番号がずれるため)。`parts` は空でもよい (片が全部、隣の要素の片と
    同じ線だったとき)。
    """

    def __init__(self, page: Page, el: Element, parts: Sequence[Element]):
        self.pages = (page,)
        self._page = page
        self._el = el
        self._parts = list(parts)
        self._at = 0

    def redo(self) -> None:
        self._at = next(k for k, e in enumerate(self._page.elements) if e is self._el)
        self._page.elements[self._at : self._at + 1] = self._parts

    def undo(self) -> None:
        # 取り消しは積んだ逆の順に走るので、ページの並びは置き換えた直後と同じ (`_at` が使える)。
        # 片は後の操作で縮められていても、その操作が先に取り消されて元に戻っている。
        _remove(self._page.elements, self._parts)
        self._page.elements.insert(self._at, self._el)


class ReplaceTextCommand(ChangeCommand):
    """辞書の語に置き換える。

    折り返した行をまとめて置き換えるときは、後続行 `extras` を隠し、先頭の行に `layout`
    (`dictionary/apply.py` の `wrap_fields`) を書いて全行の範囲へ据え直す。
    """

    def __init__(
        self,
        page: Page,
        el: TextElement,
        match: DictMatch,
        extras: Sequence[TextElement] = (),
        layout: Optional[dict] = None,
    ):
        super().__init__(page)
        self._set(el, text=match.target, dict_match=match, **(layout or {}))
        # 既に復元情報があるなら上書きしない。A→B→C と辞書が連鎖したとき、上書きすると
        # 「戻す」の行き先が途中の B になり、原文 A にも、隠した後続行にも戻れなくなる。
        # 新しく隠す後続行だけは足す (足さないと、「戻す」で出てこない)。
        info = el.dict_revert
        if info is None:
            self._set(el, dict_revert=revert_info_of(el, extras))
        else:
            self._set(info, extra_ids=[*info.extra_ids, *(e.id for e in extras)])
        for ex in extras:
            self._set(ex, deleted=True)


class RevertDictMatchCommand(ChangeCommand):
    """1 か所だけ、置き換える前 (行をつないだ文字なら、つなぐ前) へ戻す。

    戻す先は要素の `dict_revert`。`extras` は一緒に隠していた後続行で、再び表示する。
    """

    def __init__(self, page: Page, el: TextElement, extras: Sequence[TextElement]):
        super().__init__(page)
        if el.dict_revert is None:
            raise ValueError("dict_revert が無い要素は戻せない")
        self._set(el, dict_match=None, dict_revert=None, **el.dict_revert.values())
        for ex in extras:
            self._set(ex, deleted=False)


class EditTextCommand(ChangeCommand):
    """文字の文言と、手で決めた値 (書体・大きさ・太さ・背景の四角) を変える。

    「このページの同じ文字に適用」も 1 つのコマンドにまとめ、Undo 1 回で全部戻す。`edits` は
    (要素, 書く項目) の列で、値は呼び手 (`_rpc_editText`) が要素ごとに求める。
    """

    def __init__(self, page: Page, edits: Sequence[Tuple[TextElement, dict]]):
        super().__init__(page)
        for el, values in edits:
            self._set(el, **values)


class UpdateCoverCommand(ChangeCommand):
    """「文字追加」で置いた文字の範囲・文言を変える。

    ``rect`` を渡すと、箱とベースライン原点 (`cover_origin`) を据え直し、拡大縮小で付いた伸び率を
    1 に戻す (字の大きさだけ作り直して横の伸びが残らないように)。四角と文字の色は、書き出すときに
    新しい箱の下から採り直すので、ここでは持たない。
    """

    def __init__(
        self,
        page: Page,
        el: TextElement,
        rect: Optional[Rect],
        text: Optional[str],
        size: float,
    ):
        super().__init__(page)
        self._set(el, font_size=size)
        if rect is not None:
            x, y = cover_origin(rect, el.rotation)
            self._set(el, bbox=rect, origin_x=x, origin_y=y, stretch_x=1.0)
        if text is not None:
            match = DictMatch(source="", target=text)
            self._set(el, text=text, original_text=text, dict_match=match)


class UpdateBorderCommand(ChangeCommand):
    """利用者が置いた枠線の位置・大きさ・色・太さを変える。None の項目は変えない。

    枠線は外枠 (`bbox`) と描く矩形 (`rect`) が常に同じ値なので、必ず対で書き換える
    (片方だけだと、見た目と範囲削除の判定が食い違う)。
    """

    def __init__(
        self,
        page: Page,
        el: RectElement,
        rect: Optional[Rect],
        color: Optional[str],
        width: Optional[float],
    ):
        super().__init__(page)
        if rect is not None:
            self._set(el, bbox=rect, rect=rect)
        if color is not None:
            self._set(el, stroke=color)
        if width is not None:
            self._set(el, stroke_width=width)


class TrimRuleCommand(ChangeCommand):
    """罫線の長さを、`piece` (`model/cell_frame.py` の `split_rule` が返した同じ id の片) に縮める。

    表の文字を動かしたときに、セルの枠の分を罫線から抜くのに使う (`rpc_edit._detach_frames`)。
    全長を枠として持っていくときは、`frame_for` (持っていく文字の id の集まり) だけを書き換える。
    """

    def __init__(self, page: Page, rule: Element, piece: Element):
        super().__init__(page)
        for name in ("bbox", "x0", "y0", "x1", "y1", "rect", "dash", "frame_for"):
            if hasattr(rule, name):
                self._set(rule, **{name: getattr(piece, name)})


class UnfollowCommand(ChangeCommand):
    """線が文字に付いて行く印 (`follows`) を外す。文字だけ (Alt) か、線だけを動かしたとき。"""

    def __init__(self, page: Page, lines: Sequence[Element]):
        super().__init__(page)
        for el in lines:
            self._set(el, follows=None)


def with_followers(
    picked: Sequence[Element], page_elements: Sequence[Element]
) -> List[Element]:
    """選んだ要素それぞれの直後に、まとめて置き換えたときに隠した後続行を並べる。

    後続行がさらに自分の後続行を持つこともある (1 行ずつ置き換えた後に、まとめて置き換えた)。
    """
    by_id = {e.id: e for e in page_elements}
    out: Dict[int, Element] = {}

    def add(el: Element) -> None:
        if el.id in out:
            return
        out[el.id] = el
        info = el.dict_revert if isinstance(el, TextElement) else None
        for follower in info.extra_ids if info is not None else ():
            if follower in by_id:
                add(by_id[follower])

    for el in picked:
        add(el)
    return list(out.values())


def _plan_map(
    picked: Sequence[Element], page_elements: Sequence[Element], m: AxisMap
) -> List[_Change]:
    """要素と、折返し置換の復元情報・削除済みの後続行を `m` で写す変更表を作る。

    移動 (`MoveCommand` / `TransferCommand` / `clone_for_paste`) と拡大縮小
    (`ScaleCommand`) が共有する。z は含めない (動かし方が呼び出し元ごとに違うため)。
    Path / Image の座標列が写せなければ ValueError を投げる (何も書き換えない)。
    """
    changes: List[_Change] = []
    rules = set() if m.sx == m.sy == 1.0 else _rule_ids(picked)
    for el in with_followers(picked, page_elements):
        if el.id in rules:
            _plan_rule(changes, el, m)
            continue
        _plan_element(changes, el, m)
        if isinstance(el, TextElement) and el.dict_revert is not None:
            _plan_revert(changes, el.dict_revert, m, el.rotation)
    return changes


def _add(changes: List[_Change], obj, attr: str, new) -> None:
    changes.append((obj, attr, getattr(obj, attr), new))


def _text_ratios(m: AxisMap, rotation: int) -> Tuple[float, float]:
    """文字の進む向きと、行の並ぶ向きの比。90/270 の向きの文字は、画面の横が文字の縦になる。"""
    return (m.sy, m.sx) if rotation in (90, 270) else (m.sx, m.sy)


def _plan_revert(
    changes: List[_Change], info: DictRevertInfo, m: AxisMap, rotation: int
) -> None:
    """「戻す」で書き戻す位置と行間。"""
    _add(changes, info, "bbox", m.rect(info.bbox))
    _add(changes, info, "origin_x", m.x(info.origin_x))
    _add(changes, info, "origin_y", m.y(info.origin_y))
    if info.line_pitch is not None:
        _add(
            changes, info, "line_pitch", info.line_pitch * _text_ratios(m, rotation)[1]
        )


def _plan_element(changes: List[_Change], el: Element, m: AxisMap) -> None:
    _add(changes, el, "bbox", m.rect(el.bbox))
    if isinstance(el, TextElement):
        _plan_text(changes, el, m)
    elif isinstance(el, LineElement):
        _add(changes, el, "x0", m.x(el.x0))
        _add(changes, el, "y0", m.y(el.y0))
        _add(changes, el, "x1", m.x(el.x1))
        _add(changes, el, "y1", m.y(el.y1))
    elif isinstance(el, RectElement):
        _add(changes, el, "rect", m.rect(el.rect))
    elif isinstance(el, PathElement):
        _add(changes, el, "d", map_path_d(el.d, m))
    elif isinstance(el, ImageElement):
        _add(changes, el, "rect", m.rect(el.rect))
        if el.clip_d:
            _add(changes, el, "clip_d", map_path_d(el.clip_d, m))


_STRETCH_EPS = 1e-9


def _plan_text(changes: List[_Change], el: TextElement, m: AxisMap) -> None:
    """文字の位置と大きさ。字の大きさ・行間は文字の縦の比で写し、残った横の比を伸び率に持つ。"""
    _add(changes, el, "origin_x", m.x(el.origin_x))
    _add(changes, el, "origin_y", m.y(el.origin_y))
    along, across = _text_ratios(m, el.rotation)
    if along != across:
        k = el.stretch_x * along / across
        # 伸ばして元へ戻したときに、計算の誤差で伸び率が残らないようにする
        _add(changes, el, "stretch_x", 1.0 if abs(k - 1.0) < _STRETCH_EPS else k)
    if across == 1.0:
        return
    _add(changes, el, "font_size", el.font_size * across)
    if el.line_pitch is not None:
        _add(changes, el, "line_pitch", el.line_pitch * across)
    # 「戻す」で書き戻す控えの大きさも、同じ比で変える
    for owner in filter(None, (el, el.dict_revert)):
        if owner.reflow_size is not None:
            _add(changes, owner, "reflow_size", owner.reflow_size * across)
        ms = owner.manual_style
        if ms is not None and ms.size is not None:
            new = dataclasses.replace(ms, size=ms.size * across)
            _add(changes, owner, "manual_style", new)


# 細い塗りの罫線 (`model/cell_frame.py` の `is_thin_fill`) は、線と同じく拡大縮小で太さを変えない。
# ただし同じ向きのものが狭い間隔で何本も並んでいれば、バーコードや帯を積んだ塗りの一部とみなして
# 普通に伸ばす (太さだけ残すと、間隔との比が変わって形が崩れる)。
# 画面のプレビュー (`scale-preview.js` の `findRules`) と同じ条件に保つ。
_RULE_PACK_RANGE = 10.0  # この距離 (pt) の中に
_RULE_PACK_COUNT = 3  # ほかの細い矩形がこの本数以上あれば、並びの一部とみなす
_RULE_SCAN_MAX = 200  # 1 本ごとに見る近所の上限 (矩形の多いページで固まらないように)


def _rule_ids(picked: Sequence[Element]) -> set:
    """`picked` のうち、罫線とみなす塗り矩形の id。"""
    ids: set = set()
    thin = [e for e in picked if is_thin_fill(e)]
    for vertical in (False, True):
        # (短辺方向の中心, 長辺の始まり, 長辺の終わり, id)
        spans = sorted(
            (r.x + r.w / 2, r.y, r.y1, e.id)
            if vertical
            else (r.y + r.h / 2, r.x, r.x1, e.id)
            for e in thin
            for r in (e.rect,)
            if (r.w < r.h) == vertical
        )
        ids.update(s[3] for i, s in enumerate(spans) if not _is_packed(spans, i))
    return ids


def _is_packed(spans: list, i: int) -> bool:
    """i 番目の近くに、長辺が半分以上重なる矩形が `_RULE_PACK_COUNT` 本以上並んでいるか。"""
    center, lo, hi, _id = spans[i]
    count = 0
    for step in (-1, 1):
        for n in range(1, _RULE_SCAN_MAX + 1):
            j = i + step * n
            if not 0 <= j < len(spans):
                break
            c, a, b, _other = spans[j]
            if abs(c - center) > _RULE_PACK_RANGE:
                break
            if min(hi, b) - max(lo, a) >= min(hi - lo, b - a) / 2:
                count += 1
                if count >= _RULE_PACK_COUNT:
                    return True
    return False


def pinned_axes(els: Sequence[Element], u: Rect) -> Tuple[bool, bool]:
    """罫線だけを選んだときの、伸ばせない軸 (横, 縦)。`u` は選んだ要素の箱の和。

    罫線は太さを変えずに中心だけを写すので、太さの向きへ伸ばすと位置だけがずれる。離れた罫線の
    組は間隔が伸びるので当てない。画面の `scale-preview.js` の `pinnedAxes` と同じ条件に保つ。
    """
    if min(u.w, u.h) > RULE_MAX_THICKNESS:
        return False, False
    rules = _rule_ids(els)
    if any(e.id not in rules for e in els):
        return False, False
    vertical = {e.rect.w < e.rect.h for e in els}
    return (
        vertical == {True} and u.w <= RULE_MAX_THICKNESS,
        vertical == {False} and u.h <= RULE_MAX_THICKNESS,
    )


def _plan_rule(changes: List[_Change], el: RectElement, m: AxisMap) -> None:
    _add(changes, el, "bbox", _map_rule(el, el.bbox, m))
    _add(changes, el, "rect", _map_rule(el, el.rect, m))


def _map_rule(el: RectElement, r: Rect, m: AxisMap) -> Rect:
    """罫線とみなす矩形を、太さを変えずに中心だけ動かして写す。"""
    out = m.rect(r)
    if el.rect.w < el.rect.h:
        return Rect(out.x + (out.w - r.w) / 2, out.y, r.w, out.h)
    return Rect(out.x, out.y + (out.h - r.h) / 2, out.w, r.h)


class MoveCommand(ChangeCommand):
    """選んだ要素を (dx, dy) だけ平行移動し、最前面へ上げる。

    座標そのものを書き換えるので、範囲削除・選択・辞書照合・書き出しは何も変えずに
    動いた先の位置を読む。折返し置換の「戻す」が原文の行を元の位置へ出さないよう、
    `dict_revert` の座標と、隠した後続行 (`extra_ids`) も同じ量だけ動かす。
    1 つでも動かせない要素があれば ValueError を投げる (何も書き換えない)。
    """

    def __init__(self, page: Page, elements: Sequence[Element], dx: float, dy: float):
        super().__init__(page)
        picked = sorted(elements, key=lambda e: e.z)
        self._changes = _plan_map(picked, page.elements, AxisMap(tx=dx, ty=dy))
        # 隠した後続行も上げる (「戻す」で出したときに、塗りの下へ隠れないように)
        top = max((e.z for e in page.elements), default=0)
        for i, el in enumerate(with_followers(picked, page.elements), start=1):
            self._set(el, z=top + i)


class ScaleCommand(ChangeCommand):
    """選んだ要素を、点 (ox, oy) を動かさずに横 sx 倍・縦 sy 倍にする。

    移動と同じく座標と字の大きさそのものを書き換える。線の太さと重なり順は変えない。
    """

    def __init__(
        self,
        page: Page,
        elements: Sequence[Element],
        ox: float,
        oy: float,
        sx: float,
        sy: float,
    ):
        super().__init__(page)
        m = AxisMap.scale_about(ox, oy, sx, sy)
        self._changes = _plan_map(elements, page.elements, m)


class TransferCommand(ChangeCommand):
    """要素を別のページへ移す (切り取り + 貼り付け)。(dx, dy) だけ動かし、dst の最前面へ置く。

    折返し置換の削除済み後続行 (`dict_revert.extra_ids`) も一緒に移す。置き去りにすると
    「戻す」が元のページの存在しない行を探してしまうため。undo は src の元の添字へ
    挿し戻すので、並び (描画順) も元どおりになる。
    """

    def __init__(
        self, src: Page, dst: Page, elements: List[Element], dx: float, dy: float
    ):
        super().__init__(src, dst)
        self._src = src
        self._dst = dst
        picked = sorted(elements, key=lambda e: e.z)
        self._changes = _plan_map(picked, src.elements, AxisMap(tx=dx, ty=dy))
        self._moved = with_followers(picked, src.elements)
        pos = {id(e): i for i, e in enumerate(src.elements)}
        self._src_index = sorted((pos[id(e)], e) for e in self._moved if id(e) in pos)
        # 後続行も上げる (貼り先の要素の下に残らないように)
        top = max((e.z for e in dst.elements), default=0)
        for i, el in enumerate(self._moved, start=1):
            self._set(el, z=top + i)

    def redo(self) -> None:
        _remove(self._src.elements, self._moved)
        self._dst.elements.extend(self._moved)
        super().redo()

    def undo(self) -> None:
        _remove(self._dst.elements, self._moved)
        for i, e in self._src_index:  # 添字の昇順に挿すと元の位置へ戻る
            self._src.elements.insert(i, e)
        super().undo()


def clone_for_paste(
    snapshot: Sequence[Element],
    dx: float,
    dy: float,
    top_z: int,
) -> List[Element]:
    """要素を複製して (dx, dy) 動かし、z を ``top_z + 1`` から元の順で振り直す。

    写しは新しい id で作る (`fresh_copy`)。折返し置換の復元情報 (`dict_revert`) は複製元の
    後続行を指すので持たせない。罫線の枠の印 (`frame_for`) は、同じく写した文字の新しい id へ
    付け替える (写していない文字の id は落とす)。``snapshot`` は書き換えない。
    """
    clones: List[Element] = []
    new_ids: Dict[int, int] = {}
    for el in sorted(snapshot, key=lambda e: e.z):
        clone = fresh_copy(el)
        new_ids[el.id] = clone.id
        if isinstance(clone, TextElement):
            clone.dict_revert = None
        clones.append(clone)
    for clone in clones:
        if isinstance(clone, (LineElement, RectElement)) and clone.frame_for:
            moved = frozenset(new_ids[i] for i in clone.frame_for if i in new_ids)
            clone.frame_for = moved or None
        if clone.follows:
            clone.follows = frozenset(new_ids.get(i, 0) for i in clone.follows) - {0}
    _apply(_plan_map(clones, (), AxisMap(tx=dx, ty=dy)))
    for i, clone in enumerate(clones, start=1):
        clone.z = top_z + i
    return clones


def fit_move(u: Rect, pg: Page, dx: float, dy: float) -> Tuple[float, float]:
    """``u`` を (dx, dy) 動かした先がページ内に収まるよう補正した移動量を返す。

    ページより大きいときは左上へ寄せる。
    """
    x = min(max(u.x + dx, 0.0), max(0.0, pg.width_pt - u.w))
    y = min(max(u.y + dy, 0.0), max(0.0, pg.height_pt - u.h))
    return x - u.x, y - u.y
