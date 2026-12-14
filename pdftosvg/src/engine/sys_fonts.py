"""システムのフォントと埋め込みフォントから、グリフ番号 (GID) と文字・送り幅の表を作る。

ToUnicode の無い Type0 / Identity フォントの文字を戻すために、`engine/pdf_engine.py` が使う。
fontTools と標準ライブラリだけに依存し、PyMuPDF には触れない。

表の作り方:
- `to_unicode`: Unicode の cmap を GID から逆に引いたもの。1 つの GID に複数の文字があるときは
  印字可能な ASCII を優先し、無ければ U+00A0・U+00AD・制御文字・私用領域を除いた最小値を採る。
- `symbol_codes`: 記号フォントの cmap (3,0) の値 (0xF020 から 0xF0FF) から 0xF000 を引いた文字コード。
  私用領域の値なので `to_unicode` には入れない。
- `widths`: hmtx の送り幅を 1000 単位に換算したもの。

輪郭 (glyf の座標) は表に持たない。幅の種類が少ないフォントを確かめるときだけ、
`outlines_match` がその場で埋め込みフォントとシステムのフォントを開いて比べる。

システムのフォントの一覧は初回に 1 回だけ作る。埋め込みフォントは信頼できない入力なので、
バイト列の大きさと cmap の件数に上限を設け、fontTools の例外はすべて「表なし」にする。
"""
from __future__ import annotations

import hashlib
import io
import os
import re
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

from fontTools.ttLib import TTCollection, TTFont

_MAX_FONT_BYTES = 32 * 1024 * 1024  # 埋め込みフォントのバイト列の上限
_MAX_CMAP_ENTRIES = 65_536  # 1 フォントで読む cmap の件数の上限
_MAX_TABLE_CACHE = 64  # 埋め込みフォントの表のキャッシュ件数 (SHA-1 ごと)
_MAX_NAME_LEN = 31  # 接頭辞込みで切られる PDF のフォント名の長さ
_MAX_GLYPH_POINTS = 10_000  # 輪郭を比べる 1 字形の点数 (部品の数を含む) の上限
_MAX_OUTLINE_POINTS = 200_000  # 1 回の比較で展開する点数の合計の上限
_MAX_COMPONENT_DEPTH = 8  # 合成字形の部品を辿る深さの上限
_ON_CURVE = 0x01  # glyf の点の印のうちオンカーブの桁

_UNITS_PER_ADVANCE = 1000.0  # 送り幅の換算先 (PDF の 1000 単位)
_ASCII_FIRST = 0x20
_ASCII_LAST = 0x7E
_NO_BREAK_SPACE = 0x00A0
_SOFT_HYPHEN = 0x00AD
_PUA_FIRST = 0xE000
_PUA_LAST = 0xF8FF
_C0_LAST = 0x1F
_C1_FIRST = 0x7F
_C1_LAST = 0x9F
_SYMBOL_FIRST = 0xF020  # 記号フォントの cmap (3,0) の値の範囲
_SYMBOL_LAST = 0xF0FF
_SYMBOL_BASE = 0xF000
_SYMBOL_PLATFORM = 3  # Windows
_SYMBOL_ENCODING = 0  # Symbol
_NAME_ID_PS = 6
_NAME_ID_FULL = 4
_NAME_ID_FAMILY = 1
_NAME_ID_STYLE = 2
_FONT_SUFFIXES = ("mt", "ps", "regular")
_FONT_EXTS = (".ttf", ".otf", ".ttc")


@dataclass(frozen=True)
class GlyphTable:
    """1 つのフォントの GID から引く表。"""

    to_unicode: Dict[int, int]
    widths: Dict[int, float]
    symbol_codes: Dict[int, int]
    ps_name: str


# ── 名前の鍵 ──
def _normalize(name: str) -> str:
    return re.sub(r"[\s,_-]", "", (name or "").split("+", 1)[-1]).lower()


