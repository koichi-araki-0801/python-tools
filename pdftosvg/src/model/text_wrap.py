"""置換語を行に分ける純粋関数 (改行の正規化と自動折返し)。

純 Python (Qt / PyMuPDF 非依存)。幅は `fonts.estimate_text_width` の概算で測る。

折返しの流儀:
- 和文 (全角・CJK) は 1 文字ずつ詰める。次の 1 文字が行頭禁則なら現在行へ追い込み
  (連続は追わない)、行末が行末禁則ならその文字を次行へ送る。
- 欧文は空白で区切って語単位で詰め、1 語が枠幅を超えるときだけ文字単位に落とす。
- 1 行には最低 1 文字置く (`box_w <= 0` でも必ず進む)。
- 語の単位を保つ折り方 (`keep_runs`) では、漢字の連なりとカタカナの連なりもそれぞれ
  1 語として詰める (境目では折れてよい)。折返し連結の置換を元の行数へ収めるとき
  (`_fit_lines`) にだけ使う。
"""

from __future__ import annotations

import re
import unicodedata
from typing import List, Literal, Optional, Tuple

from .elements import Rect, TextElement, local_box
from .fonts import (
    WIDTH_OVERFLOW_TOL,
    fits_width,
    is_width_overflow,
)
from .text_style import draw_pitch, draw_size, fixed_size, is_raw_text

# 改行・上書きの行間隔 = `font_size * LINE_PITCH_RATIO`。
LINE_PITCH_RATIO = 1.2

# 行頭に置かない文字 (閉じ括弧・句読点・小書きかな・長音など)。
_NO_LINE_START = frozenset(
    "、。，．）」』】〕・ー々ぁぃぅぇぉっゃゅょァィゥェォッャュョ！？"
)
# 行末に置かない文字 (開き括弧)。
_NO_LINE_END = frozenset("（「『【〔")

# 折返しで 1 まとまりに保つ括弧 (開き -> 閉じ)。
_BRACKET_PAIRS = {"(": ")", "（": "）", "［": "］", "[": "]", "【": "】", "「": "」"}

# 字を小さくして元の行数へ収めるときの下限 (元の大きさに対する倍率) と刻み。
# 縮めるのは元の行数を超えるときだけ (語が割れているだけでは縮めない)。
FIT_MIN_SCALE = 0.55
FIT_STEP = 0.05

# 語の単位を保つ折り方で 1 語にまとめる文字。漢字の連なりとカタカナの連なりは別の語にする
# (「外国債券 / インデックスファンド」の境目は語の境目)。ひらがな・中黒・句読点はどちらにも
# 入れず、1 文字ずつ置いてその前後で折れるようにする。
# ヶ・ヵ は「3ヶ月」のように漢字と続けて読むので漢字側に置く。
_KANJI = r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"  # 統合漢字と互換漢字
_KANJI_CHAR = re.compile(f"[{_KANJI}ヵヶ]")
_KANA_CHAR = re.compile(r"[ァ-ヴヷ-ヺｦ-ﾟ]")
# 直前の字の連なりに付く記号 (繰り返し記号と長音)。先頭なら 々 は漢字、ほかはカタカナ。
_FOLLOW_CHAR = frozenset("々ーヽヾｰ")

_RunKind = Literal["kanji", "kana"]

# 1 文字ずつ詰める文字: かな・カナ・漢字・半角カナ。見た目の似た別の字が混ざっても気付けないので、
# 範囲の端は文字の番号で書く。
CJK_CHAR = re.compile(f"[\\u3040-\\u30ff{_KANJI}\\uff66-\\uff9f]")


def normalize_newlines(text: str) -> str:
    r"""改行を `\n` に揃え、前後の空行を落とし、連続する空行を 1 行に詰める。

    空白だけの行は空行として扱う。文字を含む行の末尾空白は残す。
    """
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: List[str] = []
    for line in lines:
        if line.strip():
            out.append(line)
        elif out and out[-1] != "":
            out.append("")
    while out and out[-1] == "":
        out.pop()
    return "\n".join(out)


def _is_char_unit(ch: str) -> bool:
    """1 文字ずつ詰める文字か (CJK または東アジア全角・広幅)。"""
    return bool(CJK_CHAR.match(ch)) or unicodedata.east_asian_width(ch) in ("W", "F")


def _bracket_end(para: str, start: int) -> int:
    """`para[start]` の開き括弧に対応する閉じの位置。入れ子は外側で閉じる。無ければ -1。"""
    opener = para[start]
    closer = _BRACKET_PAIRS[opener]
    depth = 0
    for i in range(start, len(para)):
        if para[i] == opener:
            depth += 1
        elif para[i] == closer:
            depth -= 1
            if depth == 0:
                return i
    return -1


