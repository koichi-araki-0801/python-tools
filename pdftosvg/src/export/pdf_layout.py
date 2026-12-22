"""中間モデル (Page) を PDF の描画命令 (`model.pdf_ops`) の列へ変える。

`svg_exporter.page_to_svg` と同じ取捨 (削除されていない要素・書き出し領域との交差・グレー化・
上書き矩形の採色・小さな塗り矩形のまとめ) と同じ置き方 (行分け・行の y・揃え・幅の圧縮・
向きのある文字の回転) で命令を作る。置き方の関数は `svg_exporter` の公開名を使い、SVG と
食い違わないようにする。命令を PDF へ書くのは `engine/pdf_engine.py` で、ここは PyMuPDF にも
フォントファイルにも触れない (書体の選び方と送り幅は `pdf_fonts` / `FontFace` に任せる)。

SVG の属性と命令の対応:

    textLength            -> TextOp.scale_x (実フォントの送り幅で測った幅を箱の幅へ合わせる)
    text-anchor           -> TextOp.x から幅の半分 / 全部を引く
    dominant-baseline     -> TextOp.y を「字面の縦の中心が y に来るベースライン」へ下げる
    transform="rotate()"  -> TextOp.rotation / pivot
    transform="matrix()"  -> TextOp.x / scale_x (横に伸ばした文字)
    <image transform>     -> ImageOp.rotate (反転は Pillow で画素を並べ替えて済ませる)
"""

from __future__ import annotations

import io
import re
from dataclasses import replace
from typing import Callable, List, Optional, Tuple

from model import fonts
from model.document import Page
from model.elements import (
    ImageElement,
    LineElement,
    PathElement,
    Rect,
    RectElement,
    TextElement,
    sanitize_color,
    sanitize_text,
)
from model.pdf_ops import (
    ImageOp,
    LineOp,
    Op,
    PathOp,
    PdfPageSpec,
    RectOp,
    Rgba,
    Segments,
    TextOp,
)
from model.text_style import (
    draw_family,
    draw_size,
    draw_weight,
    has_cover_box,
    is_drawn_edited,
)
from model.text_wrap import element_layout
from PIL import Image, ImageColor

from export import cover, pdf_fonts
from export import svg_exporter as svg
from export.grayscale import MAX_GRAY_IMAGE_PIXELS, to_gray_color, to_gray_image

_ColorFn = Callable[[Optional[str]], Optional[str]]
_ImageFn = Callable[[bytes, str], Tuple[bytes, str]]

# text-anchor ごとに、行の幅のどれだけを x から引くか。
_ANCHOR_SHIFT = {"start": 0.0, "middle": 0.5, "end": 1.0}
# 折返し連結の置換の揃え (`TextElement.wrap_align`) と text-anchor の対応。
_WRAP_ANCHOR = {"left": "start", "center": "middle", "right": "end"}

# 画像の向き (`ImageElement.orient`) のうち回転だけのもの -> 時計回りの角度。
_ORIENT_TURNS = {
    (1, 0, 0, 1): 0,
    (0, 1, -1, 0): 90,
    (-1, 0, 0, -1): 180,
    (0, -1, 1, 0): 270,
}
# 反転を含む向き -> 画素を表示の向きへ並べ替える Pillow の操作。
_ORIENT_FLIPS = {
    (-1, 0, 0, 1): Image.Transpose.FLIP_LEFT_RIGHT,
    (1, 0, 0, -1): Image.Transpose.FLIP_TOP_BOTTOM,
    (0, 1, 1, 0): Image.Transpose.TRANSPOSE,
    (0, -1, -1, 0): Image.Transpose.TRANSVERSE,
}

_NO_PAINT = ("none", "transparent")
_BLACK: Rgba = (0.0, 0.0, 0.0, 1.0)
_HEX = re.compile(r"^#([0-9a-fA-F]{3,8})$")

# パスの d の命令ごとの引数の個数。対応するのは pdf_engine が書く M/L/H/V/C/Z と、その相対形。
_PATH_ARGS = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "Z": 0}
_PATH_TOKEN = re.compile(
    r"[MmLlHhVvCcZz]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?|([^\s,])"
)
# SVG が既定 (xml:space の指定なし) で 1 つの空白に畳む文字。全角空白は畳まない。
_SVG_SPACES = re.compile(r"[ \t\r\n]+")


