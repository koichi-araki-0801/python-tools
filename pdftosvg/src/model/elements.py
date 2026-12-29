"""ページを構成するプリミティブ要素。

座標系は PDF/SVG/Qt で共通の「左上原点・y 下向き・単位 pt」。
PyMuPDF から抽出したものをそのまま保持し、SVG 書き出し時もそのまま使える。
"""

from __future__ import annotations

import copy
import itertools
import re
from dataclasses import dataclass, field, fields
from typing import FrozenSet, List, Optional, Sequence, Tuple

from .fonts import BOLD_MIN_WEIGHT

# 要素 ID 採番 (プロセス内で一意であれば十分)
_id_counter = itertools.count(1)


def new_element_id() -> int:
    """まだ使っていない要素の id。"""
    return next(_id_counter)


# XML 1.0 で許されない制御文字 (tab/LF/CR を除く C0 制御と DEL)
_XML_INVALID = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def sanitize_text(text: str) -> str:
    """XML 1.0 で不正な制御文字を除去する (壊れた ToUnicode CMap 対策)。"""
    return _XML_INVALID.sub("", text)


# hex 表記 (3/4/6/8 桁)。engine 由来の色は必ず ``#rrggbb`` なのでこの形に収まる。
_HEX_COLOR = re.compile(r"^#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")

# CSS の名前付き色。正規表現で近似せず固定集合で持つ (近似は必ず余計な形を通す)。
_NAMED_COLORS = frozenset(
    """aliceblue antiquewhite aqua aquamarine azure beige bisque black blanchedalmond blue
    blueviolet brown burlywood cadetblue chartreuse chocolate coral cornflowerblue cornsilk
    crimson cyan darkblue darkcyan darkgoldenrod darkgray darkgreen darkgrey darkkhaki
    darkmagenta darkolivegreen darkorange darkorchid darkred darksalmon darkseagreen
    darkslateblue darkslategray darkslategrey darkturquoise darkviolet deeppink deepskyblue
    dimgray dimgrey dodgerblue firebrick floralwhite forestgreen fuchsia gainsboro ghostwhite
    gold goldenrod gray green greenyellow grey honeydew hotpink indianred indigo ivory khaki
    lavender lavenderblush lawngreen lemonchiffon lightblue lightcoral lightcyan
    lightgoldenrodyellow lightgray lightgreen lightgrey lightpink lightsalmon lightseagreen
    lightskyblue lightslategray lightslategrey lightsteelblue lightyellow lime limegreen linen
    magenta maroon mediumaquamarine mediumblue mediumorchid mediumpurple mediumseagreen
    mediumslateblue mediumspringgreen mediumturquoise mediumvioletred midnightblue mintcream
    mistyrose moccasin navajowhite navy oldlace olive olivedrab orange orangered orchid
    palegoldenrod palegreen paleturquoise palevioletred papayawhip peachpuff peru pink plum
    powderblue purple rebeccapurple red rosybrown royalblue saddlebrown salmon sandybrown
    seagreen seashell sienna silver skyblue slateblue slategray slategrey snow springgreen
    steelblue tan teal thistle tomato transparent turquoise violet wheat white whitesmoke
    yellow yellowgreen""".split()
)


