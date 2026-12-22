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
from typing import Callable, Dict, List, Optional, Tuple
from xml.sax.saxutils import escape, quoteattr

from model import fonts
from model.document import Page, RasterBackground
from model.elements import (
    CLOCKWISE_TURNS,
    UPRIGHT_ORIENT,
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
from model.geometry_ops import path_contains
from model.text_style import (
    draw_family,
    draw_pitch,
    draw_size,
    draw_weight,
    has_cover_box,
    is_drawn_edited,
)
from model.text_wrap import LINE_PITCH_RATIO, element_layout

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


def _fmt(v: float) -> str:
    return f"{v:.3f}".rstrip("0").rstrip(".")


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

    固定 id ``clip-export`` のままだと、複数ページの SVG を 1 文書へ inline したときに
    id が衝突し、後勝ちの `<clipPath>` だけが効いてしまう。座標を id に含めれば
    同一モデル・同一 clip から常に同じ id になり (決定性は保つ)、矩形が違えば別の id に
    なる。XML id として安全な文字だけに寄せる (小数点の `.` は許可リストに無いので `_` へ畳む)。
    """
    raw = (
        "clip-"
        + _fmt(rect.x)
        + "-"
        + _fmt(rect.y)
        + "-"
        + _fmt(rect.w)
        + "-"
        + _fmt(rect.h)
    )
    return re.sub(r"[^0-9A-Za-z_-]", "_", raw)


def _image_clip_id(d: str) -> str:
    """画像のクリップ形状ごとに決定的な ``<clipPath>`` id を作る。

    同じ形状は同じ id になるので、複数の画像が同じ切り抜きを共有しても定義は 1 個で済む。
    座標を id へ並べる ``_clip_id`` と違い、path の ``d`` は任意長になりうるのでダイジェストを使う
    (id の長さを一定に保つため。値そのものは決定的で、同一モデルからは常に同じ id が出る)。
    """
    return "imgclip-" + hashlib.sha1(d.encode("utf-8")).hexdigest()[:16]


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


def _identity_image(data: bytes, ext: str) -> Tuple[bytes, str]:
    return data, ext


def page_to_svg(
    page: Page,
    *,
    annotate: bool = False,
    grayscale: bool = False,
    clip: Optional[Rect] = None,
    report: Optional[ExportReport] = None,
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
    """
    color_fn: _ColorFn = to_gray_color if grayscale else sanitize_color
    image_fn: _ImageFn = to_gray_image if grayscale else _identity_image
    # 要素の取捨は clip そのもの、viewBox と `<clipPath>` は余白を足した矩形で行う。
    select = clip if clip is not None else page.export_rect()
    rect = _with_margin(clip, page) if clip is not None else select
    lines: List[str] = []
    lines.append('<?xml version="1.0" encoding="UTF-8"?>')
    viewbox = f"{_fmt(rect.x)} {_fmt(rect.y)} {_fmt(rect.w)} {_fmt(rect.h)}"
    lines.append(
        "<svg "
        + _attr("xmlns", "http://www.w3.org/2000/svg")
        + " "
        + _attr("xmlns:xlink", "http://www.w3.org/1999/xlink")
        + " "
        + _attr("width", _fmt(rect.w))
        + " "
        + _attr("height", _fmt(rect.h))
        + " "
        + _attr("viewBox", viewbox)
        + ">"
    )

    if clip is not None:
        if clip.w <= 0 or clip.h <= 0:
            raise ValueError(f"図の範囲の大きさが正しくありません: {clip!r}")
        # 交差する要素のはみ出しは標準の clipPath で切る (Office / Illustrator でも効く)。
        # 属性は _attr 経由で組む (f-string で直接組むと test_export_escaping が止める)。
        # id は clip 矩形ごとに決定的にする (複数ページを 1 文書へ inline しても衝突しない)。
        clip_id = _clip_id(rect)
        lines.append(
            "<defs><clipPath "
            + _attr("id", clip_id)
            + "><rect "
            + _attr("x", _fmt(rect.x))
            + " "
            + _attr("y", _fmt(rect.y))
            + " "
            + _attr("width", _fmt(rect.w))
            + " "
            + _attr("height", _fmt(rect.h))
            + "/></clipPath></defs>"
        )
        lines.append("<g " + _attr("clip-path", "url(#" + clip_id + ")") + ">")

    # 要素列はこの関数の中で変わらないので 1 度だけ確定させる (`live_elements` は呼ぶたびに
    # 絞り込みと並べ替えをやり直す)。
    live = page.live_elements()
    # 画像のクリップ形状はここで <defs> へまとめ、個々の <image> は url(#...) で参照する。
    # 要素タグを単一タグに保つための分離である (`_with_data_el` は開きタグの最初の空白へ
    # 属性を差し込むので、要素の直列化が <defs> で始まると data-el が <defs> に付いてしまう)。
    # 収集は描画と同じ交差判定で行う (書き出し領域の外にある画像の定義を残さない)。
    clip_defs: List[Tuple[str, str]] = []
    seen_clip_ids = set()
    for el in live:
        if not isinstance(el, ImageElement) or not el.clip_d:
            continue
        if not _intersects_export(el.bbox, select):
            continue
        cid = _image_clip_id(el.clip_d)
        if cid not in seen_clip_ids:
            seen_clip_ids.add(cid)
            clip_defs.append((cid, el.clip_d))
    if clip_defs:
        parts = ["<defs>"]
        for cid, d in clip_defs:
            parts.append(
                "<clipPath "
                + _attr("id", cid)
                + "><path "
                + _attr("d", d)
                + "/></clipPath>"
            )
        parts.append("</defs>")
        lines.append("".join(parts))

    # スキャン背景
    if page.background is not None:
        b = page.background
        if _intersects_export(b.rect, select):
            data, ext = image_fn(b.png_bytes, "png")
            lines.append(_image_tag(b.rect, data, ext))

    text_els: List[TextElement] = []
    sampler = _cover_sampler(live, image_fn, page.background, color_fn)
    # 書き出し (annotate=False) では、z 順に途切れず続く同色の小さな塗り矩形が MERGE_MIN_RUN
    # 個以上あれば 1 本の <path> にまとめる (`_mergeable_fill`)。編集画面はセルごとに data-el が
    # 要るのでまとめない。
    run: List[RectElement] = []

    def flush() -> None:
        if len(run) >= MERGE_MIN_RUN:
            lines.append(_merged_rects_svg(run, color_fn))
        else:
            lines.extend(_element_to_svg(r, color_fn, image_fn) for r in run)
        run.clear()

    for el in live:
        if not _intersects_export(el.bbox, select):
            continue
        fill = None if annotate else _mergeable_fill(el)
        if fill is not None:
            if run and run[0].fill != fill:
                flush()
            run.append(el)
            continue
        flush()
        if isinstance(el, TextElement) and el.invisible:
            if el.dict_match is None:
                # 未置換の OCR 文字: 字面は画像にあるので書き出しでは描かない。編集画面では
                # 透明で描き、クリック取り込みと確認一覧のマーカーの当たり判定を残す。
                if not annotate:
                    continue
                svg = _text_to_svg(el, color_fn, transparent=True)
                emits_text = True
            else:
                svg = _backed_text_svg(el, sampler, color_fn, report)
                emits_text = bool(el.text)
        elif isinstance(el, TextElement) and has_cover_box(el):
            svg = _backed_text_svg(el, sampler, color_fn, report)
            emits_text = True
        else:
            svg = _element_to_svg(el, color_fn, image_fn)
            emits_text = isinstance(el, TextElement)
        if svg:
            if annotate:
                svg = _with_data_el(svg, el.id)
            lines.append(svg)
            if emits_text:  # 埋め込みフォントの収集は実際に <text> を出した要素だけ
                text_els.append(el)
    flush()

    # 同梱フォント (BIZ UD) を使う場合のみサブセット WOFF2 を埋め込む
    css = font_embed.font_face_css(text_els)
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


def _intersects_export(bbox: Rect, export: Rect) -> bool:
    # 幅または高さが 0 の要素 (水平・垂直の罫線、点) は閉区間で判定する。`Rect.intersects` は
    # 半開区間なので、書き出し領域の辺にちょうど乗る罫線を「交差しない」と見なして落として
    # しまう。図の外枠の下辺は図の最下端と同じ座標にあるのが普通で、切り出すと枠が開く。
    if bbox.w == 0 or bbox.h == 0:
        return (
            export.x <= bbox.x1
            and bbox.x <= export.x1
            and export.y <= bbox.y1
            and bbox.y <= export.y1
        )
    return bbox.intersects(export)


def _center(box: Rect) -> Tuple[float, float]:
    """箱の中心。向きのある文字を回す中心と、採色する画像を選ぶ点に使う。"""
    return box.x + box.w / 2, box.y + box.h / 2


def _backed_text_svg(el: TextElement, sampler, color_fn: _ColorFn, report) -> str:
    """画像の上に描く文字か、四角を付けた文字。色の決め方は `backed_colors`。"""
    colors, text_color = _backed_colors(el, sampler, color_fn)
    if not has_cover_box(el):
        return _text_to_svg(el, sanitize_color, fill=text_color, edited=True)
    if colors.fallback and report is not None:
        report.cover_fallback += 1
    return _cover_svg(el, colors, text_color)


def _backed_colors(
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

    色は `_cover_sampler` が**書き出しに乗る画像**から採った値なので、ここで
    `color_fn` を通さない (通すと灰色をもう一度灰色化することになり、周囲とずれる)。
    `<g>` で包むのは `_with_data_el` が 1 要素 1 開きタグを前提にするためである。
    複数行で描くときは、矩形を描く行の範囲と元の bbox の和へ広げる (行が bbox の外へ
    出ると、そこにある元の字面が透けるため)。
    """
    box = _cover_box(el)
    rect = (
        "<rect "
        + _attr("x", _fmt(box.x))
        + " "
        + _attr("y", _fmt(box.y))
        + " "
        + _attr("width", _fmt(box.w))
        + " "
        + _attr("height", _fmt(box.h))
        + " "
        + _attr("fill", sanitize_color(colors.background))
        + "/>"
    )
    text = (
        _text_to_svg(el, sanitize_color, fill=text_color, edited=el.invisible or None)
        if el.text
        else ""
    )
    return "<g>" + rect + text + "</g>"


def _cover_box(el: TextElement) -> Rect:
    """上書き矩形の箱。元の bbox を、複数行で描くときは行の範囲との和へ広げる。"""
    box = el.bbox
    lines, size = element_layout(el) if el.text else ([], draw_size(el))
    if len(lines) > 1 or (lines and el.reflow):
        if el.rotation:
            # 向きのある文字は回転前の箱で行の範囲を測り、表示の向きへ回して元の bbox と合わせる。
            local = _local_copy(el)
            top, bottom = _lines_ink_span(local, len(lines), size)
            span = Rect.from_xyxy(local.bbox.x, top, local.bbox.x1, bottom)
            span = _turn_box(span, el.rotation, *_center(el.bbox))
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


def _cover_sampler(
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
            decoded[key] = cover.decode_image(*image_fn(data, ext))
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
            r = img.rect
            if r.x <= cx <= r.x1 and r.y <= cy <= r.y1:
                decoded_img = image_for(img.id, img.img_bytes, img.ext)
                return cover.sample_colors(decoded_img, r, el.bbox, img.orient)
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
    return isinstance(el, RectElement) or path_contains(el.d, x, y)


# 書き出しで 1 本の <path> へまとめる塗り矩形の並びの条件。狙いは 1 セルを 1 矩形で描いた QR で、
# 最小 (21×21 セル) でも黒セルが数百個あり、セルは数 pt 以下。帯・棒グラフの棒・表の罫線 (短い
# 細い矩形の連結) は、辺が 5pt を超えるか 16 個に届かないので個別の図形のまま残り、Illustrator や
# Office で 1 本ずつ動かせる。条件は形の判定ではないので、同じ条件を満たす点線・網点もまとまる
# (見た目は変わらず、個別に動かせなくなるだけ)。逆に、横に続くセルを 1 本の矩形にまとめて描いた
# QR や、セルが 5pt を超える大きな QR は対象外で、継ぎ目が残る。
MERGE_MIN_RUN = 16
MERGE_MAX_CELL = 5.0

# 半透明の塗り (#rgba / #rrggbbaa) はまとめない。重なった矩形を 1 本のパスにすると重なり部分の
# 塗りが 1 回分になり、見た目の濃さが変わる。`pdf_engine` は PDF の塗りの不透明度を読まず常に
# 6 桁 hex を作るので、ここで弾かれるのは RPC 経由で入った色だけである。
_TRANSLUCENT_HEX = re.compile(r"^#(?:[0-9a-fA-F]{4}|[0-9a-fA-F]{8})$")


def _mergeable_fill(el) -> Optional[str]:
    """書き出しで隣の矩形と 1 本の ``<path>`` へまとめてよい塗り矩形なら、その塗り色を返す。

    1 セルずつ別の塗りで描かれた QR コードは、セルごとの ``<rect>`` だとブラウザ・Office が
    図形ごとにアンチエイリアスを掛け、隣り合うセルの境目が白く透ける。1 本のパスの内部では
    境目が輪郭にならないので透けない。対象は線なし・不透明な塗りで、幅・高さが 0 以上
    ``MERGE_MAX_CELL`` 以下の ``RectElement`` だけ。
    """
    if not isinstance(el, RectElement) or el.stroke not in (None, "none"):
        return None
    # 負の幅・高さは <rect> なら描かれないが、<path> にすると逆向きのサブパスとして描かれ、
    # nonzero で重なる矩形に穴を開ける。
    if not (0 <= el.rect.w <= MERGE_MAX_CELL and 0 <= el.rect.h <= MERGE_MAX_CELL):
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
        f"M{_fmt(r.rect.x)},{_fmt(r.rect.y)}H{_fmt(r.rect.x1)}V{_fmt(r.rect.y1)}H{_fmt(r.rect.x)}Z"
        for r in run
    )
    return (
        "<path "
        + _attr("d", d)
        + " "
        + _paint("fill", run[0].fill, color_fn)
        + " "
        + _paint("stroke", None, color_fn)
        + "/>"
    )


def _element_to_svg(
    el, color_fn: _ColorFn = sanitize_color, image_fn: _ImageFn = _identity_image
) -> str:
    if isinstance(el, TextElement):
        return _text_to_svg(el, color_fn)
    if isinstance(el, LineElement):
        return (
            "<line "
            + _attr("x1", _fmt(el.x0))
            + " "
            + _attr("y1", _fmt(el.y0))
            + " "
            + _attr("x2", _fmt(el.x1))
            + " "
            + _attr("y2", _fmt(el.y1))
            + " "
            + _attr("stroke", color_fn(el.color))
            + " "
            + _attr("stroke-width", _fmt(el.width))
            + "/>"
        )
    if isinstance(el, RectElement):
        return (
            "<rect "
            + _attr("x", _fmt(el.rect.x))
            + " "
            + _attr("y", _fmt(el.rect.y))
            + " "
            + _attr("width", _fmt(el.rect.w))
            + " "
            + _attr("height", _fmt(el.rect.h))
            + " "
            + _paint("fill", el.fill, color_fn)
            + " "
            + _paint("stroke", el.stroke, color_fn)
            + " "
            + _attr("stroke-width", _fmt(el.stroke_width))
            + "/>"
        )
    if isinstance(el, PathElement):
        return (
            "<path "
            + _attr("d", el.d)
            + " "
            + _paint("fill", el.fill, color_fn)
            + " "
            + _paint("stroke", el.stroke, color_fn)
            + " "
            + _attr("stroke-width", _fmt(el.stroke_width))
            + "/>"
        )
    if isinstance(el, ImageElement):
        data, ext = image_fn(el.img_bytes, el.ext)
        clip_id = _image_clip_id(el.clip_d) if el.clip_d else None
        if el.orient != UPRIGHT_ORIENT:
            return _oriented_image_tag(el, data, ext, clip_id)
        return _image_tag(el.rect, data, ext, clip_id, stretched=el.stretched)
    return ""


def _attr(name: str, value) -> str:
    """SVG 属性 1 個を ``name="value"`` の形で直列化する。

    **SVG 属性はこの関数経由でのみ書く**。f-string で属性を直接組む箇所を残すと、
    そこが次の注入点になる (色だけがエスケープ漏れしていた実績がそれ)。列挙ではなく
    構造で守るという反転で、漏れは「この関数を使っていない箇所」として機械検出できる
    (``test/test_export_escaping.py``)。

    出力バイトの不変則: ``quoteattr`` は ``"`` を含まない値へ ``"..."`` を付けるだけ
    なので、``_attr`` 導入前の出力と 1 バイトも変わらない。
    """
    return f"{name}={quoteattr(str(value))}"


def _paint(attr: str, color, color_fn: _ColorFn = sanitize_color) -> str:
    """塗り/線の色属性。**出口側の関門**で、入口 (``_rpc_addBorder``) を迂回して
    モデルへ直接不正な色を入れられても、ここで ``ValueError`` になる。
    ``color_fn`` はグレー化のための差し替え点で、``to_gray_color`` も内部で
    ``sanitize_color`` を通すので関門は緩まない。"""
    return _attr(attr, color_fn(color)) if color else _attr(attr, "none")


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
    ずれる)。``rotation == 0`` は従来の出力を 1 バイトも変えない (単位の transform も付けない)。

    横に伸ばした文字 (``stretch_x != 1``) は、回転前の箱を狭めて組み (`unstretch`)、回転の内側で
    横だけ引き伸ばす。属性を 2 つ書くと XML として壊れるので、transform は 1 つにまとめる。
    """
    if el.rotation == 0 and el.stretch_x == 1.0:
        return _text_body_svg(
            el, color_fn, fill=fill, transparent=transparent, edited=edited
        )
    is_edited = edited if edited is not None else is_drawn_edited(el)
    local, (cx, cy) = _unrotate(el, is_edited)
    moves = []
    if el.rotation:
        moves.append(f"rotate({el.rotation} {_fmt(cx)} {_fmt(cy)})")
    if el.stretch_x != 1.0:
        local, x0 = _unstretch(local, is_edited)
        # 先に丸めた比から平行移動を出す (別々に丸めると、x の大きい所で左端がずれる)
        k = round(el.stretch_x, 6)
        moves.append(f"matrix({k:g} 0 0 1 {_fmt(x0 * (1 - k))} 0)")
    svg = _text_body_svg(
        local, color_fn, fill=fill, transparent=transparent, edited=is_edited
    )
    return "<text " + _attr("transform", " ".join(moves)) + " " + svg[len("<text ") :]


def _unrotate(
    el: TextElement, is_edited: bool
) -> Tuple[TextElement, Tuple[float, float]]:
    """「回転前の箱」を持つ向き 0 の写しと、回す中心。向きの無い文字はそのまま返す。"""
    if is_edited:
        pivot = _center(el.bbox)
        return (_local_copy(el) if el.rotation else el), pivot
    pivot = (el.origin_x, el.origin_y)
    if not el.rotation:
        return el, pivot
    back = _turn_box(el.bbox, -el.rotation % 360, *pivot)
    return replace(el, bbox=back, rotation=0), pivot


def _unstretch(local: TextElement, is_edited: bool) -> Tuple[TextElement, float]:
    """横に伸ばす前の箱を持つ `stretch_x = 1` の写しと、伸ばすときに動かさない x。

    動かさない x は、置換後は箱の左端、未編集は描き始めの `origin_x`。
    """
    b, k = local.bbox, local.stretch_x
    x0 = b.x if is_edited else local.origin_x
    box = Rect(x0 + (b.x - x0) / k, b.y, b.w / k, b.h)
    return replace(local, bbox=box, stretch_x=1.0), x0


def _local_copy(el: TextElement) -> TextElement:
    """bbox を「回転前の箱」(`local_box`、bbox の中心で入れ替え) に差し替え、向きを 0 にした
    写し。置換後の文字の組み方に使う。"""
    return replace(el, bbox=local_box(el.bbox, el.rotation), rotation=0)


def _turn_box(box: Rect, rotation: int, cx: float, cy: float) -> Rect:
    """`box` を (cx, cy) を中心に `rotation` (90/180/270) だけ回した、軸に揃った箱。"""
    turn = CLOCKWISE_TURNS[rotation]
    pts = [turn(x - cx, y - cy) for x in (box.x, box.x1) for y in (box.y, box.y1)]
    xs = [cx + p[0] for p in pts]
    ys = [cy + p[1] for p in pts]
    return Rect.from_xyxy(min(xs), min(ys), max(xs), max(ys))


def _text_body_svg(
    el: TextElement,
    color_fn: _ColorFn = sanitize_color,
    *,
    fill: Optional[str] = None,
    transparent: bool = False,
    edited: Optional[bool] = None,
) -> str:
    # 代替フォントでも崩れないよう和文補完 + 汎用名のフォールバックチェーンを付与
    family = fonts.fallback_css(draw_family(el), el.text)
    w = draw_weight(el)
    weight = f" {_attr('font-weight', w)}" if w != 400 else ""
    style = ' font-style="italic"' if el.italic else ""
    # 元 PDF 上のグリフ箱の幅 (bbox.w) に収め、代替フォントの字幅差があっても元の
    # 水平位置 (中央/左/右の揃え) を維持する。置換で箱に収まるほど短くなった場合は
    # 後段の各枝が stretch を外す (引き伸ばしは超過の恐れがあるときだけ)。
    stretch = ""
    if el.bbox.w > 0:
        stretch = (
            f" {_attr('textLength', _fmt(el.bbox.w))}"
            f" {_attr('lengthAdjust', 'spacingAndGlyphs')}"
        )
    opacity = " " + _attr("fill-opacity", 0) if transparent else ""
    is_edited = edited if edited is not None else is_drawn_edited(el)
    # 折返し連結の置換は元の行数へ収めるため字を小さくすることがある (行間は元のまま)。
    lines, size = element_layout(el) if is_edited else ([], draw_size(el))
    if len(lines) > 1:
        # 複数行は別の組み方。1 行 (k = 1) は下の各枝で従来の出力をそのまま出す。
        head = (
            _attr("font-family", family)
            + " "
            + _attr("font-size", _fmt(size))
            + " "
            + _attr("fill", color_fn(fill if fill is not None else el.color))
            + f"{opacity}{weight}{style}"
        )
        return _multiline_svg(el, lines, size, head)
    if not is_edited:
        # 未編集: 元 PDF のベースライン原点に置く (従来出力と完全一致)。
        x, y, base = el.origin_x, el.origin_y, ""
        punct = _fullwidth_punct_anchor(el.text) if el.bbox.w > 0 else None
        if punct is not None:
            # 全角約物は字面が枠の半分しかない。textLength で全角幅へ引き伸ばすとグリフ
            # そのものが倍幅になって潰れるため、幅合わせをやめて字面の寄せだけ復元する。
            stretch = ""
            if punct == "end":
                x, base = el.bbox.x1, ' text-anchor="end"'
            elif punct == "middle":
                x, base = el.bbox.x + el.bbox.w / 2, ' text-anchor="middle"'
    elif el.wrap_align is not None:
        # 折返し畳み込み置換: 縦は下揃え (`_line_ys`。幅を引き直した文字は元の行の中央)、
        # 横は元の折返し行の揃え (`wrap_align`) を text-anchor で踏襲する。全幅への
        # 引き伸ばしはせず、合成領域の幅を超える恐れがあるときだけ textLength で圧縮する。
        y, base = _line_ys(el, 1)[0][0], ""
        if el.wrap_align == "center":
            x, base = el.bbox.x + el.bbox.w / 2, ' text-anchor="middle"'
        elif el.wrap_align == "right":
            x, base = el.bbox.x1, ' text-anchor="end"'
        else:
            x = el.bbox.x
        if not fonts.is_width_overflow(el.text, size, el.bbox.w):
            stretch = ""
    else:
        # 置換後 (単独行): 垂直は箱の縦中央へ `dominant-baseline="central"` で据える。
        # フォント置換でアセントが変わっても縦中央が保たれ、ベースライン据えで起きる
        # 「上詰まり」を防ぐ。水平は折返し枝と同じ超過判定で二分する — 元グリフ箱の幅を
        # 超える恐れがあるときだけ左端 + textLength で全幅圧縮し、収まる場合は textLength
        # を外して箱中央へ据える (spacingAndGlyphs はグリフ自体を水平拡大するため、短い
        # 置換語を元の広い幅へ引き伸ばすと「横太り」に見える。中央据えは元テキストの
        # 視覚中心を保ち、セルの真の揃えが不明でもずれを幅差の半分に抑える)。
        y = el.bbox.y + el.bbox.h / 2
        if fonts.is_width_overflow(el.text, draw_size(el), el.bbox.w):
            x = el.bbox.x
            base = ' dominant-baseline="central"'
        else:
            stretch = ""
            x = el.bbox.x + el.bbox.w / 2
            base = ' dominant-baseline="central" text-anchor="middle"'
    return (
        "<text "
        + _attr("x", _fmt(x))
        + " "
        + _attr("y", _fmt(y))
        + f"{base} "
        + _attr("font-family", family)
        + " "
        + _attr("font-size", _fmt(size))
        + " "
        + _attr("fill", color_fn(fill if fill is not None else el.color))
        + f"{opacity}{weight}{style}{stretch}>"
        + escape(sanitize_text(el.text))
        + "</text>"
    )


# 行の字面の縦の広がり (font_size に対する比)。上端 = ベースライン - 1.0 倍、下端 =
# ベースライン + 0.25 倍とみなす。背景矩形を描く行の範囲まで広げるときの概算。
_INK_ASCENT = 1.0
_INK_DESCENT = 0.25


def _line_ys(el: TextElement, k: int) -> Tuple[List[float], bool]:
    """k 行の各行の y と、y が縦中央 (`dominant-baseline="central"`) か。

    折返し連結はベースラインで並べる。元の行数 n 以下なら下揃え、超えたら上揃え:

        k <= n (n = 3, k = 2)        k > n (n = 2, k = 3)
        ----------------------       ----------------------
        y0 = origin_y - p            y0 = wrap_first_baseline
        y1 = origin_y                y1 = y0 + p
                                     y2 = y0 + 2p

    幅を引き直した文字 (`reflow`) の k <= n は、1 行目と最終行のベースラインの真ん中を中心に並べる
    (k = n なら元の位置と同じ)。
    p は記録した `line_pitch` (手で大きさを固定したらその比で伸縮した `draw_pitch`)。行情報の
    無い要素 (記録より前に置換したもの) は下揃えにし、行間は描く大きさ × `LINE_PITCH_RATIO`
    にする。1 行の語は 1 行目を今の位置 (bbox の縦中央) に置いて下へ、上書きは行の固まり (高さ k 行分) を bbox の縦中央に置く。
    """
    pitch = draw_size(el) * LINE_PITCH_RATIO
    if el.wrap_align is not None:
        pitch = draw_pitch(el) or pitch
        n, first = el.wrap_line_count, el.wrap_first_baseline
        if n is not None and first is not None and k > n:
            return [first + i * pitch for i in range(k)], False
        if el.reflow and first is not None:
            mid = (first + el.origin_y) / 2
            return [mid + (i - (k - 1) / 2) * pitch for i in range(k)], False
        return [el.origin_y - (k - 1 - i) * pitch for i in range(k)], False
    cy = el.bbox.y + el.bbox.h / 2
    if el.manual_cover:
        cy -= (k - 1) * pitch / 2
    return [cy + i * pitch for i in range(k)], True


def _lines_ink_span(el: TextElement, k: int, fs: float) -> Tuple[float, float]:
    """k 行を字の大きさ `fs` で描いたときの字面の上端と下端 (y)。"""
    ys, central = _line_ys(el, k)
    if central:
        # 縦中央は字面の上端と下端の真ん中とみなす。
        half = fs * (_INK_ASCENT + _INK_DESCENT) / 2
        return ys[0] - half, ys[-1] + half
    return ys[0] - fs * _INK_ASCENT, ys[-1] + fs * _INK_DESCENT


def _multiline_svg(el: TextElement, lines: List[str], size: float, head: str) -> str:
    """複数行の置換語を 1 つの `<text>` の中の行ごとの `<tspan>` で描く。

    y は行ごとの絶対値で書く (`dy` の積み上げはビューアで誤差が出やすい)。横は折返し連結
    なら元の行揃え、それ以外は中央。幅を超える恐れのある行だけ `textLength` で圧縮する。
    `size` は描く字の大きさ、`head` は `<text>` の書体・大きさ・色の属性列。
    """
    ys, central = _line_ys(el, len(lines))
    base = ' dominant-baseline="central"' if central else ""
    # SVG 1.1 のビューアは dominant-baseline を <tspan> へ継承しないので、各行にも付ける。
    span_base = base
    if el.wrap_align == "left":
        x = el.bbox.x
    elif el.wrap_align == "right":
        x, base = el.bbox.x1, base + ' text-anchor="end"'
    else:
        x, base = el.bbox.x + el.bbox.w / 2, base + ' text-anchor="middle"'
    spans = []
    for line, y in zip(lines, ys):
        stretch = ""
        if fonts.is_width_overflow(line, size, el.bbox.w):
            stretch = (
                f" {_attr('textLength', _fmt(el.bbox.w))}"
                f" {_attr('lengthAdjust', 'spacingAndGlyphs')}"
            )
        spans.append(
            f"<tspan {_attr('x', _fmt(x))} {_attr('y', _fmt(y))}{span_base}{stretch}>"
            + escape(sanitize_text(line))
            + "</tspan>"
        )
    return (
        f"<text {_attr('x', _fmt(x))} {_attr('y', _fmt(ys[0]))}{base} {head}>"
        + "".join(spans)
        + "</text>"
    )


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
    matrix = "matrix(" + " ".join(_fmt(v) for v in (a, b, c, d, e, f)) + ")"
    tag = _image_tag(
        image_local_rect(el), data, ext, transform=matrix, stretched=el.stretched
    )
    if not clip_id:
        return tag
    return "<g " + _attr("clip-path", "url(#" + clip_id + ")") + ">" + tag + "</g>"


def _image_tag(
    rect: Rect,
    data: bytes,
    ext: str,
    clip_id: Optional[str] = None,
    transform: Optional[str] = None,
    *,
    stretched: bool = False,
) -> str:
    b64 = base64.b64encode(data).decode("ascii")
    href = f"data:{_mime(ext)};base64,{b64}"
    clip = " " + _attr("clip-path", "url(#" + clip_id + ")") if clip_id else ""
    turn = " " + _attr("transform", transform) if transform else ""
    # 既定では画素の縦横比を保って余白が出るので、比を変えた画像だけ箱いっぱいに描かせる
    fill = " " + _attr("preserveAspectRatio", "none") if stretched else ""
    return (
        "<image "
        + _attr("x", _fmt(rect.x))
        + " "
        + _attr("y", _fmt(rect.y))
        + " "
        + _attr("width", _fmt(rect.w))
        + " "
        + _attr("height", _fmt(rect.h))
        + " "
        + _attr("xlink:href", href)
        + fill
        + clip
        + turn
        + "/>"
    )


# PDF 書き出し (`pdf_layout.py`) が SVG と同じ置き方をするための公開名。原稿が `_` 付きの名前で
# 指しているので、関数そのものは改名せず別名を足す。
with_margin = _with_margin
intersects_export = _intersects_export
cover_box = _cover_box
backed_colors = _backed_colors
cover_sampler = _cover_sampler
mergeable_fill = _mergeable_fill
fullwidth_punct_anchor = _fullwidth_punct_anchor
local_copy = _local_copy
unrotate = _unrotate
unstretch = _unstretch
turn_box = _turn_box
line_ys = _line_ys
identity_image = _identity_image