def page_to_pdf_spec(
    page: Page,
    *,
    grayscale: bool = False,
    clip: Optional[Rect] = None,
    report: Optional[svg.ExportReport] = None,
) -> PdfPageSpec:
    """Page を PDF の 1 ページ分の描画命令にする。`grayscale` `clip` `report` は `page_to_svg` と同じ。

    ページの大きさと `origin` は SVG の viewBox と同じ矩形 (`clip` があれば余白を足した矩形)。
    未置換の透明な OCR 文字は SVG と同じく描かない (PDF の上では検索できない)。
    """
    color_fn: _ColorFn = to_gray_color if grayscale else sanitize_color
    image_fn: _ImageFn = to_gray_image if grayscale else svg.identity_image
    select = clip if clip is not None else page.export_rect()
    if clip is not None and (clip.w <= 0 or clip.h <= 0):
        raise ValueError(f"図の範囲の大きさが正しくありません: {clip!r}")
    area = svg.with_margin(clip, page) if clip is not None else select

    ops: List[Op] = []
    bg = page.background
    if bg is not None and svg.intersects_export(bg.rect, select):
        ops.append(ImageOp(bg.rect, image_fn(bg.png_bytes, "png")[0], 0, None))

    live = page.live_elements()
    sampler = svg.cover_sampler(live, image_fn, bg, color_fn)
    run: List[RectElement] = []

    def flush() -> None:
        if len(run) >= svg.MERGE_MIN_RUN:
            ops.append(_merged_rects(run, color_fn))
        else:
            for r in run:
                ops.extend(_element_ops(r, color_fn, image_fn))
        run.clear()

    for el in live:
        if not svg.intersects_export(el.bbox, select):
            continue
        fill = svg.mergeable_fill(el)
        if fill is not None:
            if run and run[0].fill != fill:
                flush()
            run.append(el)
            continue
        flush()
        if isinstance(el, TextElement) and el.invisible and el.dict_match is None:
            continue
        if isinstance(el, TextElement) and (el.invisible or has_cover_box(el)):
            colors, text_color = svg.backed_colors(el, sampler, color_fn)
            if has_cover_box(el) and colors.fallback and report is not None:
                report.cover_fallback += 1
            ops.extend(_backed_ops(el, colors, text_color))
            continue
        ops.extend(_element_ops(el, color_fn, image_fn))
    flush()
    return PdfPageSpec(area.w, area.h, (area.x, area.y), ops)


def _rgba(value: Optional[str]) -> Optional[Rgba]:
    """`sanitize_color` を通した色を Rgba にする。塗らない色は `None`。"""
    if value is None or value.lower() in _NO_PAINT:
        return None
    if value == "currentColor":
        return _BLACK  # 色の指定が無い SVG の currentColor は黒
    m = _HEX.match(value)
    if m is None:
        r, g, b = ImageColor.getrgb(value.lower())[:3]
        return (r / 255, g / 255, b / 255, 1.0)
    h = m.group(1)
    if len(h) in (3, 4):
        h = "".join(c * 2 for c in h)
    alpha = int(h[6:8], 16) / 255 if len(h) == 8 else 1.0
    return (int(h[0:2], 16) / 255, int(h[2:4], 16) / 255, int(h[4:6], 16) / 255, alpha)


def _paint(value: Optional[str], color_fn: _ColorFn) -> Optional[Rgba]:
    return _rgba(color_fn(value)) if value else None


def _element_ops(el, color_fn: _ColorFn, image_fn: _ImageFn) -> List[Op]:
    if isinstance(el, TextElement):
        return list(_text_ops(el, color_fn))
    if isinstance(el, LineElement):
        color = _paint(el.color, color_fn)
        if color is None:
            return []
        return [LineOp(el.x0, el.y0, el.x1, el.y1, el.width, color)]
    if isinstance(el, RectElement):
        # 幅か高さが 0 以下の <rect> は SVG でも描かれない。
        if el.rect.w <= 0 or el.rect.h <= 0:
            return []
        fill = _paint(el.fill, color_fn)
        stroke = _paint(el.stroke, color_fn)
        return [RectOp(el.rect, fill, stroke, el.stroke_width)]
    if isinstance(el, PathElement):
        fill = _paint(el.fill, color_fn)
        stroke = _paint(el.stroke, color_fn)
        return [PathOp(_parse_d(el.d), fill, stroke, el.stroke_width)]
    if isinstance(el, ImageElement):
        return [_image_op(el, image_fn)]
    return []


