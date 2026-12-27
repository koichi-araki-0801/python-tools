"""中間モデル (Page) を SVG 文字列へ直接シリアライズする。

scene は編集 UI、モデルが真実。書き出しはモデルから直接行うことで決定的になり、
GUI なしでテスト可能・フォント名の崩れも起きない。
"""

from __future__ import annotations

import base64
import hashlib
import re
import unicodedata
from dataclasses import dataclass, replace
from typing import Callable, Dict, Iterable, Iterator, List, Optional, Tuple
from xml.sax.saxutils import escape, quoteattr

from model import fonts
from model.document import Page, RasterBackground
from model.elements import (
    CLOCKWISE_TURNS,
    UPRIGHT_ORIENT,
    Dash,
    Element,
    ImageElement,
    LineElement,
    PathElement,
    Rect,
    RectElement,
    TextElement,
    image_local_rect,
    local_box,
    sanitize_color,
    sanitize_text,
)
from model.geometry_ops import fmt_num, path_contains
from model.text_style import (
    draw_family,
    draw_pitch,
    draw_size,
    draw_weight,
    has_cover_box,
    is_drawn_edited,
)
from model.text_wrap import LINE_PITCH_RATIO, element_layout, estimated_width

from export import cover, font_embed
from export.grayscale import to_gray_color, to_gray_image

# 切り出し (clip) の四辺へ均等に置く余白 (pt)。実 PDF では図の外枠の罫線が図の最下端と
# ちょうど同じ座標にあり、余白なしで切り出すと `<clipPath>` が線幅の外半分を落として枠が
# 消える。余白は viewBox と `<clipPath>` にだけ効かせ、**要素の取捨には効かせない**
# (効かせると、図のすぐ上にある本文の行が余白へ映り込む。実測で間隔は 1.5pt しかない)。
CLIP_MARGIN = 6.0


@dataclass
class ExportReport:
    """書き出し 1 回で起きた degrade の件数。呼び手が渡したときだけ exporter が加算する
    (exporter 自体は状態を持たない)。``cover_fallback`` は上書き矩形の色を画像から採れず
    白/黒へ倒した箇所の数。"""

    cover_fallback: int = 0


def _with_margin(clip: Rect, page: Page) -> Rect:
    """clip の四辺へ `CLIP_MARGIN` を足す。ページの外へは出さない。"""
    x = max(0.0, clip.x - CLIP_MARGIN)
    y = max(0.0, clip.y - CLIP_MARGIN)
    return Rect(
        x,
        y,
        min(page.width_pt, clip.x1 + CLIP_MARGIN) - x,
        min(page.height_pt, clip.y1 + CLIP_MARGIN) - y,
    )


def _clip_id(rect: Rect) -> str:
    """clip 矩形ごとに決定的な ``<clipPath>`` id を作る。

    固定の id だと、複数ページの SVG を 1 文書へ inline したときに衝突し、後勝ちの
    `<clipPath>` だけが効いてしまう。XML id として安全な文字だけに寄せる (`.` は `_` へ畳む)。
    """
    raw = "-".join(["clip", *(fmt_num(v) for v in (rect.x, rect.y, rect.w, rect.h))])
    return re.sub(r"[^0-9A-Za-z_-]", "_", raw)


def _image_clip_id(el: ImageElement) -> str:
    """画像のクリップ形状ごとに決定的な ``<clipPath>`` id を作る。

    同じ形状は同じ id になるので、複数の画像が同じ切り抜きを共有しても定義は 1 個で済む。
    座標を id へ並べる ``_clip_id`` と違い、path の ``d`` は任意長になりうるのでダイジェストを使う
    (id の長さを一定に保つため。値そのものは決定的で、同一モデルからは常に同じ id が出る)。
    """
    shape = f"evenodd {el.clip_d}" if el.clip_even_odd else el.clip_d
    return "imgclip-" + hashlib.sha1(shape.encode("utf-8")).hexdigest()[:16]


def _rule(name: str, even_odd: bool) -> Tuple[str, Optional[str]]:
    """重なった所を穴にする塗り方の属性。既定 (nonzero) なら書かない。"""
    return name, "evenodd" if even_odd else None


# 既知拡張子だけの固定表 (`web/server.py` の `_MIME` と同型)。PDF から抽出した画像の ext は
# PyMuPDF の申告値をそのまま使っているため、任意拡張子から MIME を組み立てると
# `data:image/svg+xml;base64,...` 等の任意 MIME を作らせる入口になる。
_IMAGE_MIME = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
    "bmp": "image/bmp",
    "tiff": "image/tiff",
}


def _mime(ext: str) -> str:
    # 未知拡張子は `application/octet-stream` へ倒す (fail-close)。data URI の中身を
    # ブラウザが画像としてスニッフしないため、埋め込み画像相当には見えなくなる。
    return _IMAGE_MIME.get(ext.lower(), "application/octet-stream")


_ColorFn = Callable[[Optional[str]], Optional[str]]
_ImageFn = Callable[[bytes, str], Tuple[bytes, str]]


def identity_image(data: bytes, ext: str) -> Tuple[bytes, str]:
    return data, ext