def _tokenize(para: str) -> List[str]:
    """段を「和文 1 文字」「欧文の語」「空白 1 文字」「括弧のまとまり」のトークンに分ける。

    閉じがあり中身に空白を含まない括弧は、中身ごと 1 トークンにして途中で折らない
    (例 `（US＄）`)。
    欧文の語の途中の半角の開き括弧 (`f(x)`) はまとめず、語のまま扱う。
    """
    tokens: List[str] = []
    word = ""
    i = 0
    while i < len(para):
        ch = para[i]
        end = -1
        if ch in _BRACKET_PAIRS and (not word or _is_char_unit(ch)):
            end = _bracket_end(para, i)
        # 空白を含む括弧書きは折れる余地を残すため、まとめない。
        if end > i and not any(c.isspace() for c in para[i:end]):
            if word:
                tokens.append(word)
                word = ""
            tokens.append(para[i : end + 1])
            i = end + 1
            continue
        i += 1
        if _is_char_unit(ch) or ch.isspace():
            if word:
                tokens.append(word)
                word = ""
            tokens.append(ch)
        else:
            word += ch
    if word:
        tokens.append(word)
    return tokens


def _run_kind(ch: str, prev: Optional[_RunKind]) -> Optional[_RunKind]:
    """`ch` が属する連なりの種類。`prev` は直前の字の種類。連なりの字でなければ None。"""
    if ch in _FOLLOW_CHAR:
        return prev or ("kanji" if ch == "々" else "kana")
    if _KANJI_CHAR.match(ch):
        return "kanji"
    if _KANA_CHAR.match(ch):
        return "kana"
    return None


def _join_runs(tokens: List[str]) -> List[str]:
    """続く同じ種類 (漢字かカタカナ) の 1 文字トークンを 1 トークン (連なり) にまとめる。

    例: 「為替ヘッジ付き」は 為替 / ヘッジ / 付 / き になる。
    """
    out: List[str] = []
    prev: Optional[_RunKind] = None
    for tok in tokens:
        kind = _run_kind(tok, prev) if len(tok) == 1 else None
        if kind is not None and kind == prev:
            out[-1] += tok
        else:
            out.append(tok)
        prev = kind
    return out


def _is_run(tok: str) -> bool:
    """漢字・カタカナ (と付く記号) だけのトークンか。"""
    return all(_run_kind(c, None) is not None for c in tok)


def _is_bracket_group(tok: str) -> bool:
    """括弧のまとまり (`_tokenize` が 1 トークンにした括弧書き) か。"""
    return (
        len(tok) > 1 and tok[0] in _BRACKET_PAIRS and tok[-1] == _BRACKET_PAIRS[tok[0]]
    )


class _Wrapper:
    """1 段を `box_w` 以内の行へ詰める状態機械。

    `keep_runs` なら漢字の連なり・カタカナの連なりも 1 語として詰める。語 (連なり・欧文の語・
    括弧のまとまり) が 1 行に入らず文字単位へ落ちたら `split_unit` を立てる。
    """

    def __init__(self, font_size: float, box_w: float, keep_runs: bool = False) -> None:
        self._fs = font_size
        self._box_w = box_w
        self._keep_runs = keep_runs
        self.split_unit = False
        self.lines: List[str] = []
        self._cur = ""
        # 現在行が行頭禁則の追い込みを既に 1 回使ったか (連続は追わない)。
        self._pulled = False

    def _fits(self, s: str) -> bool:
        return fits_width(s, self._fs, self._box_w)

    def _flush(self) -> None:
        """現在行を確定して次行を始める。行末禁則の文字は次行の先頭へ送る。"""
        cur = self._cur.rstrip()
        carry = ""
        if len(cur) > 1 and cur[-1] in _NO_LINE_END:
            carry = cur[-1]
            cur = cur[:-1]
        self.lines.append(cur)
        self._cur = carry
        self._pulled = False

    def _put_char(self, ch: str) -> None:
        if not self._cur or self._fits(self._cur + ch):
            self._cur += ch
        elif ch in _NO_LINE_START and not self._pulled:
            self._cur += ch
            self._pulled = True
        else:
            self._flush()
            self._cur += ch

    def _put_word(self, word: str) -> None:
        if self._fits(self._cur + word):
            self._cur += word
            return
        if self._cur:
            self._flush()
        if self._fits(self._cur + word):
            self._cur += word
            return
        self.split_unit = True
        for ch in word:
            self._put_char(ch)

    def _put_space(self, ch: str) -> None:
        # 行頭の空白と、枠からあふれる空白は捨てる (折返し位置になる)。
        if self._cur and self._fits(self._cur + ch):
            self._cur += ch

    def run(self, para: str) -> List[str]:
        tokens = _tokenize(para)
        if self._keep_runs:
            tokens = _join_runs(tokens)
        for tok in tokens:
            if tok.isspace():
                self._put_space(tok)
            elif len(tok) == 1 and _is_char_unit(tok):
                self._put_char(tok)
            else:
                self._put_word(tok)
        self.lines.append(self._cur.rstrip())
        return self.lines