def _font_keys(name: str) -> Set[str]:
    """名前を照合する鍵の集合。サブセット接頭辞・31 文字の切り詰め・末尾の `MT` 等を吸収する。"""
    keys: Set[str] = set()
    for base in (_normalize(name), _normalize((name or "")[:_MAX_NAME_LEN])):
        if not base:
            continue
        keys.add(base)
        for suffix in _FONT_SUFFIXES:
            if base.endswith(suffix) and len(base) > len(suffix):
                keys.add(base[: -len(suffix)])
    return keys


# ── 表の作成 ──
def _pick_char(candidates: List[int]) -> Optional[int]:
    """1 つの GID に複数の文字があるときの選び方。選べる文字が無ければ `None`。"""
    ascii_chars = [c for c in candidates if _ASCII_FIRST <= c <= _ASCII_LAST]
    if ascii_chars:
        return min(ascii_chars)
    usable = [
        c
        for c in candidates
        if c not in (_NO_BREAK_SPACE, _SOFT_HYPHEN)
        and c > _C0_LAST
        and not _C1_FIRST <= c <= _C1_LAST
        and not _PUA_FIRST <= c <= _PUA_LAST
    ]
    return min(usable) if usable else None


def _read_cmaps(font: TTFont) -> Tuple[Dict[int, int], Dict[int, int]]:
    """cmap を GID から逆に引く。戻り値は (`to_unicode`, `symbol_codes`)。"""
    if "cmap" not in font:
        return {}, {}
    reverse_map = font.getReverseGlyphMap()
    by_gid: Dict[int, List[int]] = {}
    symbol_codes: Dict[int, int] = {}
    seen = 0
    for sub in font["cmap"].tables:
        is_symbol = (sub.platformID, sub.platEncID) == (_SYMBOL_PLATFORM, _SYMBOL_ENCODING)
        if not (sub.isUnicode() or is_symbol):
            continue
        for code, glyph_name in sub.cmap.items():
            seen += 1
            if seen > _MAX_CMAP_ENTRIES:
                break
            gid = reverse_map.get(glyph_name)
            if gid is None:
                continue
            if is_symbol:
                if _SYMBOL_FIRST <= code <= _SYMBOL_LAST:
                    symbol_codes.setdefault(gid, code - _SYMBOL_BASE)
                continue
            by_gid.setdefault(gid, []).append(code)
        if seen > _MAX_CMAP_ENTRIES:
            break
    to_unicode: Dict[int, int] = {}
    for gid, candidates in by_gid.items():
        picked = _pick_char(candidates)
        if picked is not None:
            to_unicode[gid] = picked
    return to_unicode, symbol_codes


def _read_widths(font: TTFont) -> Dict[int, float]:
    if "hmtx" not in font:
        return {}
    scale = _UNITS_PER_ADVANCE / font["head"].unitsPerEm
    metrics = font["hmtx"].metrics
    return {
        gid: metrics[name][0] * scale
        for gid, name in enumerate(font.getGlyphOrder())
        if name in metrics
    }


def _ps_name(font: TTFont) -> str:
    try:
        return font["name"].getDebugName(_NAME_ID_PS) or ""
    except Exception:  # noqa: BLE001 - 名前表が読めなくても表自体は作れる
        return ""


def _build_table(font: TTFont) -> GlyphTable:
    to_unicode, symbol_codes = _read_cmaps(font)
    return GlyphTable(to_unicode, _read_widths(font), symbol_codes, _ps_name(font))


# ── 埋め込みフォント ──
_TABLE_CACHE: "OrderedDict[bytes, Optional[GlyphTable]]" = OrderedDict()