def _open_svg(rect: Rect) -> List[str]:
    """XML 宣言と、`rect` を書き出し領域にした `<svg>` の開きタグ。"""
    view = " ".join(fmt_num(v) for v in (rect.x, rect.y, rect.w, rect.h))
    root = _attrs(
        ("xmlns", "http://www.w3.org/2000/svg"),
        ("xmlns:xlink", "http://www.w3.org/1999/xlink"),
        ("width", fmt_num(rect.w)),
        ("height", fmt_num(rect.h)),
        ("viewBox", view),
    )
    return ['<?xml version="1.0" encoding="UTF-8"?>', f"<svg {root}>"]


def _open_clip(rect: Rect) -> List[str]:
    """`rect` の外を切り落とす `<clipPath>` の定義と、それを掛ける `<g>` の開きタグ。

    要素のはみ出しを標準の clipPath で切るので、Office / Illustrator でも効く。
    """
    clip_id = _clip_id(rect)
    shape = f"<rect {_attrs(*_box_attrs(rect))}/>"
    return [
        f"<defs><clipPath {_attr('id', clip_id)}>{shape}</clipPath></defs>",
        f"<g {_attr('clip-path', _url(clip_id))}>",
    ]


def _image_clip_defs(live: List[Element], select: Rect) -> List[str]:
    """画像の切り抜き形状の `<defs>` (無ければ空)。個々の `<image>` は url(#...) で参照する。

    要素のタグを 1 つに保つための分離である (`_with_data_el` は開きタグの最初の空白へ属性を
    差し込むので、要素の直列化が <defs> で始まると data-el が <defs> に付いてしまう)。
    """
    shapes = {
        _image_clip_id(el): el
        for el in live
        if isinstance(el, ImageElement) and el.clip_d
        if intersects_export(el.bbox, select)
    }
    if not shapes:
        return []
    paths = "".join(
        f"<clipPath {_attr('id', cid)}>"
        f"<path {_attrs(('d', el.clip_d), _rule('clip-rule', el.clip_even_odd))}/>"
        "</clipPath>"
        for cid, el in shapes.items()
    )
    return [f"<defs>{paths}</defs>"]


def _url(element_id: str) -> str:
    return f"url(#{element_id})"


def fill_runs(elements: Iterable[Element]) -> Iterator[List[Element]]:
    """z 順の `elements` を、続いた同じ色の小さな塗り四角 (`_mergeable_fill`) ごとに区切る。

    ほかの要素は 1 つずつにする。`MERGE_MIN_RUN` 個以上のまとまりは、SVG も PDF も 1 つの図形で書く。
    """
    run: List[Element] = []
    for el in elements:
        fill = _mergeable_fill(el)
        if run and fill != run[0].fill:
            yield run
            run = []
        if fill is None:
            yield [el]
        else:
            run.append(el)
    if run:
        yield run


def is_unreplaced_ocr(el: Element) -> bool:
    """置き換えていない、透明な OCR の文字か (字は下の画像に見えている)。"""
    return isinstance(el, TextElement) and el.invisible and el.dict_match is None


def needs_backing(el: Element) -> bool:
    """画像の上に描く文字か、四角を付けた文字か (色を下の画像や塗りから採る)。"""
    return isinstance(el, TextElement) and (el.invisible or has_cover_box(el))


def export_area(page: Page, clip: Optional[Rect]) -> Tuple[Rect, Rect]:
    """書き出す要素を選ぶ矩形と、紙面にする矩形。`clip` があれば、紙面にだけ余白を足す。"""
    if clip is None:
        whole = page.export_rect()
        return whole, whole
    if clip.w <= 0 or clip.h <= 0:
        raise ValueError(f"図の範囲の大きさが正しくありません: {clip!r}")
    return clip, _with_margin(clip, page)


def _drawn_svg(
    el: Element, sampler, color_fn: _ColorFn, image_fn: _ImageFn, report
) -> str:
    """書き出しでの要素 1 個のタグ。描かないものは空文字列。"""
    if is_unreplaced_ocr(el):
        return ""
    if needs_backing(el):
        return _backed_text_svg(el, sampler, color_fn, report)
    return _element_to_svg(el, color_fn, image_fn)


