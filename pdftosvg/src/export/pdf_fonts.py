"""PDF 書き出しで文字を描く書体を選び、PDF へ埋め込む単体の TTF を作る。

SVG はブラウザが字ごとに `font-family` の候補を前から試して描く。PDF では書体を自分で決めるので、
同じ順で字ごとに書体を選び、隣り合う同じ書体の字を 1 つの連なりにまとめる:

    "ab あい c"  ->  ("ab ", Arial) ("あい", BIZ UDPGothic) (" c", Arial)

候補 (`fonts.fallback_chain`) の各名前は、同梱フォント → システムのフォントの順に探す。その字を
cmap に持ち、埋め込みを禁じていない (OS/2 `fsType` の bit 1 が立っていない) 最初の書体を使う。
どれにも無い字は総称名に応じて同梱の和文フォントで描く。

フォントファイルを開く・読むのは `engine/sys_fonts.py` で、ここは選び方の論理だけを持つ。
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Dict, FrozenSet, List, Optional, Tuple

import config
from engine import sys_fonts
from model import fonts
from model.pdf_ops import FontFace

_GENERICS = ("serif", "sans-serif", "monospace")
_SERIF = "serif"
_SERIF_FALLBACK = "Noto Serif JP"  # 総称名が serif のときの最後の書体 (同梱)
_SANS_FALLBACK = "BIZ UDPGothic"  # それ以外の総称名の最後の書体 (同梱)
_FS_TYPE_RESTRICTED = 0x0002  # OS/2 fsType の bit 1: 埋め込み禁止


@dataclass(frozen=True)
class _Found:
    """探し当てた書体と、その書体が cmap に持つ文字コード。"""

    face: FontFace
    codes: FrozenSet[int]


_FACE_CACHE: Dict[Tuple[str, int, bool], Optional[_Found]] = {}


def _reset() -> None:
    """書体の探索のキャッシュを消す (テスト用)。"""
    _FACE_CACHE.clear()


def pick_runs(
    family: str, weight: int, italic: bool, text: str
) -> List[Tuple[str, FontFace]]:
    """`text` を「同じ書体で描ける連なり」に分ける。空の文字列は空の列になる。"""
    chain = fonts.fallback_chain(family, text)
    runs: List[Tuple[str, FontFace]] = []
    for ch in text:
        face = _face_for_char(chain, weight, italic, ord(ch))
        if runs and runs[-1][1] == face:
            runs[-1] = (runs[-1][0] + ch, face)
        else:
            runs.append((ch, face))
    return runs


def _face_for_char(chain: List[str], weight: int, italic: bool, code: int) -> FontFace:
    for name in chain:
        if name in _GENERICS:
            continue
        found = _find_face(name, weight, italic)
        if found is not None and code in found.codes:
            return found.face
    last = _SERIF_FALLBACK if chain[-1] == _SERIF else _SANS_FALLBACK
    found = _find_face(last, weight, italic)
    if found is None:
        raise FileNotFoundError(f"同梱フォントが見つかりません: {last}")
    return found.face


def _find_face(name: str, weight: int, italic: bool) -> Optional[_Found]:
    """名前と太さ・斜体から書体を探す。使える書体が無ければ `None`。"""
    key = (name, weight, italic)
    if key not in _FACE_CACHE:
        found = _find_bundled(name, weight)
        if found is None:
            found = _find_system(name, weight, italic)
        _FACE_CACHE[key] = found
    return _FACE_CACHE[key]


def _find_bundled(name: str, weight: int) -> Optional[_Found]:
    """同梱フォントから探す。同梱は斜体を持たないので `italic` は見ない。"""
    if name in fonts.BUNDLED_VARIABLE:
        filename = fonts.BUNDLED_VARIABLE[name]
    else:
        bucket = fonts.static_weight_bucket(name, weight)
        filename = fonts.BUNDLED_FONTS.get((name, bucket))
        weight = bucket
    if filename is None:
        return None
    try:
        return _make_found(str(config.font_path(filename)), 0, weight, False)
    except FileNotFoundError:
        return None


def _system_names(name: str, weight: int, italic: bool) -> List[Tuple[str, bool]]:
    """システムのフォントを引く名前の候補と、その名前が斜体の書体か。最後は名前そのもの。"""
    bold = weight >= fonts.BOLD_MIN_WEIGHT
    names: List[Tuple[str, bool]] = []
    if bold and italic:
        names.append((f"{name} Bold Italic", True))
    if bold:
        names += [(f"{name} Bold", False), (f"{name} Demibold", False)]
    if italic:
        names.append((f"{name} Italic", True))
    names.append((name, False))
    return names


def _find_system(name: str, weight: int, italic: bool) -> Optional[_Found]:
    for candidate, is_italic in _system_names(name, weight, italic):
        hit = sys_fonts.find_font_file(candidate)
        if hit is None:
            continue
        try:
            found = _make_found(hit[0], hit[1], weight, is_italic, use_font_weight=True)
        except Exception:  # noqa: BLE001 - 読めないフォントは次の候補へ
            continue
        if found is not None:
            return found
    return None


def _make_found(
    path: str, index: int, weight: int, italic: bool, *, use_font_weight=False
) -> Optional[_Found]:
    """ファイルから `_Found` を作る。埋め込みを禁じた書体は `None`。

    可変フォントは要求の太さを軸の範囲に丸めて使う。静的な書体の太さは、`use_font_weight` が
    真なら書体の OS/2 の値、偽なら `weight` (同梱のバケット) にする。
    """
    info = sys_fonts.face_info(path, index)
    if info.fs_type & _FS_TYPE_RESTRICTED:
        return None
    axis = info.weight_axis
    if axis is not None:
        weight = int(min(max(weight, axis[0]), axis[1]))
    elif use_font_weight:
        weight = info.weight_class
    face = FontFace(
        path, index, weight, italic, axis is not None, info.ascender, info.descender
    )
    return _Found(face, info.codes)


def advance(face: FontFace, text: str) -> float:
    """`text` の送り幅の合計 (1em あたり)。書体に無い字は `.notdef` の幅で数える。"""
    weight = face.weight if face.variable else None
    return sys_fonts.text_advance(face.path, face.index, weight, text)


@lru_cache(maxsize=None)
def font_bytes(face: FontFace) -> bytes:
    """`face` を PDF へ埋め込む単体の TTF のバイト列。

    字は絞らない (サブセットは PDF を書く最後に MuPDF がまとめて行う)。TTC は 1 つを取り出し、
    可変フォントは `face.weight` で全体をインスタンス化する (初回は 10 秒ほどかかる)。PyMuPDF は
    TTC の番号を受け取れず、可変フォントを既定の太さで描くため、ここで単体の静的な TTF にする。
    同じ書体には同じバイト列を返す。書き出しを何回に分けても PDF の書体が 1 組に畳まれる。
    """
    weight = face.weight if face.variable else None
    return sys_fonts.standalone_ttf(face.path, face.index, weight)