def _merged_rects(run: List[RectElement], color_fn: _ColorFn) -> PathOp:
    """同じ塗りの小さな矩形の並びを 1 本のパスにする (`_merged_rects_svg` と同じ形)。"""
    segments: Segments = []
    for r in run:
        x0, y0, x1, y1 = r.rect.x, r.rect.y, r.rect.x1, r.rect.y1
        segments += [
            ("M", (x0, y0)),
            ("L", (x1, y0)),
            ("L", (x1, y1)),
            ("L", (x0, y1)),
            ("Z", ()),
        ]
    return PathOp(segments, _paint(run[0].fill, color_fn), None, 0.0)


def _parse_d(d: str) -> Segments:
    """SVG の path の d を絶対座標の M/L/C/Z の列にする。H/V は L に直す。

    対応しない命令 (A/Q/S/T など) は `ValueError`。M の後ろに続く座標の組は L として扱う
    (SVG の決まり)。
    """
    tokens: List[str] = []
    for m in _PATH_TOKEN.finditer(d):
        if m.group(1) is not None:
            raise ValueError(f"パスの命令に対応していません: {m.group(1)!r}")
        tokens.append(m.group(0))
    segments: Segments = []
    cmd: Optional[str] = None
    x = y = start_x = start_y = 0.0
    i = 0
    while i < len(tokens):
        if tokens[i].upper() in _PATH_ARGS:
            cmd = tokens[i]
            i += 1
            if cmd in "Zz":
                segments.append(("Z", ()))
                x, y = start_x, start_y
                continue
        if cmd is None or cmd in "Zz":
            raise ValueError(f"パスの座標の前に命令がありません: {d!r}")
        n = _PATH_ARGS[cmd.upper()]
        if i + n > len(tokens):
            raise ValueError(f"パスの座標が足りません: {d!r}")
        v = [float(t) for t in tokens[i : i + n]]
        i += n
        dx, dy = (x, y) if cmd.islower() else (0.0, 0.0)
        up = cmd.upper()
        if up == "M":
            x, y = v[0] + dx, v[1] + dy
            start_x, start_y = x, y
            segments.append(("M", (x, y)))
            cmd = "l" if cmd.islower() else "L"
        elif up == "C":
            pts = tuple(v[k] + (dx if k % 2 == 0 else dy) for k in range(6))
            segments.append(("C", pts))
            x, y = pts[4], pts[5]
        else:
            if up in "LH":
                x = v[0] + dx
            if up == "L":
                y = v[1] + dy
            if up == "V":
                y = v[0] + dy
            segments.append(("L", (x, y)))
    return segments


def _image_op(el: ImageElement, image_fn: _ImageFn) -> ImageOp:
    data, _ext = image_fn(el.img_bytes, el.ext)
    clip = _parse_d(el.clip_d) if el.clip_d else None
    orient = tuple(el.orient)
    turn = _ORIENT_TURNS.get(orient)
    if turn is None:
        data = _flip_pixels(data, _ORIENT_FLIPS.get(orient))
        turn = 0
    return ImageOp(el.rect, data, turn, clip)


def _flip_pixels(data: bytes, op: Optional[Image.Transpose]) -> bytes:
    """反転を含む向きの画像の画素を、表示の向きに並べ替えた PNG にする。

    PDF の画像の置き方は回転しか持たないので、反転は画素の側で済ませる。読めない画像と
    大きすぎる画像は原本のまま返す (`to_gray_image` と同じく 1 枚で書き出しを止めない)。
    """
    if op is None:
        return data
    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.width * im.height > MAX_GRAY_IMAGE_PIXELS:
                return data
            out = io.BytesIO()
            im.transpose(op).save(out, format="PNG")
            return out.getvalue()
    except Exception:  # noqa: BLE001 - 壊れた画像は原本へ倒す
        return data


def _backed_ops(
    el: TextElement, colors: cover.CoverColors, text_color: str
) -> List[Op]:
    """画像の上に描く文字か、四角を付けた文字: 四角があれば先に描き、その上に文字を描く。

    色は書き出しに乗る画像から採った値なので `color_fn` を通さない (`_cover_svg` と同じ)。
    """
    ops: List[Op] = []
    if has_cover_box(el):
        fill = _rgba(sanitize_color(colors.background))
        ops.append(RectOp(svg.cover_box(el), fill, None, 0.0))
    if el.text:
        edited = el.invisible or None
        ops.extend(_text_ops(el, sanitize_color, fill=text_color, edited=edited))
    return ops