def page_to_svg(
    page: Page,
    *,
    annotate: bool = False,
    grayscale: bool = False,
    clip: Optional[Rect] = None,
    report: Optional[ExportReport] = None,
    font_source: font_embed.FontSource = "embed",
) -> str:
    """Page を SVG 文字列へ。

    annotate=True のとき各要素タグに ``data-el="<id>"`` を付与する (Web UI が
    要素をクリック選択・ハイライトするため)。デフォルト False は書き出し用で、z 順に
    ``MERGE_MIN_RUN`` 個以上続く同色の小さな塗り矩形を 1 本の ``<path>`` にまとめる
    (``_mergeable_fill``)。まとめない要素は編集画面と同じ直列化で出る。

    grayscale=True は色を出すすべての箇所 (塗り・線・文字・画像・スキャン背景) を
    ``export/grayscale.py`` で灰色にする。モデルは変更しない。変換関数を引数で
    各出力関数へ渡す形にしてあるのは、``if grayscale`` を出力箇所ごとに散らすと
    新しい色属性を足したときに取りこぼすため。``_cover_svg`` は例外で、その色は
    既に灰色化した画像から採った値なので変換関数を渡さない。その箇所から新しい色を
    追加するときは、画像から採った値でなく、モデルに由来する色の場合だけ
    変換関数を取り戻す必要がある。

    clip は書き出し領域 (ページ座標の矩形)。None ならページ全体 (``export_rect``)。

    report を渡すと degrade 件数 (上書き矩形の採色失敗など) を書き込む。

    font_source は同梱書体の渡し方 (``font_embed.FontSource``)。既定の "embed" は書き出し用で、
    使う文字だけを切り出して埋め込む。"url" は画面の表示用で、サーバから丸ごと読ませる。
    """
    color_fn: _ColorFn = to_gray_color if grayscale else sanitize_color
    image_fn: _ImageFn = to_gray_image if grayscale else identity_image
    select, rect = export_area(page, clip)
    lines = _open_svg(rect)
    if clip is not None:
        lines.extend(_open_clip(rect))

    # 要素列はこの関数の中で変わらないので 1 度だけ確定させる (`live_elements` は呼ぶたびに
    # 絞り込みと並べ替えをやり直す)。
    live = page.live_elements()
    lines.extend(_image_clip_defs(live, select))

    if page.background and intersects_export(page.background.rect, select):
        data, ext = image_fn(page.background.png_bytes, "png")
        lines.append(_image_tag(page.background.rect, data, ext))

    sampler = cover_sampler(live, image_fn, page.background, color_fn)
    drawn = [el for el in live if intersects_export(el.bbox, select)]
    text_els: List[TextElement] = []  # 埋め込みフォントを集める文字
    for group in [[el] for el in drawn] if annotate else fill_runs(drawn):
        if len(group) >= MERGE_MIN_RUN:
            lines.append(_merged_rects_svg(group, color_fn))
            continue
        for el in group:
            if annotate and is_unreplaced_ocr(el):
                # 編集画面では透明で描き、クリック取り込みと確認一覧のマーカーの当たり判定を残す
                svg = _text_to_svg(el, color_fn, transparent=True)
            else:
                svg = _drawn_svg(el, sampler, color_fn, image_fn, report)
            if not svg:
                continue
            lines.append(_with_data_el(svg, el.id) if annotate else svg)
            if isinstance(el, TextElement):
                text_els.append(el)

    # 同梱フォント (BIZ UD) を使う場合のみ @font-face を置く (渡し方は `font_source`)
    css = font_embed.font_face_css(text_els, font_source)
    if css:
        lines.insert(2, f"<style>{css}</style>")

    if clip is not None:
        lines.append("</g>")

    lines.append("</svg>")
    return "\n".join(lines)


def _with_data_el(svg: str, el_id: int) -> str:
    """要素の開きタグに data-el 属性を差し込む。"""
    # 先頭は必ず "<tagname"。属性を持つタグは最初の空白、`<g>` のように属性の無い開きタグは
    # 最初の ">" の位置へ差す (空白を探すだけだと内側の <rect> に付いてしまう)。
    sp = svg.find(" ")
    gt = svg.find(">")
    pos = sp if 0 <= sp < gt else gt
    if pos < 0:
        return svg
    return f"{svg[:pos]} {_attr('data-el', el_id)}{svg[pos:]}"


def intersects_export(bbox: Rect, export: Rect) -> bool:
    # 幅か高さが 0 の要素 (罫線、点) は、辺に乗っているだけでも含める。図の外枠の下辺は図の最下端と
    # 同じ座標にあるのが普通で、落とすと枠が開く。
    if bbox.w == 0 or bbox.h == 0:
        return export.touches(bbox)
    return bbox.intersects(export)


def _center(box: Rect) -> Tuple[float, float]:
    """箱の中心。向きのある文字を回す中心と、採色する画像を選ぶ点に使う。"""
    return box.x + box.w / 2, box.y + box.h / 2


def _backed_text_svg(el: TextElement, sampler, color_fn: _ColorFn, report) -> str:
    """画像の上に描く文字か、四角を付けた文字。色の決め方は `backed_colors`。"""
    colors, text_color = backed_colors(el, sampler, color_fn)
    if not has_cover_box(el):
        return _text_to_svg(el, sanitize_color, fill=text_color, edited=True)
    if colors.fallback and report is not None:
        report.cover_fallback += 1
    return _cover_svg(el, colors, text_color)


def backed_colors(
    el: TextElement, sampler, color_fn: _ColorFn
) -> Tuple[cover.CoverColors, str]:
    """四角の色と文字の色。文字の色は、画像の上に描くもの (不可視) は下の色から採り、
    見えていた文字は自分の色のままにする (四角の色に溶け込むときだけ黒か白へ倒す)。"""
    colors = sampler(el)
    own = None if el.invisible else color_fn(el.color)
    if own is None or not cover.is_readable(own, colors.background):
        return colors, colors.foreground
    return colors, own


def _cover_svg(el: TextElement, colors: cover.CoverColors, text_color: str) -> str:
    """不可視・置換済みの文字: 背景色の矩形で元の字面を隠し、その上に置換語を描く。

    色は `cover_sampler` が**書き出しに乗る画像**から採った値なので、ここで
    `color_fn` を通さない (通すと灰色をもう一度灰色化することになり、周囲とずれる)。
    `<g>` で包むのは `_with_data_el` が 1 要素 1 開きタグを前提にするためである。
    複数行で描くときは、矩形を描く行の範囲と元の bbox の和へ広げる (行が bbox の外へ
    出ると、そこにある元の字面が透けるため)。
    """
    box = cover_box(el)
    back = ("fill", sanitize_color(colors.background))
    rect = f"<rect {_attrs(*_box_attrs(box), back)}/>"
    text = (
        _text_to_svg(el, sanitize_color, fill=text_color, edited=el.invisible or None)
        if el.text
        else ""
    )
    return f"<g>{rect}{text}</g>"


