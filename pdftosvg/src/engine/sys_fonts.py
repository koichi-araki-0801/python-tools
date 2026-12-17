"""システムのフォントと埋め込みフォントから、グリフ番号 (GID) と文字・送り幅の表を作る。

ToUnicode の無い Type0 / Identity フォントの文字を戻すために、`engine/pdf_engine.py` が使う。
PDF 書き出しの書体を選ぶ `export/pdf_fonts.py` も、フォントファイルの場所・書体の値・送り幅・
埋め込む単体の TTF をここから得る (フォントファイルを開くのはこのモジュールだけ)。
fontTools と標準ライブラリだけに依存し、PyMuPDF には触れない。

表の作り方:
- `to_unicode`: Unicode の cmap を GID から逆に引いたもの。1 つの GID に複数の文字があるときは
  印字可能な ASCII を優先し、無ければ U+00A0・U+00AD・制御文字・私用領域・サロゲート・非文字を
  除いた最小値を採る。
- `symbol_codes`: 記号フォントの cmap (3,0) の値 (0xF020 から 0xF0FF) から 0xF000 を引いた文字コード。
  私用領域の値なので `to_unicode` には入れない。
- `widths`: hmtx の送り幅を 1000 単位に換算したもの。

輪郭 (glyf の座標) は表に持たない。幅の種類が少ないフォントを確かめるときだけ、
`outlines_match` がその場で埋め込みフォントとシステムのフォントを開いて比べる。

システムのフォントの一覧は初回に 1 回だけ作る。埋め込みフォントは信頼できない入力なので、
バイト列の大きさと cmap の件数 (fontTools に展開させる前に生のバイト列で数える) に上限を設け、fontTools の例外はすべて「表なし」にする。
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import struct
from collections import OrderedDict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Callable, Dict, FrozenSet, Iterable, List, Optional, Set, Tuple

from fontTools.ttLib import TTCollection, TTFont
from fontTools.varLib import instancer

_MAX_FONT_BYTES = 32 * 1024 * 1024  # 埋め込みフォントのバイト列の上限
_MAX_CMAP_ENTRIES = 65_536  # 1 フォントで読む cmap の件数の上限
_MAX_CMAP_SUBTABLES = (
    32  # 位置の異なる cmap の副表の数の上限 (Windows のフォントは多くて 4)
)
# 全副表で数える字数の合計の上限。Windows の和文・中文フォントは多くて 6 万字台 (2026-12-14 実測)。
_MAX_CMAP_SCAN = 4 * _MAX_CMAP_ENTRIES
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
_SURROGATE_FIRST = 0xD800  # サロゲートは単独では文字にならない
_SURROGATE_LAST = 0xDFFF
_NONCHAR_FIRST = 0xFDD0  # Unicode が非文字と定めた範囲
_NONCHAR_LAST = 0xFDEF
_NONCHAR_TAIL = 0xFFFE  # 各面の末尾 2 字 (下位 16 ビットが FFFE / FFFF) も非文字
_MAX_CODE_POINT = 0x10FFFF
_SYMBOL_FIRST = 0xF020  # 記号フォントの cmap (3,0) の値の範囲
_SYMBOL_LAST = 0xF0FF
_SYMBOL_BASE = 0xF000
_SYMBOL_PLATFORM = 3  # Windows
_SYMBOL_ENCODING = 0  # Symbol
_NAME_ID_PS = 6
_NAME_ID_FULL = 4
_NAME_ID_FAMILY = 1
_NAME_ID_STYLE = 2
_CMAP_DIR_HEAD = ">HH"  # cmap の版と副表の数
_CMAP_RECORD = ">HHL"  # 副表の項目 (platformID, encodingID, offset)
_FMT4_HEAD = ">HHHH"  # format, length, language, segCountX2
_FMT4_ARRAYS_AT = 14  # format 4 の endCode の位置 (searchRange 等の 3 項目の後)
_GROUPS_HEAD = (
    ">HHLLL"  # format 12 / 13 の format, reserved, length, language, numGroups
)
_GROUP = ">LLL"  # format 12 / 13 のグループ (先頭, 末尾, GID)
_SEGMENT_FORMAT = 4  # 範囲をセグメントで持つ副表 (BMP)
_GROUP_FORMATS = (12, 13)  # 範囲をグループで持つ副表 (全面)
_VARIATION_FORMAT = 14  # 異体字の表。文字の割り当てを持たないので読まない
_FONT_SUFFIXES = ("mt", "ps", "regular")
_FONT_EXTS = (".ttf", ".otf", ".ttc")
_WEIGHT_AXIS = "wght"  # 可変フォントの太さの軸
_NOTDEF = ".notdef"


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
        and not _SURROGATE_FIRST <= c <= _SURROGATE_LAST
        and not _NONCHAR_FIRST <= c <= _NONCHAR_LAST
        and (c & _NONCHAR_TAIL) != _NONCHAR_TAIL
    ]
    return min(usable) if usable else None


def _format4_size(raw: bytes, at: int) -> int:
    """format 4 の副表が割り当てる文字の数の上限 (セグメントの幅の和。重なりも数える)。"""
    seg_count = struct.unpack_from(_FMT4_HEAD, raw, at)[3] // 2
    ends = struct.unpack_from(f">{seg_count}H", raw, at + _FMT4_ARRAYS_AT)
    starts_at = at + _FMT4_ARRAYS_AT + 2 * seg_count + 2  # reservedPad の後
    starts = struct.unpack_from(f">{seg_count}H", raw, starts_at)
    return sum(max(1, end - start + 1) for start, end in zip(starts, ends))


def _groups_size(raw: bytes, at: int, limit: int) -> int:
    """format 12 / 13 の副表が割り当てる文字の数の上限 (末尾は U+10FFFF で切る)。

    `limit` を超えた時点で数えるのをやめる (グループの数もフォントが決めるため)。
    """
    count = struct.unpack_from(_GROUPS_HEAD, raw, at)[4]
    total = 0
    pos = at + struct.calcsize(_GROUPS_HEAD)
    for _ in range(count):
        start, end, _gid = struct.unpack_from(_GROUP, raw, pos)
        pos += struct.calcsize(_GROUP)
        total += max(1, min(end, _MAX_CODE_POINT) - start + 1)
        if total > limit:
            break
    return total


def _cmap_too_large(raw: bytes) -> bool:
    """cmap が大きすぎるか。位置の異なる副表が `_MAX_CMAP_SUBTABLES` を超える、副表のどれかが
    `_MAX_CMAP_ENTRIES` を超える文字を割り当てる、数えた字数の合計が `_MAX_CMAP_SCAN` を
    超える、のどれかなら真。

    fontTools は副表を読むときに範囲を 1 文字ずつ展開する。1 つのグループで U+0020 から
    U+10FFFF までを指すだけの数十バイトの cmap でも、100 万件を超える辞書になる。そこで
    展開させる前に生のバイト列で数える。副表は位置をずらして重ねられるので、数と合計にも
    上限を置かないと、数えること自体が副表の数 x 上限の回数まわる。形が崩れていて数えられない
    ときも「大きすぎる」とする。
    """
    try:
        count = struct.unpack_from(_CMAP_DIR_HEAD, raw, 0)[1]
        record_size = struct.calcsize(_CMAP_RECORD)
        offsets = {
            struct.unpack_from(_CMAP_RECORD, raw, 4 + i * record_size)[2]
            for i in range(count)
        }
        if len(offsets) > _MAX_CMAP_SUBTABLES:
            return True
        budget = _MAX_CMAP_SCAN
        for at in offsets:
            limit = min(_MAX_CMAP_ENTRIES, budget)
            fmt = struct.unpack_from(">H", raw, at)[0]
            if fmt == _SEGMENT_FORMAT:
                size = _format4_size(raw, at)
            elif fmt in _GROUP_FORMATS:
                size = _groups_size(raw, at, limit)
            else:
                continue  # format 0 / 2 / 6 は形から 65,536 字以内に収まる
            if size > limit:
                return True
            budget -= size
    except struct.error:
        return True
    return False


def _read_cmaps(font: TTFont) -> Tuple[Dict[int, int], Dict[int, int]]:
    """cmap を GID から逆に引く。戻り値は (`to_unicode`, `symbol_codes`)。

    副表のどれかが上限を超えるフォントは cmap を読まない (副表どうしが同じ位置を指せるので、
    1 つだけ飛ばす形にはしない)。
    """
    if "cmap" not in font or _cmap_too_large(font.reader["cmap"]):
        return {}, {}
    reverse_map = font.getReverseGlyphMap()
    by_gid: Dict[int, List[int]] = {}
    symbol_codes: Dict[int, int] = {}
    seen = 0
    for sub in font["cmap"].tables:
        is_symbol = (sub.platformID, sub.platEncID) == (
            _SYMBOL_PLATFORM,
            _SYMBOL_ENCODING,
        )
        if sub.format == _VARIATION_FORMAT or not (sub.isUnicode() or is_symbol):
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
    face_info.cache_clear()
    _width_table.cache_clear()


def _open_font(path: str, idx: int, lazy: bool = True) -> TTFont:
    if path.lower().endswith(".ttc"):
        return TTCollection(path, lazy=lazy).fonts[idx]
    return TTFont(path, lazy=lazy)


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


def find_font_file(name: str) -> Optional[Tuple[str, int]]:
    """名前からシステムのフォントのファイルの場所と TTC の番号を引く。無ければ `None`。"""
    return _lookup(name)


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


# ── PDF 書き出しの書体 ──
@dataclass(frozen=True)
class _FaceInfo:
    """書体を選ぶのに使う値。寸法は 1em あたり (descender は負)。

    `weight_axis` は wght 軸の (最小, 最大)。軸を持たなければ `None`。
    """

    fs_type: int
    codes: FrozenSet[int]
    ascender: float
    descender: float
    weight_class: int
    weight_axis: Optional[Tuple[float, float]]


@lru_cache(maxsize=None)
def face_info(path: str, idx: int) -> _FaceInfo:
    """フォントファイル (TTC は `idx` 番目) から書体を選ぶのに使う値を読む。"""
    font = _open_font(path, idx)
    upem = font["head"].unitsPerEm
    os2 = font["OS/2"]
    axis = None
    if "fvar" in font:
        for a in font["fvar"].axes:
            if a.axisTag == _WEIGHT_AXIS:
                axis = (a.minValue, a.maxValue)
    return _FaceInfo(
        os2.fsType,
        frozenset(font.getBestCmap() or {}),
        font["hhea"].ascent / upem,
        font["hhea"].descent / upem,
        os2.usWeightClass,
        axis,
    )


def text_advance(path: str, idx: int, weight: Optional[int], text: str) -> float:
    """`text` の送り幅の合計 (1em あたり)。書体に無い字は `.notdef` の幅で数える。

    `weight` を渡すと可変フォントの wght のその位置で測る (`None` は静的な書体)。
    """
    width_of = _width_table(path, idx, weight)
    return sum(width_of(ord(ch)) for ch in text)


@lru_cache(maxsize=None)
def _width_table(path: str, idx: int, weight: Optional[int]) -> Callable[[int], float]:
    """文字コードから送り幅 (1em あたり) を引く関数。字ごとに測った値を覚える。

    可変フォントは全体をインスタンス化せず、wght の位置で字形の幅だけを補間する。
    """
    font = _open_font(path, idx)
    location = None if weight is None else {_WEIGHT_AXIS: weight}
    glyphs = font.getGlyphSet(location=location)
    cmap = font.getBestCmap() or {}
    upem = font["head"].unitsPerEm
    memo: Dict[int, float] = {}

    def width_of(code: int) -> float:
        if code not in memo:
            name = cmap.get(code, _NOTDEF)
            memo[code] = glyphs[name].width / upem if name in glyphs else 0.0
        return memo[code]

    return width_of


def standalone_ttf(path: str, idx: int, weight: Optional[int]) -> bytes:
    """フォントファイルを単体の TTF のバイト列にする。字は絞らない。

    TTC は `idx` 番目を取り出す。`weight` を渡すと可変フォントを wght のその位置で全体を
    インスタンス化する (初回は 10 秒ほどかかる)。単体の静的な TTF はファイルをそのまま返す。
    """
    is_ttc = path.lower().endswith(".ttc")
    if weight is None and not is_ttc:
        return Path(path).read_bytes()
    font = _open_font(path, idx, lazy=False)
    if weight is not None:
        font = instancer.instantiateVariableFont(font, {_WEIGHT_AXIS: weight})
    font.recalcTimestamp = False  # 時刻を混ぜず、同じ入力から同じバイト列を作る
    buf = io.BytesIO()
    font.save(buf)
    return buf.getvalue()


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
        return _same_outlines(
            TTFont(io.BytesIO(emb), lazy=True), _open_font(*hit), gids
        )
    except Exception:  # noqa: BLE001 - 上限超えも壊れたフォントも「一致しない」にする
        return False