def _text_ops(
    el: TextElement,
    color_fn: _ColorFn,
    *,
    fill: Optional[str] = None,
    edited: Optional[bool] = None,
) -> List[TextOp]:
    """文字要素 1 個の命令 (1 行 1 個)。向きのある文字は `_text_to_svg` と同じく回転前の箱で
    組み、命令に回転の角度と中心を持たせる。"""
    is_edited = edited if edited is not None else is_drawn_edited(el)
    local, pivot = svg.unrotate(el, is_edited)
    if el.stretch_x != 1.0:
        local, x0 = svg.unstretch(local, is_edited)
        ops = [
            _stretch_op(op, x0, el.stretch_x)
            for op in _body_ops(local, color_fn, fill, is_edited)
        ]
    else:
        ops = _body_ops(local, color_fn, fill, is_edited)
    if not el.rotation:
        return ops
    return [replace(op, rotation=el.rotation, pivot=pivot) for op in ops]


def _stretch_op(op: TextOp, x0: float, k: float) -> TextOp:
    """横書きの命令を、x0 を動かさずに横だけ k 倍する。"""
    x = x0 + (op.x - x0) * k
    return replace(op, x=x, scale_x=op.scale_x * k, pivot=(x, op.y))


def _body_ops(
    el: TextElement, color_fn: _ColorFn, fill: Optional[str], is_edited: bool
) -> List[TextOp]:
    """横書きの文字の命令。枝は `_text_body_svg` と 1 対 1 に対応する。"""
    color = _rgba(color_fn(fill if fill is not None else el.color))
    if color is None:
        return []
    box = el.bbox
    lines, size = element_layout(el) if is_edited else ([], draw_size(el))
    if len(lines) > 1:
        ys, central = svg.line_ys(el, len(lines))
        anchor = _WRAP_ANCHOR.get(el.wrap_align or "", "middle")
        x = box.x + box.w * _ANCHOR_SHIFT[anchor]
        ops = []
        for line, y in zip(lines, ys):
            fit = box.w if fonts.is_width_overflow(line, size, box.w) else None
            op = _line_op(el, line, (x, y, size), color, anchor, central, fit)
            if op is not None:
                ops.append(op)
        return ops

    stretch: Optional[float] = box.w if box.w > 0 else None
    central = False
    if not is_edited:
        # 未編集: 元のベースライン原点。全角約物は幅を合わせず字面の寄せだけを戻す。
        x, y, anchor = el.origin_x, el.origin_y, "start"
        punct = svg.fullwidth_punct_anchor(el.text) if box.w > 0 else None
        if punct is not None:
            stretch = None
            if punct != "start":
                anchor = punct
                x = box.x + box.w * _ANCHOR_SHIFT[anchor]
    elif el.wrap_align is not None:
        # 折返し連結の置換 (1 行): 縦は SVG と同じ `line_ys`、横は元の行の揃え。
        anchor = _WRAP_ANCHOR.get(el.wrap_align, "start")
        x, y = box.x + box.w * _ANCHOR_SHIFT[anchor], svg.line_ys(el, 1)[0][0]
        if not fonts.is_width_overflow(el.text, size, box.w):
            stretch = None
    else:
        # 置換後 (1 行): 箱の縦中央。幅を超える恐れがあれば左端から箱の幅へ縮め、収まれば中央。
        y, central = box.y + box.h / 2, True
        if fonts.is_width_overflow(el.text, draw_size(el), box.w):
            x, anchor = box.x, "start"
        else:
            stretch = None
            x, anchor = box.x + box.w / 2, "middle"
    op = _line_op(el, el.text, (x, y, size), color, anchor, central, stretch)
    return [op] if op is not None else []


def _line_op(
    el: TextElement,
    text: str,
    at: Tuple[float, float, float],
    color: Rgba,
    anchor: str,
    central: bool,
    stretch: Optional[float],
) -> Optional[TextOp]:
    """1 行の命令。`at` は SVG の (x, y, font-size)、`stretch` は textLength (無ければ `None`)。

    空白は SVG の既定と同じく畳んで前後を落とす (textLength の幅も畳んだ後の文字列の幅)。
    """
    x, y, size = at
    text = _SVG_SPACES.sub(" ", sanitize_text(text)).strip(" ")
    runs = pdf_fonts.pick_runs(draw_family(el), draw_weight(el), el.italic, text)
    width = sum(face.advance(t) for t, face in runs) * size
    if width <= 0:
        return None
    scale = stretch / width if stretch is not None else 1.0
    x -= width * scale * _ANCHOR_SHIFT[anchor]
    if central:
        # 字面の縦の中心 (ascender と descender の真ん中) が y に来るベースライン。
        face = runs[0][1]
        y += (face.ascender + face.descender) / 2 * size
    return TextOp(runs, x, y, size, color, scale, 0, (x, y))