def cover_box(el: TextElement) -> Rect:
    """上書き矩形の箱。元の bbox を、複数行で描くときは行の範囲との和へ広げる。"""
    box = el.bbox
    lines, size = element_layout(el) if el.text else ([], draw_size(el))
    if len(lines) > 1 or (lines and el.reflow):
        if el.rotation:
            # 向きのある文字は回転前の箱で行の範囲を測り、表示の向きへ回して元の bbox と合わせる。
            local = local_copy(el)
            top, bottom = _lines_ink_span(local, len(lines), size)
            span = Rect.from_xyxy(local.bbox.x, top, local.bbox.x1, bottom)
            span = turn_box(span, el.rotation, *_center(el.bbox))
            box = Rect.from_xyxy(
                min(box.x, span.x),
                min(box.y, span.y),
                max(box.x1, span.x1),
                max(box.y1, span.y1),
            )
        else:
            top, bottom = _lines_ink_span(el, len(lines), size)
            box = Rect.from_xyxy(box.x, min(box.y, top), box.x1, max(box.y1, bottom))
    return box


def _overlap(a: Rect, b: Rect) -> Rect:
    """2 つの箱の重なり。重ならなければ幅か高さが 0 の箱。"""
    x0, y0 = max(a.x, b.x), max(a.y, b.y)
    return Rect(x0, y0, max(0.0, min(a.x1, b.x1) - x0), max(0.0, min(a.y1, b.y1) - y0))


def cover_sampler(
    live: List[Element],
    image_fn: _ImageFn,
    background: Optional[RasterBackground],
    color_fn: _ColorFn = sanitize_color,
) -> Callable[[TextElement], cover.CoverColors]:
    """要素の中心の下にあるもののうち、いちばん上の画像か塗りから採色する。無ければスキャン背景、
    それも無ければ紙の白。塗りは書き出しの色 (`color_fn`) で採る。

    採る前に画像を `image_fn` へ通すのは、矩形の色を**書き出しに乗る画像**から採るためである
    (グレー書き出しで元のカラー画像から採ると、矩形は輝度変換だけ・画像は `tone_curve` も
    掛かるため、矩形だけが暗い当て板になる)。デコードは 1 回の書き出しの中で画像ごと 1 度。
    """
    under: Optional[List[Element]] = None  # 上から順。四角を描く文字があるときだけ作る
    decoded: Dict[
        int, Optional[object]
    ] = {}  # 値は Pillow の Image (型は cover.py に閉じる)

    def image_for(key: int, data: bytes, ext: str):
        if key not in decoded:
            decoded[key] = cover.decode_image(image_fn(data, ext)[0])
        return decoded[key]

    def sample(el: TextElement) -> cover.CoverColors:
        nonlocal under
        if under is None:
            painted = (
                e for e in live if isinstance(e, ImageElement) or _opaque_fill(e)
            )
            under = sorted(painted, key=lambda e: -e.z)
        cx, cy = _center(el.bbox)
        for img in under:
            if not isinstance(img, ImageElement):
                # 塗りは、文字より上にあるもの (手前の図形) を除く
                if img.z < el.z and _fill_covers(img, cx, cy):
                    return cover.on_fill(color_fn(img.fill))
                continue
            # 見える箱 (`bbox`) で選び、文字の箱も見える箱で切ってから、置いた箱 (`rect`)
            # の画素を採る。切り抜かれて見えない所の画素を、文字の色に使わない
            b = img.bbox
            if b.x <= cx <= b.x1 and b.y <= cy <= b.y1:
                decoded_img = image_for(img.id, img.img_bytes, img.ext)
                seen = _overlap(el.bbox, b)
                return cover.sample_colors(decoded_img, img.rect, seen, img.orient)
        bg = background
        if bg is not None:
            # ラスタ背景は要素ではないので負のキーを使う (要素 id は `model/elements.py` の
            # `itertools.count(1)` で必ず 1 以上になり、負の値と衝突しない)。
            return cover.sample_colors(
                image_for(-1, bg.png_bytes, "png"), bg.rect, el.bbox
            )
        return cover.PAPER

    return sample


def _opaque_fill(el) -> bool:
    """不透明に塗る矩形か図形か。"""
    if not isinstance(el, (RectElement, PathElement)) or el.fill is None:
        return False
    v = el.fill.strip()
    return v not in ("none", "transparent", "currentColor") and not (
        _TRANSLUCENT_HEX.match(v)
    )


def _fill_covers(el, x: float, y: float) -> bool:
    r = el.bbox
    if not (r.x <= x <= r.x1 and r.y <= y <= r.y1):
        return False
    if isinstance(el, RectElement):
        return True
    return path_contains(el.d, x, y, even_odd=el.even_odd)


# 書き出しで 1 本の <path> へまとめる塗り矩形の並びの条件。狙いは 1 セルを 1 矩形で描いた QR で、
# 最小 (21×21 セル) でも黒セルが数百個あり、セルは数 pt 以下。帯・棒グラフの棒・表の罫線 (短い
# 細い矩形の連結) は、辺が 5pt を超えるか 16 個に届かないので個別の図形のまま残り、Illustrator や
# Office で 1 本ずつ動かせる。条件は形の判定ではないので、同じ条件を満たす点線・網点もまとまる
# (見た目は変わらず、個別に動かせなくなるだけ)。逆に、横に続くセルを 1 本の矩形にまとめて描いた
# QR や、セルが 5pt を超える大きな QR は対象外で、継ぎ目が残る。
MERGE_MIN_RUN = 16
_MERGE_MAX_CELL = 5.0