def sanitize_color(value):
    """SVG paint として受理できる色だけを通す (不正値は ``ValueError``)。

    ``None`` はそのまま返す (``_paint`` が ``none`` を書く)。``rgb()`` / ``hsl()`` /
    ``url(#x)`` は**許さない** — 関数記法は CSS 経路で ``rgb(0,0,0);x:y`` と宣言を
    増やせ、``url()`` は外部参照と ``javascript:`` の入口になる。書き出した SVG は
    社内回覧される成果物なので、守るべきは表示面ではなく**生成点**である。
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"色の指定が正しくありません: {value!r}")
    v = value.strip()
    if (
        _HEX_COLOR.match(v)
        or v.lower() in _NAMED_COLORS
        or v in ("none", "currentColor")
    ):
        return v
    raise ValueError(
        f"色の指定が正しくありません: {value!r} "
        "（使える形式: #rgb / #rgba / #rrggbb / #rrggbbaa / CSS の色名 / none / currentColor）"
    )


@dataclass
class Rect:
    x: float
    y: float
    w: float
    h: float

    @property
    def x1(self) -> float:
        return self.x + self.w

    @property
    def y1(self) -> float:
        return self.y + self.h

    def intersects(self, other: "Rect") -> bool:
        return not (
            self.x1 <= other.x
            or other.x1 <= self.x
            or self.y1 <= other.y
            or other.y1 <= self.y
        )

    def touches(self, other: "Rect") -> bool:
        """重なるか。辺が触れるだけでも真 (`intersects` は、辺に乗った高さ 0 の罫線を拾えない)。"""
        across = self.x <= other.x1 and other.x <= self.x1
        return across and self.y <= other.y1 and other.y <= self.y1

    def picks(self, other: "Rect") -> bool:
        """囲んだ範囲 (この矩形) に `other` がかかるか。点 (大きさ 0) は、中に入っていれば拾う。"""
        if other.w == 0 and other.h == 0:
            return self.touches(other)
        return self.intersects(other)

    def contains(self, other: "Rect") -> bool:
        """`other` を丸ごと含むか (辺が重なっていてもよい)。"""
        across = self.x <= other.x and other.x1 <= self.x1
        return across and self.y <= other.y and other.y1 <= self.y1

    @classmethod
    def from_xyxy(cls, x0: float, y0: float, x1: float, y1: float) -> "Rect":
        return cls(x0, y0, x1 - x0, y1 - y0)

    @classmethod
    def around(cls, rects: Sequence["Rect"]) -> "Rect":
        """`rects` (1 つ以上) を全部含む最小の矩形。"""
        return cls.from_xyxy(
            min(r.x for r in rects),
            min(r.y for r in rects),
            max(r.x1 for r in rects),
            max(r.y1 for r in rects),
        )


def local_box(bbox: Rect, rotation: int) -> Rect:
    """文字の進む向きを横に戻したときの箱。`TextElement.rotation` が 90/270 なら `bbox` の
    中心を中心に縦横を入れ替え、0/180 なら `bbox` をそのまま返す。"""
    if rotation not in (90, 270):
        return bbox
    cx = bbox.x + bbox.w / 2
    cy = bbox.y + bbox.h / 2
    return Rect(cx - bbox.h / 2, cy - bbox.w / 2, bbox.h, bbox.w)


# SVG 座標 (y 下向き) で中心からの差 (dx, dy) を時計回りに 90/180/270 回す。SVG の
# `rotate(...)` と同じ向きで、90 なら (-dy, dx)。
CLOCKWISE_TURNS = {
    90: lambda dx, dy: (-dy, dx),
    180: lambda dx, dy: (-dx, -dy),
    270: lambda dx, dy: (dy, -dx),
}


def cover_origin(rect: Rect, rotation: int) -> Tuple[float, float]:
    """手動の上書きのベースライン原点。回さない (0) なら矩形の左下。

    回すときは `local_box` (横に戻した箱) の左下を、矩形の中心を中心に `rotation` だけ
    時計回りに回した点にする。例えば 270 (下から上へ読む) なら矩形の右下になる。
    """
    if rotation not in CLOCKWISE_TURNS:
        return (rect.x, rect.y1)
    box = local_box(rect, rotation)
    cx = rect.x + rect.w / 2
    cy = rect.y + rect.h / 2
    dx, dy = CLOCKWISE_TURNS[rotation](box.x - cx, box.y1 - cy)
    return (cx + dx, cy + dy)


# `ImageElement.orient` の既定値。画素の向きがそのまま表示上の向き (回転・反転なし)。
UPRIGHT_ORIENT: Tuple[int, int, int, int] = (1, 0, 0, 1)


def image_local_rect(el: "ImageElement") -> Rect:
    """`orient` を掛ける前の、画素の縦横のままの箱。`orient` が縦横を入れ替えるなら `rect` の
    中心を中心に縦横を入れ替えた箱 (`local_box(rect, 90)` と同じ)、そうでなければ `rect`。"""
    if el.orient[0] == 0:
        return local_box(el.rect, 90)
    return el.rect


@dataclass
class DictMatch:
    """辞書による置換が当たったことを示す情報 (ハイライト/レビュー用)。"""

    source: str
    target: str


@dataclass
class DictRevertInfo:
    """「戻す」が書き戻す、置き換える前 (行をつなぐ前) の値。

    `extra_ids` 以外の項目名は `TextElement` と同じで、`revert_info_of` が控え、`values` が
    書き戻す値を返す。戻す項目を足すときは、ここへ同じ名前で足す。位置や大きさなら、移動・拡大縮小
    (`commands.py` の `_plan_revert`・`_plan_text`) と回転 (`rotate.py`) でも一緒に写す。
    操作の履歴は Undo の上限で捨てられるので、戻し先は要素自身が持つ。
    """

    text: str
    bbox: Rect
    wrap_align: Optional[str]
    origin_x: float
    origin_y: float
    extra_ids: List[int] = field(default_factory=list)  # 一緒に隠した後続行の id
    line_pitch: Optional[float] = None
    wrap_line_count: Optional[int] = None
    manual_style: Optional["ManualStyle"] = None
    cover_box: Optional[bool] = None
    reflow: bool = False
    reflow_size: Optional[float] = None
    original_text: Optional[str] = None  # None = 戻すときに触らない

    def values(self) -> dict:
        """要素へ書き戻す項目 (項目名 -> 値)。"""
        out = {name: getattr(self, name) for name in _REVERT_FIELDS}
        if self.original_text is None:
            del out["original_text"]
        return out


_REVERT_FIELDS = tuple(f.name for f in fields(DictRevertInfo) if f.name != "extra_ids")


@dataclass
class Element:
    """全要素の基底。"""

    kind: str = "element"
    bbox: Rect = field(default_factory=lambda: Rect(0, 0, 0, 0))
    z: int = 0
    deleted: bool = False
    id: int = field(default_factory=new_element_id)
    # 囲んで動かしたときに切り出した線の、付いて行く文字の id の集まり。その文字 (消したものを
    # 除く) を全部動かすと、選んでいなくても一緒に動く。書き出しは読まない。None = 付いて行かない
    follows: Optional[FrozenSet[int]] = None


@dataclass(frozen=True)
class ManualStyle:
    """利用者が手で決めた書体・大きさ・太さ。None の項目は元のまま (大きさは自動)。"""

    family: Optional[str] = None
    size: Optional[float] = None
    weight: Optional[int] = None


@dataclass
class TextElement(Element):
    kind: str = "text"
    text: str = ""
    original_text: str = ""  # 辞書置換前の値 (Undo / レビュー用)
    font_family: str = "sans-serif"
    font_size: float = 12.0
    weight: int = 400  # CSS フォントウェイト (100-900)。元 PDF のウェイトを保持
    italic: bool = False
    color: str = "#000000"
    origin_x: float = 0.0  # ベースライン原点 (SVG <text> の x)
    origin_y: float = 0.0  # ベースライン原点 (SVG <text> の y)
    is_header: bool = False
    dict_match: Optional[DictMatch] = None
    # 折返し畳み込み置換の水平揃え ("left"/"center"/"right")。None = 非連結の通常要素。
    # 設定時は SVG 出力が bbox (折返しグループの合成領域) の左/中央/右へ anchor し、
    # 縦は、描く行数が元の行数 (wrap_line_count) 以下なら origin_y (最終行のベースラインへ
    # 据え直し済み) の下揃え、超えたら元の 1 行目からの上揃えで描く。
    wrap_align: Optional[str] = None
    # 折返し畳み込み置換が残す元の行情報。複数行で描き直すための材料 (単独行は None)。
    # line_pitch = 折返し各行のベースライン間隔の平均、wrap_line_count = 元の行数。元の 1 行目は
    # この 2 つと origin_y から求める (向きを変えても合うように、位置を別に持たない)。
    line_pitch: Optional[float] = None
    wrap_line_count: Optional[int] = None
    # 置換が当たっている間だけ持つ復元情報 (箇所単位の「戻す」用)。None = 未置換。
    dict_revert: Optional[DictRevertInfo] = None
    # PDF の文字描画モードが「描かない」(3) / 「クリップのみ」(7) の文字。スキャン画像の上に
    # OCR 結果を透明で重ねた「検索可能 PDF」の文字層がこれで、字面は画像の画素として存在する。
    # 書き出しは未置換なら描かず、置換済みなら背景色の矩形で隠してから描く (`svg_exporter`)。
    invisible: bool = False
    # 利用者が手順 3 の「上書き」ツールで置いた要素。`invisible=True` + `dict_match` 付きで
    # 自動置換と同じ描画経路を通るが、辞書置換ではないので確認一覧と「戻す」の対象にしない。
    manual_cover: bool = False
    # 表示上の文字の進む向き。SVG 座標で時計回りの 0/90/180/270 (90 = 上から下へ進む)。
    # `bbox` は表示上の箱なので、90/270 の文字では縦長になる (`local_box` 参照)。
    rotation: int = 0
    # 手で編集した印と値。None = 編集していない。文言だけ直したときも全項目 None の
    # ManualStyle() を入れ、「手で編集した」印を兼ねる。
    manual_style: Optional[ManualStyle] = None
    # 文字の進む向きだけに掛ける伸び率。縦横を別々の比で拡大縮小したときの、縦の比に対する
    # 横の比 (縦の比は `font_size` などへ掛け終えている)。1.0 = 字形を伸ばさない。
    stretch_x: float = 1.0
    # 左右の辺で幅を引き直した印 (`wrap_align` を持つ要素だけ)。字を縮めずに行を分け、元の行数
    # より減った行は元の行の固まりの縦中央に置く。
    reflow: bool = False
    # 分け直したときに描いていた字の大きさ。元の行数へ収めるために縮めていた語を、分け直した後も
    # 同じ大きさで描くために使う。None = `font_size` のまま。
    reflow_size: Optional[float] = None
    # 元の行の実際の幅 / 見積もりの幅。元の文字をつないだとき (`ReflowCommand`) に求め、
    # 行分けの幅の補正に使う (見積もりは字幅の詰まった書体で 1〜2 割大きい)。
    advance_ratio: float = 1.0
    # 文字の後ろに背景色の四角を描くか (画面の「背景を四角で隠す」)。None = 既定の規則
    # (`text_style.has_cover_box`: 不可視の置換と手で置いた文字は描き、ほかは描かない)。
    cover_box: Optional[bool] = None

    def __post_init__(self) -> None:
        if not self.original_text:
            self.original_text = self.text

    @property
    def bold(self) -> bool:
        """太字相当か (`fonts.BOLD_MIN_WEIGHT` 以上)。weight を単一ソースとする (辞書ヘッダ判定・エディタ表示の互換用)。"""
        return self.weight >= BOLD_MIN_WEIGHT


def fresh_copy(el: Element) -> Element:
    """`el` の写しを、新しい id で作る。``dataclasses.replace`` は id を引き継ぐので使わない。
    `el` は書き換えない。"""
    src = copy.deepcopy(el)
    values = {
        f.name: getattr(src, f.name) for f in fields(src) if f.init and f.name != "id"
    }
    return type(src)(**values)


def revert_info_of(el: TextElement, extras: Sequence[Element]) -> DictRevertInfo:
    """今の `el` へ戻すための控え。`extras` は一緒に隠す後続行。"""
    now = {name: getattr(el, name) for name in _REVERT_FIELDS}
    return DictRevertInfo(extra_ids=[e.id for e in extras], **now)


@dataclass(frozen=True)
class Dash:
    """破線の形。拡大縮小しても、線の太さと同じく変えない。"""

    pattern: Tuple[float, ...]  # 描く長さと空ける長さを交互に並べたもの (pt)
    offset: float = 0.0  # `pattern` の途中から描き始めるときの長さ
    cap: int = 0  # 切れ目の形。0 = 切り落とし、1 = 丸 (丸い点線に使う)、2 = 四角


@dataclass
class LineElement(Element):
    kind: str = "line"
    x0: float = 0.0
    y0: float = 0.0
    x1: float = 0.0
    y1: float = 0.0
    width: float = 1.0
    color: str = "#000000"
    dash: Optional[Dash] = None  # None = 実線
    # この罫線を、表のセルの枠として一緒に持っていく文字の id の集まり。文字を動かしたときに、
    # セルの分を切り出して付いてきた片に付く (`model/cell_frame.py`)。並んだ 2 セルの間の辺には
    # 両方のセルの文字が入る。次にその文字を動かすとき、近くに残る元の表の線ではなく、この片を
    # 枠に採るための印で、書き出しは読まない。None = 印なし。
    frame_for: Optional[FrozenSet[int]] = None


@dataclass
class RectElement(Element):
    kind: str = "rect"
    rect: Rect = field(default_factory=lambda: Rect(0, 0, 0, 0))
    stroke: Optional[str] = "#000000"
    fill: Optional[str] = None
    stroke_width: float = 1.0
    # 利用者が手順 3 の「枠線」ツールで置いた要素。後から選んで動かす・太さを変える
    # 対象をこれで特定する (PDF 由来の矩形は False のまま = 後編集の対象にしない)。
    # 手動の上書き (`TextElement.manual_cover`) と同じ流儀。
    manual_border: bool = False
    dash: Optional[Dash] = None
    # `LineElement.frame_for` と同じ
    frame_for: Optional[FrozenSet[int]] = None


@dataclass
class PathElement(Element):
    kind: str = "path"
    # SVG path の "d" 文字列。get_cdrawings の各 item を変換して格納。
    d: str = ""
    stroke: Optional[str] = "#000000"
    fill: Optional[str] = None
    stroke_width: float = 1.0
    dash: Optional[Dash] = None
    even_odd: bool = False  # 重なった所を穴にする塗り方 (PDF の `f*`) か


@dataclass
class ImageElement(Element):
    kind: str = "image"
    # 画像を置いた箱。切り抜かれた画像では、見える所の箱 (`bbox`) より大きく、見える所の外は
    # `clip_d` で切る (見える所へ画像を押し縮めない)。
    rect: Rect = field(default_factory=lambda: Rect(0, 0, 0, 0))
    # raw 画像バイト列を base64 で SVG に埋め込む。ext は "png"/"jpeg" 等。
    img_bytes: bytes = b""
    ext: str = "png"
    # PDF のクリップパス (`W n`) 由来の切り抜き形状。SVG path の "d" 文字列で、
    # 空文字列はクリップ無し。シェーディングを螺旋等の形へ切り抜いて描く PDF では、
    # これが無いと bbox の矩形がそのまま貼られ、下の図形を覆い隠す。
    clip_d: str = ""
    clip_even_odd: bool = False  # `clip_d` の重なった所を穴にするか (PDF の `W*`)
    # 画像の画素空間 (x 右・y 下、0〜1 に正規化) から表示上の向きへの線形部分 (a, b, c, d)。
    # 画素の点 (u, v) は表示上で (u*a + v*c, u*b + v*d) の向きへ伸びる (行ベクトルに右から
    # 掛ける PyMuPDF / SVG の matrix と同じ並び)。成分は -1/0/1 で、90° 単位の回転・反転の
    # 8 通りのどれか。`/Rotate` 付きページのスキャン画像は画素が縦長のまま保存されていて、
    # 表示上の向きと食い違う。
    orient: Tuple[int, int, int, int] = UPRIGHT_ORIENT
