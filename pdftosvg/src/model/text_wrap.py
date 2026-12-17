"""置換語を行に分ける純粋関数 (改行の正規化と自動折返し)。

純 Python (Qt / PyMuPDF 非依存)。幅は `fonts.estimate_text_width` の概算で測る。

折返しの流儀:
- 和文 (全角・CJK) は 1 文字ずつ詰める。次の 1 文字が行頭禁則なら現在行へ追い込み
  (連続は追わない)、行末が行末禁則ならその文字を次行へ送る。
- 欧文は空白で区切って語単位で詰め、1 語が枠幅を超えるときだけ文字単位に落とす。
- 1 行には最低 1 文字置く (`box_w <= 0` でも必ず進む)。
"""

from __future__ import annotations

import re
import unicodedata
from typing import List, Optional

from .elements import Rect, TextElement, local_box
from .fonts import WIDTH_OVERFLOW_TOL, estimate_text_width, is_width_overflow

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

# 1 文字ずつ詰める文字。`dictionary/apply.py` の `_CJK` と同じ範囲に、半角カナ (`ｦ-ﾟ`) を足す。
_CJK = re.compile(r"[぀-ヿ㐀-䶿一-鿿豈-﫿ｦ-ﾟ]")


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
    return bool(_CJK.match(ch)) or unicodedata.east_asian_width(ch) in ("W", "F")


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


class _Wrapper:
    """1 段を `box_w` 以内の行へ詰める状態機械。"""

    def __init__(self, font_size: float, box_w: float) -> None:
        self._fs = font_size
        self._box_w = box_w
        self.lines: List[str] = []
        self._cur = ""
        # 現在行が行頭禁則の追い込みを既に 1 回使ったか (連続は追わない)。
        self._pulled = False

    def _fits(self, s: str) -> bool:
        return estimate_text_width(s, self._fs) <= self._box_w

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
        for ch in word:
            self._put_char(ch)

    def _put_space(self, ch: str) -> None:
        # 行頭の空白と、枠からあふれる空白は捨てる (折返し位置になる)。
        if self._cur and self._fits(self._cur + ch):
            self._cur += ch

    def run(self, para: str) -> List[str]:
        for tok in _tokenize(para):
            if tok.isspace():
                self._put_space(tok)
            elif len(tok) == 1 and _is_char_unit(tok):
                self._put_char(tok)
            else:
                self._put_word(tok)
        self.lines.append(self._cur.rstrip())
        return self.lines


def wrap_lines(text: str, font_size: float, box_w: float, *, auto: bool) -> List[str]:
    r"""`\n` で段に分け、`auto` なら各段を `box_w` 以内に折って行のリストを返す。

    空文字は `[""]`。
    """
    paras = text.split("\n")
    if not auto:
        return paras
    out: List[str] = []
    for para in paras:
        out.extend(_Wrapper(font_size, box_w).run(para))
    return out


def _target_lines(
    text: str, font_size: float, box_w: float, *, auto: bool
) -> List[str]:
    """置換語を描く行に分ける。`element_lines` と未適用の候補の判定が共有する唯一の分け方。

    `auto` のときだけ自動折返しを効かせる。1 行の語の置換 (`auto` なし) は改行の指定でだけ
    分け、長い語は今どおり 1 行で圧縮する。自動折返しでも、幅超過の警告に掛からない段は
    折らない。許容倍率の内側で収まっていた語を折ると、今まで 1 行で出ていた置換の出力が
    変わってしまうため。
    """
    paras = wrap_lines(text, font_size, box_w, auto=False)
    if not auto:
        return paras
    out: List[str] = []
    for para in paras:
        if is_width_overflow(para, font_size, box_w):
            out.extend(wrap_lines(para, font_size, box_w, auto=True))
        else:
            out.append(para)
    return out


def _is_auto_wrap(el: TextElement) -> bool:
    """自動折返しを効かせる要素か (折返し連結の置換か手動の上書き)。"""
    return el.wrap_align is not None or el.manual_cover


def element_lines(el: TextElement) -> List[str]:
    """置換済みの要素が描く行のリスト。書き出しと警告の判定が同じ分け方を使うための入口。

    自動折返しは折返し連結の置換 (`wrap_align` あり) と手動の上書きだけに効かせる。
    幅は「回転前の箱」(`local_box`) の幅 (向きのある文字では表示上の bbox の高さになる)。
    """
    auto = _is_auto_wrap(el)
    return _target_lines(
        el.text, el.font_size, local_box(el.bbox, el.rotation).w, auto=auto
    )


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
) -> Optional[str]:
    """置換語 `text` を `box` へ置いたときの警告種別。`pitch` が None なら
    `font_size * LINE_PITCH_RATIO`。置換済みの要素と未適用の候補が同じ入口で判定する。
    `max_lines` は元の行数 (単独行の語は 1、上書きは None)。"""
    lines = _target_lines(text, font_size, box.w, auto=auto)
    p = pitch or font_size * LINE_PITCH_RATIO
    return overflow_kind(lines, font_size, box.w, box.h, p, max_lines)


def element_overflow(el: TextElement) -> Optional[str]:
    """置換済みの要素の警告種別 (`element_lines` と同じ行分け、同じ「回転前の箱」)。"""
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
        local_box(el.bbox, el.rotation),
        el.line_pitch,
        auto=auto,
        max_lines=max_lines,
    )