# 半透明の塗り (#rgba / #rrggbbaa) はまとめない。重なった矩形を 1 本のパスにすると重なり部分の
# 塗りが 1 回分になり、見た目の濃さが変わる。
_TRANSLUCENT_HEX = re.compile(r"^#(?:[0-9a-fA-F]{4}|[0-9a-fA-F]{8})$")


def _mergeable_fill(el) -> Optional[str]:
    """書き出しで隣の矩形と 1 本の ``<path>`` へまとめてよい塗り矩形なら、その塗り色を返す。

    1 セルずつ別の塗りで描かれた QR コードは、セルごとの ``<rect>`` だとブラウザ・Office が
    図形ごとにアンチエイリアスを掛け、隣り合うセルの境目が白く透ける。1 本のパスの内部では
    境目が輪郭にならないので透けない。対象は線なし・不透明な塗りで、幅・高さが 0 以上
    ``_MERGE_MAX_CELL`` 以下の ``RectElement`` だけ。
    """
    if not isinstance(el, RectElement) or el.stroke not in (None, "none"):
        return None
    # 負の幅・高さは <rect> なら描かれないが、<path> にすると逆向きのサブパスとして描かれ、
    # nonzero で重なる矩形に穴を開ける。
    if not (0 <= el.rect.w <= _MERGE_MAX_CELL and 0 <= el.rect.h <= _MERGE_MAX_CELL):
        return None
    fill = el.fill
    if fill is None:
        return None
    # `sanitize_color` は前後の空白を落としてから受け付けるので、判定も同じ値で行う。
    v = fill.strip()
    if v in ("none", "transparent") or _TRANSLUCENT_HEX.match(v):
        return None
    return fill


def _merged_rects_svg(run: List[RectElement], color_fn: _ColorFn) -> str:
    """同じ塗りの矩形の並びを 1 本の ``<path>`` にする。矩形 1 個 = サブパス 1 個で、形は
    ``pdf_engine._items_to_path_d`` の ``re`` と同じ ``M x0,y0 H x1 V y1 H x0 Z`` を、同じく
    空白で区切って並べる。"""
    d = " ".join(
        f"M{fmt_num(r.rect.x)},{fmt_num(r.rect.y)}H{fmt_num(r.rect.x1)}V{fmt_num(r.rect.y1)}H{fmt_num(r.rect.x)}Z"
        for r in run
    )
    paint = _paint("fill", run[0].fill, color_fn) + _paint("stroke", None, color_fn)
    return f"<path {_attrs(('d', d), *paint)}/>"


def _element_to_svg(
    el, color_fn: _ColorFn = sanitize_color, image_fn: _ImageFn = identity_image
) -> str:
    if isinstance(el, TextElement):
        return _text_to_svg(el, color_fn)
    if isinstance(el, LineElement):
        attrs = _attrs(
            ("x1", fmt_num(el.x0)),
            ("y1", fmt_num(el.y0)),
            ("x2", fmt_num(el.x1)),
            ("y2", fmt_num(el.y1)),
            *_paint("stroke", el.color, color_fn),
            ("stroke-width", fmt_num(el.width)),
            *_dash_attrs(el.dash),
        )
        return f"<line {attrs}/>"
    if isinstance(el, (RectElement, PathElement)):
        is_rect = isinstance(el, RectElement)
        shape = _box_attrs(el.rect) if is_rect else (("d", el.d),)
        attrs = _attrs(
            *shape,
            *_paint("fill", el.fill, color_fn),
            _rule("fill-rule", not is_rect and el.even_odd),
            *_paint("stroke", el.stroke, color_fn),
            ("stroke-width", fmt_num(el.stroke_width)),
            *_dash_attrs(el.dash),
        )
        return f"<{'rect' if is_rect else 'path'} {attrs}/>"
    if isinstance(el, ImageElement):
        data, ext = image_fn(el.img_bytes, el.ext)
        clip_id = _image_clip_id(el) if el.clip_d else None
        if el.orient != UPRIGHT_ORIENT:
            return _oriented_image_tag(el, data, ext, clip_id)
        return _image_tag(el.rect, data, ext, clip_id)
    return ""


def _attr(name: str, value) -> str:
    """SVG 属性 1 個を ``name="value"`` の形で直列化する。

    **SVG 属性はこの関数経由でのみ書く**。f-string で属性を直接組む箇所を残すと、
    そこがエスケープ漏れの入口になる。漏れは「この関数を使っていない箇所」として機械検出できる
    (``test/test_svg_exporter.py``)。

    """
    return f"{name}={quoteattr(str(value))}"


def _attrs(*pairs: Tuple[str, object]) -> str:
    """属性の並び。値が `None` のものは書かない。"""
    return " ".join(_attr(name, v) for name, v in pairs if v is not None)


def _paint(
    name: str, color, color_fn: _ColorFn = sanitize_color
) -> Tuple[Tuple[str, object], ...]:
    """塗り・線の色と、その不透明度の属性。**出口側の関門**で、入口 (``_rpc_addBorder``) を迂回して
    モデルへ直接不正な色を入れられても、ここで ``ValueError`` になる。
    ``color_fn`` はグレー化のための差し替え点で、``to_gray_color`` も内部で
    ``sanitize_color`` を通すので関門は緩まない。"""
    return _color_attrs(name, color_fn(color) if color else "none")