def _target_lines(
    text: str, font_size: float, box_w: float, *, auto: bool
) -> List[str]:
    """置換語を描く行に分ける。`element_lines` と未適用の候補の判定が共有する唯一の分け方。

    `auto` のときだけ自動折返しを効かせる。1 行の語の置換 (`auto` なし) は改行の指定でだけ
    分け、長い語は今どおり 1 行で圧縮する。自動折返しでも、幅超過の警告に掛からない段は
    折らない。許容倍率の内側で収まっていた語を折ると、今まで 1 行で出ていた置換の出力が
    変わってしまうため。
    """
    return _layout_lines(text, font_size, box_w, auto=auto)[0]


def _layout_lines(
    text: str, font_size: float, box_w: float, *, auto: bool, keep_runs: bool = False
) -> Tuple[List[str], bool]:
    """`_target_lines` の本体。行と、語を文字単位へ落とした段があったかを返す。"""
    paras = text.split("\n")
    if not auto:
        return paras, False
    out: List[str] = []
    split = False
    for para in paras:
        if not is_width_overflow(para, font_size, box_w):
            out.append(para)
            continue
        wrapper = _Wrapper(font_size, box_w, keep_runs)
        out.extend(wrapper.run(para))
        split = split or wrapper.split_unit
    return out, split


def _line_breaks(para: str, lines: List[str]) -> List[int]:
    """`lines` (`para` を折った行) の行の境目が `para` の何文字目の前にあるか。

    折返しは行頭・行末の空白を捨てるので、行の文字を `para` の中で順に探して位置を合わせる。
    """
    breaks: List[int] = []
    pos = 0
    for line in lines[:-1]:
        for ch in line:
            while pos < len(para) and para[pos] != ch:
                pos += 1
            pos += 1
        breaks.append(pos)
    return breaks


def _unit_spans(para: str) -> List[Tuple[int, int]]:
    """漢字の連なり・カタカナの連なりと括弧のまとまりの範囲 [start, end)。欧文の語は含めない。"""
    spans: List[Tuple[int, int]] = []
    pos = 0
    for tok in _join_runs(_tokenize(para)):
        if len(tok) > 1 and (_is_run(tok) or _is_bracket_group(tok)):
            spans.append((pos, pos + len(tok)))
        pos += len(tok)
    return spans


def _has_split_word(text: str, font_size: float, box_w: float) -> bool:
    """元の大きさ・今の折り方で、行の境目が連なりか括弧のまとまりの内側にある段があるか。

    許容倍率の内側で折らなかった段は割れていない。例: 「営業外収 / 益合計」は割れている、
    「売上高・ / 営業利益」は中黒の後ろで、「外国債券 / インデックス」は漢字とカタカナの
    境目で折れているので割れていない。
    """
    for para in text.split("\n"):
        if not is_width_overflow(para, font_size, box_w):
            continue
        lines = _Wrapper(font_size, box_w).run(para)
        spans = _unit_spans(para)
        for b in _line_breaks(para, lines):
            if any(start < b < end for start, end in spans):
                return True
    return False


def _shrink(
    text: str,
    font_size: float,
    box_w: float,
    max_lines: int,
    min_scale: float,
    *,
    keep_runs: bool,
) -> Optional[Tuple[List[str], float]]:
    """`FIT_STEP` 刻みで `min_scale` 倍まで縮め、行数が `max_lines` 以下になる最初の大きさ。

    `keep_runs` のときは語を文字単位へ落とさずに収まることも条件にする。無ければ None。
    """
    steps = int(round((1 - min_scale) / FIT_STEP))
    for k in range(1, steps + 1):
        size = round(font_size * (1 - FIT_STEP * k), 6)
        lines, split = _layout_lines(text, size, box_w, auto=True, keep_runs=keep_runs)
        if len(lines) <= max_lines and not (keep_runs and split):
            return lines, size
    return None