def table_from_bytes(data: bytes) -> Optional[GlyphTable]:
    """埋め込みフォントのバイト列から表を作る。読めない・大きすぎるときは `None`。"""
    if not data or len(data) > _MAX_FONT_BYTES:
        return None
    digest = hashlib.sha1(data).digest()
    if digest in _TABLE_CACHE:
        _TABLE_CACHE.move_to_end(digest)
        return _TABLE_CACHE[digest]
    try:
        table: Optional[GlyphTable] = _build_table(TTFont(io.BytesIO(data), lazy=True))
    except Exception:  # noqa: BLE001 - 壊れたフォントはどんな例外でも「表なし」にする
        table = None
    _TABLE_CACHE[digest] = table
    if len(_TABLE_CACHE) > _MAX_TABLE_CACHE:
        _TABLE_CACHE.popitem(last=False)
    return table


# ── システムのフォント ──
_SYS_INDEX: Optional[Dict[str, Tuple[str, int]]] = None
_SYS_TABLES: Dict[Tuple[str, int], Optional[GlyphTable]] = {}


def _font_dirs() -> List[Path]:
    """システムのフォントの置き場のうち、存在するもの (テストが差し替える)。"""
    dirs = [Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        dirs.append(Path(local) / "Microsoft" / "Windows" / "Fonts")
    return [d for d in dirs if d.is_dir()]


def _reset() -> None:
    """一覧と表のキャッシュを消す (テスト用)。"""
    global _SYS_INDEX
    _SYS_INDEX = None
    _SYS_TABLES.clear()
    _TABLE_CACHE.clear()


def _open_font(path: str, idx: int) -> TTFont:
    if path.lower().endswith(".ttc"):
        return TTCollection(path, lazy=True).fonts[idx]
    return TTFont(path, lazy=True)


def _font_names(font: TTFont) -> List[str]:
    names = font["name"]
    family = names.getDebugName(_NAME_ID_FAMILY) or ""
    style = names.getDebugName(_NAME_ID_STYLE) or ""
    return [
        names.getDebugName(_NAME_ID_PS) or "",
        names.getDebugName(_NAME_ID_FULL) or "",
        family + style,
    ]


def _scan_dir(directory: Path, index: Dict[str, Tuple[str, int]]) -> None:
    try:
        paths = sorted(directory.iterdir())
    except OSError:
        return
    for path in paths:
        if path.suffix.lower() not in _FONT_EXTS:
            continue
        try:
            if path.suffix.lower() == ".ttc":
                fonts = TTCollection(str(path), lazy=True).fonts
            else:
                fonts = [TTFont(str(path), lazy=True)]
        except Exception:  # noqa: BLE001 - 読めないファイルは飛ばす
            continue
        for idx, font in enumerate(fonts):
            try:
                names = _font_names(font)
            except Exception:  # noqa: BLE001 - 名前表を読めないフォントは飛ばす
                continue
            for name in names:
                for key in _font_keys(name):
                    index.setdefault(key, (str(path), idx))


def _system_index() -> Dict[str, Tuple[str, int]]:
    global _SYS_INDEX
    if _SYS_INDEX is None:
        index: Dict[str, Tuple[str, int]] = {}
        for directory in _font_dirs():
            _scan_dir(directory, index)
        _SYS_INDEX = index
    return _SYS_INDEX


def _exact_keys(name: str) -> List[str]:
    """完全一致で試す鍵。完全名の正規形を先にし、末尾を落とした形を後にする。"""
    base = _normalize(name)
    keys = [base] if base else []
    for suffix in _FONT_SUFFIXES:
        if base.endswith(suffix) and len(base) > len(suffix):
            keys.append(base[: -len(suffix)])
    return keys


def _lookup(name: str) -> Optional[Tuple[str, int]]:
    index = _system_index()
    for key in _exact_keys(name):
        if key in index:
            return index[key]
    # PDF 側の名前は接頭辞込みで 31 文字に切られるので、切られた名前は前方一致で引く。
    # 指すフォントが 1 つに決まらなければ曖昧として引かない。
    base = _normalize(name)
    if len(name) < _MAX_NAME_LEN or not base:
        return None
    hits = {value for key, value in index.items() if key.startswith(base)}
    return hits.pop() if len(hits) == 1 else None


def find_system(name: str) -> Optional[GlyphTable]:
    """名前 (サブセット接頭辞つきでもよい) からシステムのフォントの表を引く。無ければ `None`。"""
    hit = _lookup(name)
    if hit is None:
        return None
    if hit not in _SYS_TABLES:
        try:
            _SYS_TABLES[hit] = _build_table(_open_font(*hit))
        except Exception:  # noqa: BLE001 - 読めなければ「表なし」
            _SYS_TABLES[hit] = None
    return _SYS_TABLES[hit]


# ── 輪郭の比較 ──
class _OutlineLimit(Exception):
    """輪郭の展開が上限を超えた。"""


_Outline = Tuple[tuple, tuple, tuple]  # (座標, 輪郭の終点, オンカーブの印)


def _count_points(glyf, name: str, depth: int) -> int:
    """字形を展開したときの点数。部品も 1 点と数え、深さと点数の上限を超えたら例外にする。

    部品が部品を何度も参照する字形は、展開すると点数が指数的に増える:

        c0 -> c1 c1 -> c2 c2 c2 c2 -> ...

    辿った部品も数えるので、点の無い部品を並べても上限で止まる。
    """
    if depth > _MAX_COMPONENT_DEPTH:
        raise _OutlineLimit
    glyph = glyf[name]
    if not glyph.isComposite():
        return len(glyph.coordinates) if glyph.numberOfContours > 0 else 0
    total = 0
    for component in glyph.components:
        total += 1 + _count_points(glyf, component.glyphName, depth + 1)
        if total > _MAX_GLYPH_POINTS:
            raise _OutlineLimit
    return total


def _outline(font: TTFont, gid: int, budget: List[int]) -> Optional[_Outline]:
    """GID の字形の輪郭。フォントに無い GID は `None`。`budget` は残りの点数 (減らして返す)。"""
    order = font.getGlyphOrder()
    if gid >= len(order):
        return None
    glyf = font["glyf"]
    points = _count_points(glyf, order[gid], 0)
    if points > _MAX_GLYPH_POINTS:
        raise _OutlineLimit
    budget[0] -= points
    if budget[0] < 0:
        raise _OutlineLimit
    coords, ends, flags = glyf[order[gid]].getCoordinates(glyf)
    return tuple(map(tuple, coords)), tuple(ends), tuple(f & _ON_CURVE for f in flags)


def _same_outlines(embedded: TTFont, system: TTFont, gids: Iterable[int]) -> bool:
    budget = [_MAX_OUTLINE_POINTS]
    compared = 0
    for gid in sorted(set(gids)):
        mine = _outline(embedded, gid, budget)
        if mine is None or not mine[0]:
            continue  # 埋め込みに無い字形と空の字形 (空白・サブセットで抜いた字形) は比べない
        if _outline(system, gid, budget) != mine:
            return False
        compared += 1
    return compared > 0


def outlines_match(emb: bytes, sys_name: str, gids: Iterable[int]) -> bool:
    """埋め込みフォント `emb` と、名前 `sys_name` で引くシステムのフォントとで、`gids` のうち
    埋め込みで輪郭を持つ字形のすべてが、座標・輪郭の終点・オンカーブの印まで一致するか。

    比べられる字形が 1 つも無い、点数・部品の深さの上限を超える、例外が出る
    (`RecursionError` / `MemoryError` を含む) のどれかなら一致しないとする。
    """
    if not emb or len(emb) > _MAX_FONT_BYTES:
        return False
    hit = _lookup(sys_name)
    if hit is None:
        return False
    try:
        return _same_outlines(TTFont(io.BytesIO(emb), lazy=True), _open_font(*hit), gids)
    except Exception:  # noqa: BLE001 - 上限超えも壊れたフォントも「一致しない」にする
        return False