def _color_attrs(name: str, color: Optional[str]) -> Tuple[Tuple[str, object], ...]:
    """色を、6 桁の色と `*-opacity` に分けて書く。末尾に不透明度の付いた 8 桁の色を、Office は
    黒とみなす (線なら消える)。"""
    if color is None or not _TRANSLUCENT_HEX.match(color):
        return ((name, color),)
    digits = color[1:] if len(color) == 9 else "".join(c * 2 for c in color[1:])
    opacity = fmt_num(int(digits[6:], 16) / 255)
    return (name, f"#{digits[:6]}"), (f"{name}-opacity", opacity)


_LINE_CAPS = {1: "round", 2: "square"}


def _dash_attrs(dash: Optional[Dash]) -> Tuple[Tuple[str, Optional[str]], ...]:
    if dash is None:
        return ()
    return (
        ("stroke-dasharray", " ".join(fmt_num(v) for v in dash.pattern)),
        ("stroke-dashoffset", fmt_num(dash.offset) if dash.offset else None),
        ("stroke-linecap", _LINE_CAPS.get(dash.cap)),
    )


def _box_attrs(box: Rect) -> Tuple[Tuple[str, str], ...]:
    return (
        ("x", fmt_num(box.x)),
        ("y", fmt_num(box.y)),
        ("width", fmt_num(box.w)),
        ("height", fmt_num(box.h)),
    )


# 中黒。全角約物のうち唯一、字面が枠の中央に来る。
_MIDDLE_DOT = "・"


def _fullwidth_punct_anchor(text: str) -> Optional[str]:
    """全角約物 1 文字なら字面を寄せる向き ("start"/"middle"/"end")、それ以外は None。

    元 PDF は等幅の和文フォントで組まれ、開き約物は全角枠の右半分・閉じ約物と句読点は
    左半分に字面が来る前提で座標が付いている。同梱の BIZ UDPGothic はプロポーショナルで
    約物の字面を枠の左へ詰めるため、開き約物をそのまま原点へ置くと直前の閉じ約物と重なる
    (実 PDF の ``］［`` は全角枠がほぼ同じ位置にある)。寄せ方は Unicode の一般カテゴリで
    決まるので、文字を列挙しない。
    """
    if len(text) != 1 or unicodedata.east_asian_width(text) not in ("W", "F"):
        return None
    category = unicodedata.category(text)
    if category not in ("Ps", "Pe", "Pi", "Pf", "Po"):
        return None
    if text == _MIDDLE_DOT:
        return "middle"
    return "end" if category in ("Ps", "Pi") else "start"


def _text_to_svg(
    el: TextElement,
    color_fn: _ColorFn = sanitize_color,
    *,
    fill: Optional[str] = None,
    transparent: bool = False,
    edited: Optional[bool] = None,
) -> str:
    """文字要素 1 個の ``<text>``。向きのある文字 (``rotation != 0``) は「回転前の箱」で
    今の組み方をし、出来た ``<text>`` を ``transform="rotate(...)"`` で表示の向きへ回す。

    回す中心は、未編集なら元のベースライン原点、置換後は bbox の中心。回転前の箱も同じ中心で
    bbox を逆に回して作る (未編集の箱を bbox の中心で作ると、全角約物の寄せ先が origin から
    ずれる)。``rotation == 0`` には何も付けない (単位の transform も付けない)。

    横に伸ばした文字 (``stretch_x != 1``) は、回転前の箱を狭めて組み (`unstretch`)、回転の内側で
    横だけ引き伸ばす。属性を 2 つ書くと XML として壊れるので、transform は 1 つにまとめる。
    """
    is_edited = edited if edited is not None else is_drawn_edited(el)
    paint = color_fn(fill if fill is not None else el.color)
    if el.rotation == 0 and el.stretch_x == 1.0:
        return _text_body_svg(el, is_edited, paint, transparent)
    local, (cx, cy) = unrotate(el, is_edited)
    moves = []
    if el.rotation:
        moves.append(f"rotate({el.rotation} {fmt_num(cx)} {fmt_num(cy)})")
    if el.stretch_x != 1.0:
        local, x0 = unstretch(local, is_edited)
        # 先に丸めた比から平行移動を出す (別々に丸めると、x の大きい所で左端がずれる)
        k = round(el.stretch_x, 6)
        moves.append(f"matrix({k:g} 0 0 1 {fmt_num(x0 * (1 - k))} 0)")
    svg = _text_body_svg(local, is_edited, paint, transparent)
    return f"<text {_attr('transform', ' '.join(moves))} {svg[len('<text ') :]}"


def unrotate(
    el: TextElement, is_edited: bool
) -> Tuple[TextElement, Tuple[float, float]]:
    """「回転前の箱」を持つ向き 0 の写しと、回す中心。向きの無い文字はそのまま返す。"""
    if is_edited:
        pivot = _center(el.bbox)
        return (local_copy(el) if el.rotation else el), pivot
    pivot = (el.origin_x, el.origin_y)
    if not el.rotation:
        return el, pivot
    back = turn_box(el.bbox, -el.rotation % 360, *pivot)
    return replace(el, bbox=back, rotation=0), pivot