def _fit_without_shrink(
    text: str, size: float, box_w: float, max_lines: Optional[int]
) -> List[str]:
    """`size` のまま (縮めずに) 折った行。`_fit_lines` の手順 1〜2。

    行数が `max_lines` に収まり語が割れていれば、語の単位を保つ折り方で収まるときだけ
    そちらを使う。行数を超えるときは 1 文字単位の折り方のまま返す。
    """
    base = _target_lines(text, size, box_w, auto=True)
    if max_lines is None or len(base) > max_lines:
        return base
    if not _has_split_word(text, size, box_w):
        return base
    kept, split = _layout_lines(text, size, box_w, auto=True, keep_runs=True)
    if len(kept) <= max_lines and not split:
        return kept
    return base


def _fit_lines(
    text: str, font_size: float, box_w: float, max_lines: Optional[int]
) -> Tuple[List[str], float]:
    """折返し連結の置換語を元の行数 `max_lines` へ収める行と字の大きさ。

    1. 元の大きさで行数が収まり語が割れていなければ、そのまま (出力を変えない)。
    2. 行数は収まるが語が割れていれば、元の大きさのまま語の単位を保つ折り方を試す。
       行数が収まり語を割らずに済めばそれを使い、だめなら 1. の折り方のまま (縮めない)。
    3. 行数を超えれば、語の単位を保つ折り方、次に 1 文字単位の折り方で FIT_MIN_SCALE 倍まで。
    どれでも収まらないとき・明示の改行の段数が元の行数を超えるときは元の大きさのまま
    (上揃えで行を増やし、高さ超過の警告になる)。収めた結果の行数は元より少なくてよい。
    """
    base = _fit_without_shrink(text, font_size, box_w, max_lines)
    if max_lines is None or len(base) <= max_lines:
        return base, font_size
    if text.count("\n") + 1 > max_lines:
        return base, font_size
    found = _shrink(
        text, font_size, box_w, max_lines, FIT_MIN_SCALE, keep_runs=True
    ) or _shrink(text, font_size, box_w, max_lines, FIT_MIN_SCALE, keep_runs=False)
    return found or (base, font_size)


def _is_auto_wrap(el: TextElement) -> bool:
    """自動折返しを効かせる要素か (折返し連結の置換か手動の上書き)。"""
    return el.wrap_align is not None or el.manual_cover


def _place_lines(
    text: str,
    font_size: float,
    box_w: float,
    *,
    auto: bool,
    max_lines: Optional[int],
    fixed: Optional[float],
) -> Tuple[List[str], float]:
    """置換語の行と字の大きさ。`element_layout` と `target_overflow` の共通の分け方。

    折返し連結 (`auto` で `max_lines` あり) は元の行数へ収まるよう縮めることがある。
    手で固定した大きさ `fixed` があれば、その大きさのまま語を割らない折り方だけを使い
    縮めない (行が増えれば高さ超過の警告になる)。
    """
    if auto and max_lines is not None:
        if fixed is not None:
            return _fit_without_shrink(text, fixed, box_w, max_lines), fixed
        return _fit_lines(text, font_size, box_w, max_lines)
    size = fixed if fixed is not None else font_size
    return _target_lines(text, size, box_w, auto=auto), size


def layout_box(el: TextElement) -> Rect:
    """文字を組むときの箱。「回転前の箱」(`local_box`) の幅を `stretch_x` で割ったもの。

    描くときに左端を動かさず横だけ `stretch_x` 倍するので、組む幅はその分だけ狭い。
    行分け・警告・上書きの字の大きさは、描く結果と食い違わないよう必ずこの幅で決める。
    """
    box = local_box(el.bbox, el.rotation)
    if el.stretch_x == 1.0:
        return box
    return Rect(box.x, box.y, box.w / el.stretch_x, box.h)


def estimated_width(el: TextElement) -> float:
    """行の幅の見積もり (`estimate_text_width`) と比べる、箱の幅。

    見積もりは、字幅の詰まった書体では実際より広い。行をつないだ元の文字は、実際の幅との比
    (`advance_ratio`) で箱の側を割って合わせる。書体を変えたら、その比は当てはまらない。
    """
    width = layout_box(el).w
    style = el.manual_style
    if not el.reflow or not is_raw_text(el) or (style is not None and style.family):
        return width
    return width / el.advance_ratio


def _reflow_layout(el: TextElement) -> Tuple[List[str], float]:
    """幅を引き直した文字の行と字の大きさ。縮めず、入らなければ行を増やす。

    行数が増えない範囲で、語の途中で折れない分け方を選ぶ。
    """
    size = draw_size(el)
    box_w = estimated_width(el)
    count = len(_target_lines(el.text, size, box_w, auto=True))
    return _fit_without_shrink(el.text, size, box_w, count), size