def unstretch(local: TextElement, is_edited: bool) -> Tuple[TextElement, float]:
    """横に伸ばす前の箱を持つ `stretch_x = 1` の写しと、伸ばすときに動かさない x。

    動かさない x は、置換後は箱の左端、未編集は描き始めの `origin_x`。
    """
    b, k = local.bbox, local.stretch_x
    x0 = b.x if is_edited else local.origin_x
    box = Rect(x0 + (b.x - x0) / k, b.y, b.w / k, b.h)
    return replace(local, bbox=box, stretch_x=1.0), x0


def local_copy(el: TextElement) -> TextElement:
    """bbox の中心で回して向きを 0 に戻した写し。箱 (`local_box`) と基準位置を一緒に戻す。
    置換後の文字の組み方に使う。"""
    if el.rotation not in CLOCKWISE_TURNS:
        return replace(el, rotation=0)
    cx, cy = _center(el.bbox)
    back = CLOCKWISE_TURNS[360 - el.rotation]
    dx, dy = back(el.origin_x - cx, el.origin_y - cy)
    return replace(
        el,
        bbox=local_box(el.bbox, el.rotation),
        origin_x=cx + dx,
        origin_y=cy + dy,
        rotation=0,
    )


def turn_box(box: Rect, rotation: int, cx: float, cy: float) -> Rect:
    """`box` を (cx, cy) を中心に `rotation` (90/180/270) だけ回した、軸に揃った箱。"""
    turn = CLOCKWISE_TURNS[rotation]
    pts = [turn(x - cx, y - cy) for x in (box.x, box.x1) for y in (box.y, box.y1)]
    xs = [cx + p[0] for p in pts]
    ys = [cy + p[1] for p in pts]
    return Rect.from_xyxy(min(xs), min(ys), max(xs), max(ys))


@dataclass(frozen=True)
class TextLine:
    """描く 1 行。`fit` は、この幅にぴったり合わせて描く (`None` なら合わせない)。"""

    text: str
    x: float
    y: float
    fit: Optional[float]


@dataclass(frozen=True)
class TextLayout:
    """横書きの文字の置き方。SVG と PDF の書き出しが同じものを使う。

    `anchor` は行の x がどこを指すか ("start" / "middle" / "end")。`central` なら y は字の縦の中央、
    そうでなければベースライン。
    """

    lines: List[TextLine]
    size: float
    anchor: str
    central: bool


# 折返しの行の揃え (`TextElement.wrap_align`) と、行の x が指す所
_WRAP_ANCHOR = {"left": "start", "center": "middle", "right": "end"}


def _anchor_x(box: Rect, anchor: str) -> float:
    return {"start": box.x, "middle": box.x + box.w / 2, "end": box.x1}[anchor]


def text_layout(el: TextElement, is_edited: bool) -> TextLayout:
    """横書きの文字 `el` をどこへどう置くか。

    - 未編集: 元の PDF のベースライン原点に置き、代わりの書体でも幅が変わらないよう元の幅に
      合わせる。全角の約物は、合わせると字面が潰れるので寄せる向きだけを戻す。
    - 折り返した文字: 元の行の揃えで置く。
    - そのほかの置き換えた文字: 箱の縦横の中央。横に入りきらない行だけ、箱の幅に縮める。
    """
    box = el.bbox
    width = box.w if box.w > 0 else None
    if not is_edited:
        x, anchor, fit = el.origin_x, "start", width
        punct = _fullwidth_punct_anchor(el.text) if width else None
        if punct is not None:
            fit = None
            if punct != "start":
                x, anchor = _anchor_x(box, punct), punct
        line = TextLine(el.text, x, el.origin_y, fit)
        return TextLayout([line], draw_size(el), anchor, False)

    rows, size = element_layout(el)
    if len(rows) <= 1:
        rows = [el.text]
    room = estimated_width(el)
    over = [fonts.is_width_overflow(row, size, room) for row in rows]
    if el.wrap_align is not None:
        anchor = _WRAP_ANCHOR.get(el.wrap_align, "start")
    else:
        # 1 行で入りきらないときは左端から箱いっぱいに置く
        anchor = "start" if len(rows) == 1 and over[0] else "middle"
    x = _anchor_x(box, anchor)
    ys, central = line_ys(el, len(rows))
    fits = [width if o else None for o in over]
    lines = [TextLine(row, x, y, fit) for row, y, fit in zip(rows, ys, fits)]
    return TextLayout(lines, size, anchor, central)


def _text_body_svg(
    el: TextElement, is_edited: bool, paint: str, transparent: bool
) -> str:
    """横書きの文字の `<text>`。2 行以上なら、行ごとの `<tspan>` を中に並べる。`paint` は文字の色。"""
    layout = text_layout(el, is_edited)
    weight = draw_weight(el)
    color, *opacity = _color_attrs("fill", paint)
    central = ("dominant-baseline", "central" if layout.central else None)
    first, single = layout.lines[0], len(layout.lines) == 1
    attrs = _attrs(
        ("x", fmt_num(first.x)),
        ("y", fmt_num(first.y)),
        central,
        ("text-anchor", None if layout.anchor == "start" else layout.anchor),
        # 代わりの書体でも崩れないよう、和文の補完と汎用名を後ろに並べる
        ("font-family", fonts.fallback_css(draw_family(el), el.text)),
        ("font-size", fmt_num(layout.size)),
        color,
        *((("fill-opacity", 0),) if transparent else opacity),
        ("font-weight", weight if weight != 400 else None),
        ("font-style", "italic" if el.italic else None),
        *(_fit_attrs(first) if single else ()),
    )
    if single:
        return f"<text {attrs}>{escape(sanitize_text(first.text))}</text>"
    # y は行ごとの絶対値で書く (`dy` の積み上げはビューアで誤差が出やすい)。SVG 1.1 のビューアは
    # dominant-baseline を <tspan> へ継承しないので、各行にも付ける。
    spans = "".join(
        f"<tspan {_attrs(('x', fmt_num(n.x)), ('y', fmt_num(n.y)), central, *_fit_attrs(n))}>"
        f"{escape(sanitize_text(n.text))}</tspan>"
        for n in layout.lines
    )
    return f"<text {attrs}>{spans}</text>"


def _fit_attrs(line: TextLine) -> Tuple[Tuple[str, str], ...]:
    if line.fit is None:
        return ()
    return ("textLength", fmt_num(line.fit)), ("lengthAdjust", "spacingAndGlyphs")


# 行の字面の縦の広がり (font_size に対する比)。上端 = ベースライン - 1.0 倍、下端 =
# ベースライン + 0.25 倍とみなす。背景矩形を描く行の範囲まで広げるときの概算。
_INK_ASCENT = 1.0
_INK_DESCENT = 0.25


def line_ys(el: TextElement, k: int) -> Tuple[List[float], bool]:
    """k 行の各行の y と、y が縦中央 (`dominant-baseline="central"`) か。

    折返し連結はベースラインで並べる。元の行数 n 以下なら下揃え、超えたら上揃え:

        k <= n (n = 3, k = 2)        k > n (n = 2, k = 3)
        ----------------------       ----------------------
        y0 = origin_y - p            y0 = first (元の 1 行目)
        y1 = origin_y                y1 = y0 + p
                                     y2 = y0 + 2p

    幅を引き直した文字 (`reflow`) の k <= n は、1 行目と最終行のベースラインの真ん中を中心に並べる
    (k = n なら元の位置と同じ)。
    p は記録した `line_pitch` (手で大きさを固定したらその比で伸縮した `draw_pitch`)。行をまとめて
    いない文字の行間は、描く大きさ × `LINE_PITCH_RATIO` にする。1 行の語は 1 行目を今の位置
    (bbox の縦中央) に置いて下へ、上書きは行の固まり (高さ k 行分) を bbox の縦中央に置く。
    """
    pitch = draw_size(el) * LINE_PITCH_RATIO
    if el.wrap_align is not None:
        pitch = draw_pitch(el) or pitch
        # 元の 1 行目。決めた大きさで伸び縮みする `pitch` でなく、元の行の間隔で求める
        n = el.wrap_line_count
        first = el.origin_y - (n - 1) * el.line_pitch
        if k > n:
            return [first + i * pitch for i in range(k)], False
        if el.reflow:
            mid = (first + el.origin_y) / 2
            return [mid + (i - (k - 1) / 2) * pitch for i in range(k)], False
        return [el.origin_y - (k - 1 - i) * pitch for i in range(k)], False
    cy = el.bbox.y + el.bbox.h / 2
    if el.manual_cover:
        cy -= (k - 1) * pitch / 2
    return [cy + i * pitch for i in range(k)], True


def _lines_ink_span(el: TextElement, k: int, fs: float) -> Tuple[float, float]:
    """k 行を字の大きさ `fs` で描いたときの字面の上端と下端 (y)。"""
    ys, central = line_ys(el, k)
    if central:
        # 縦中央は字面の上端と下端の真ん中とみなす。
        half = fs * (_INK_ASCENT + _INK_DESCENT) / 2
        return ys[0] - half, ys[-1] + half
    return ys[0] - fs * _INK_ASCENT, ys[-1] + fs * _INK_DESCENT


def _oriented_image_tag(
    el: ImageElement, data: bytes, ext: str, clip_id: Optional[str]
) -> str:
    """向きのある画像 (`orient` が既定以外) を、画素の縦横のままの箱に置いて `transform` で回す。

    `orient` は `rect` の中心 (cx, cy) を中心にした回転・反転なので、行列の平行移動は
    中心が動かない分 (cx, cy) - orient * (cx, cy) になる。クリップは表示上の形なので、回す前の
    `<image>` には付けず外側の `<g>` に付ける。
    """
    a, b, c, d = el.orient
    cx = el.rect.x + el.rect.w / 2
    cy = el.rect.y + el.rect.h / 2
    e = cx - a * cx - c * cy
    f = cy - b * cx - d * cy
    matrix = f"matrix({' '.join(fmt_num(v) for v in (a, b, c, d, e, f))})"
    tag = _image_tag(image_local_rect(el), data, ext, transform=matrix)
    if not clip_id:
        return tag
    return f"<g {_attr('clip-path', _url(clip_id))}>{tag}</g>"


def _image_tag(
    rect: Rect,
    data: bytes,
    ext: str,
    clip_id: Optional[str] = None,
    transform: Optional[str] = None,
) -> str:
    b64 = base64.b64encode(data).decode("ascii")
    attrs = _attrs(
        *_box_attrs(rect),
        ("xlink:href", f"data:{_mime(ext)};base64,{b64}"),
        # 既定では画素の縦横の比を保って余白が出る。PDF は画像を箱いっぱいに伸ばして描く
        ("preserveAspectRatio", "none"),
        ("clip-path", _url(clip_id) if clip_id else None),
        ("transform", transform),
    )
    return f"<image {attrs}/>"