def element_layout(el: TextElement) -> Tuple[List[str], float]:
    """置換済みの要素が描く行と字の大きさ。書き出しと警告の判定が同じ分け方を使うための入口。

    自動折返しは折返し連結の置換 (`wrap_align` あり) と手動の上書きだけに効かせる。
    折返し連結の置換は元の行数へ収まるよう字を小さくすることがある (`_fit_lines`)。
    手で大きさを固定した要素はその大きさで分け、縮めない。
    大きさはモデルへ書き込まず、呼ぶたびに求める。
    幅は `layout_box` の幅 (向きのある文字では表示上の bbox の高さから決まる)。
    """
    if el.reflow:
        return _reflow_layout(el)
    box_w = layout_box(el).w
    max_lines = el.wrap_line_count if el.wrap_align is not None else None
    return _place_lines(
        el.text,
        el.font_size,
        box_w,
        auto=_is_auto_wrap(el),
        max_lines=max_lines,
        fixed=fixed_size(el),
    )


def element_lines(el: TextElement) -> List[str]:
    """置換済みの要素が描く行のリスト (`element_layout` の行)。"""
    return element_layout(el)[0]


def cover_line_count(text: str, font_size: float, box_w: float) -> int:
    """上書きの語を `font_size` で `box_w` に置いたときの行数。書き出し (`element_lines`) と
    同じ分け方なので、字の大きさの決定と実際の描画で行数が食い違わない。"""
    return len(_target_lines(text, font_size, box_w, auto=True))


def overflow_kind(
    lines: List[str],
    font_size: float,
    box_w: float,
    box_h: float,
    pitch: float,
    max_lines: Optional[int] = None,
) -> Optional[str]:
    """行のリストが枠からあふれるか。高さ ("height_overflow") を先に見て、次に行ごとの幅
    ("width_overflow")。どちらでもなければ None。

    `max_lines` (元の行数) があれば、行数がそれを超えたときだけ高さ超過にする。元の行へ
    下揃えで収める置き方なので、行数が同じなら高さは測らない。`max_lines` が無い (上書き
    など元の行数を持たない) ときは、行数 * 行間が `box_h` を許容倍率超えたら高さ超過にする。
    1 行は後者では判定しない。
    """
    if max_lines is not None:
        too_tall = len(lines) > max_lines
    else:
        too_tall = len(lines) > 1 and len(lines) * pitch > box_h * WIDTH_OVERFLOW_TOL
    if too_tall:
        return "height_overflow"
    if any(is_width_overflow(ln, font_size, box_w) for ln in lines):
        return "width_overflow"
    return None


def target_overflow(
    text: str,
    font_size: float,
    box: Rect,
    pitch: Optional[float],
    *,
    auto: bool,
    max_lines: Optional[int],
    fixed: Optional[float] = None,
) -> Optional[str]:
    """置換語 `text` を `box` へ置いたときの警告種別。`pitch` が None なら
    `font_size * LINE_PITCH_RATIO`。置換済みの要素と未適用の候補が同じ入口で判定する。
    `max_lines` は元の行数 (単独行の語は 1、上書きは None)。折返し連結 (`auto` で
    `max_lines` あり) は `element_layout` と同じく縮めた大きさで判定する。行間は元のまま。
    `fixed` (手で固定した大きさ) があればその大きさで分けて測る。"""
    lines, size = _place_lines(
        text, font_size, box.w, auto=auto, max_lines=max_lines, fixed=fixed
    )
    p = pitch or (fixed if fixed is not None else font_size) * LINE_PITCH_RATIO
    return overflow_kind(lines, size, box.w, box.h, p, max_lines)


def element_overflow(el: TextElement) -> Optional[str]:
    """置換済みの要素の警告種別 (`element_lines` と同じ行分け、同じ「回転前の箱」)。"""
    if el.reflow:
        lines, size = _reflow_layout(el)
        pitch = draw_pitch(el) or size * LINE_PITCH_RATIO
        box_w, box_h = estimated_width(el), layout_box(el).h
        return overflow_kind(lines, size, box_w, box_h, pitch, el.wrap_line_count)
    auto = _is_auto_wrap(el)
    if el.manual_cover:
        max_lines = None
    elif el.wrap_align is not None:
        max_lines = el.wrap_line_count
    else:
        max_lines = 1
    return target_overflow(
        el.text,
        el.font_size,
        layout_box(el),
        draw_pitch(el),
        auto=auto,
        max_lines=max_lines,
        fixed=fixed_size(el),
    )
