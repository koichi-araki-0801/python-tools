# =============================================================================
# test_pdftosvg_rotation_e2e.py — 向きのある文字の表示・置換・上書き・移動の通し E2E
# =============================================================================
# 合成 PDF は 2 ページ: 1 ページ目が `/Rotate 90` のページ (文字は逆に回して横書きに見える)、
# 2 ページ目が回転なしのページに縦の軸ラベル (rotation 270) を置いたもの。
# サーバとブラウザは `test_pdftosvg_app_flow_e2e.py` のフィクスチャを共有する。
import math
import re

import pytest
from playwright.sync_api import expect

from . import test_pdftosvg_app_flow_e2e as _app_flow
from .rotation_pdfs import (
    PAGE_H,
    PAGE_W,
    VERTICAL_LABEL,
    VISIBLE_TEXT,
    build_rotated_and_label_pdf,
)
from .test_pdftosvg_app_flow_e2e import TOKEN, reset_session

# e2e_page / e2e_server はフィクスチャとして名前で引かれる。import で持ち込むと ruff が
# 未使用の import・引数での再定義と見て、--fix が消してしまうので、代入でこのモジュールへ
# 登録して共有する。
e2e_server = _app_flow.e2e_server
e2e_page = _app_flow.e2e_page

pytestmark = [pytest.mark.browser, pytest.mark.e2e]

_LABEL_PAGE_G = 1  # 縦の軸ラベルを置いた 2 ページ目 (通し番号は 0 始まり)
# 縦の軸ラベルの bbox (87.1, 444.6)-(103.6, 500) を少し広げて囲む範囲 (ページ座標)
_LABEL_PICK_RECT = (80, 435, 110, 505)
_MOVE_DX_PT = 20
_MARKER_TOL_PT = 2
_ROTATE_RE = re.compile(r"^rotate\((-?[\d.]+) (-?[\d.]+) (-?[\d.]+)\)$")


@pytest.fixture(scope="module")
def rotation_pdf(tmp_path_factory):
    return build_rotated_and_label_pdf(
        tmp_path_factory.mktemp("rotation") / "rotation.pdf"
    )


def _goto_step2(page, pdf_path):
    page.goto(f"/?token={TOKEN}")
    reset_session(page)
    with page.expect_file_chooser() as fc_info:
        page.click("#btn-pick")
    fc_info.value.set_files(str(pdf_path))
    expect(page.locator("#filelist-count")).to_contain_text(
        "1 ファイル", timeout=30_000
    )
    page.click("#btn-next")
    expect(page.locator('[data-screen="2"]')).to_have_class(re.compile("on"))


def _jump_to_label_page(page, step, stage, text=VERTICAL_LABEL):
    """手順 `step` のページ指定で 2 ページ目へ飛び、`stage` に `text` が描かれるまで待つ
    (レールの絞り込みに左右されない。手順 3 へ進むと 1 ページ目へ戻るので手順ごとに飛ぶ)。"""
    page.fill(f"#pgnav-{step} .pj-num", str(_LABEL_PAGE_G + 1))
    page.click(f"#pgnav-{step} .pj-go")
    expect(page.locator(f"{stage} svg [data-el]", has_text=text)).to_have_count(1)


def _page_to_client(page, x, y):
    """ページ座標 (pt) → 画面座標 (px)。手順 3 のページ SVG の実寸から換算する。"""
    box = page.locator("#trim-stage svg").bounding_box()
    return box["x"] + x * box["width"] / PAGE_W, box["y"] + y * box["height"] / PAGE_H


def _drag(page, x0, y0, x1, y1):
    page.mouse.move(*_page_to_client(page, x0, y0))
    page.mouse.down()
    page.mouse.move(*_page_to_client(page, x1, y1), steps=5)
    page.mouse.up()


def _rotate_of(transform):
    m = _ROTATE_RE.match(transform or "")
    assert m, transform
    return float(m.group(1)), float(m.group(2)), float(m.group(3))


def _turned_top_left(box, angle, cx, cy):
    """`box` (x, y, w, h) を SVG の `rotate(angle cx cy)` で回した四隅を囲む箱の左上。

    SVG の rotate は y 下向きの座標で時計回りなので、差 (dx, dy) は
    (dx cos - dy sin, dx sin + dy cos) へ写る (SVG 仕様の行列)。
    """
    x, y, w, h = box
    rad = math.radians(angle)
    cos, sin = math.cos(rad), math.sin(rad)
    xs, ys = [], []
    for px in (x, x + w):
        for py in (y, y + h):
            dx, dy = px - cx, py - cy
            xs.append(cx + dx * cos - dy * sin)
            ys.append(cy + dx * sin + dy * cos)
    return min(xs), min(ys)


_LABEL_AND_MARKER_JS = """() => {
    const svgEl = document.querySelector("#doc-master svg");
    const t = Array.from(svgEl.querySelectorAll("[data-el]"))
        .find((e) => e.textContent.indexOf("縦軸") >= 0);
    const b = t.getBBox();
    const c = svgEl.querySelector("[data-editor-marks] circle");
    return { box: [b.x, b.y, b.width, b.height], transform: t.getAttribute("transform"),
             cx: +c.getAttribute("cx"), cy: +c.getAttribute("cy") };
}"""


def test_rotated_page_text_not_squeezed(e2e_page, rotation_pdf):
    """回転ページの文字は横長の箱に描かれる (縦長の bbox に押し込まれて細く潰れない)。"""
    page = e2e_page
    _goto_step2(page, rotation_pdf)
    target = page.locator("#doc-master svg [data-el]", has_text=VISIBLE_TEXT)
    expect(target).to_have_count(1)
    rect = target.evaluate(
        "(t) => { const r = t.getBoundingClientRect(); return [r.width, r.height]; }"
    )
    assert rect[0] > rect[1]


def test_vertical_label_replace_and_cover(e2e_page, rotation_pdf):
    """縦の軸ラベルへの辞書置換と、その上に置いた上書きが同じ向きで描かれ、変更一覧の番号
    マーカーは表示上のラベルの左上に付く。"""
    page = e2e_page
    _goto_step2(page, rotation_pdf)
    _jump_to_label_page(page, 2, "#doc-master")
    page.click('[data-tab="dict"]')
    page.fill("#dict-src", VERTICAL_LABEL)
    page.fill("#dict-tgt", "縦軸")
    page.click("#dict-add")
    page.click("#btn-reapply")
    label = page.locator("#doc-master svg [data-el]", has_text="縦軸")
    expect(label).to_have_count(1, timeout=15_000)
    angle, _, _ = _rotate_of(label.get_attribute("transform"))

    page.click('[data-tab="confirm"]')
    expect(page.locator("#confirm-dyn .change-row")).to_have_count(1)
    expect(page.locator("#doc-master svg [data-editor-marks] circle")).to_have_count(1)
    # 期待値は実装 (画面上の外接矩形をユーザー座標へ写し戻す) と別の道筋で出す: 回す前の箱
    # (getBBox) を `<text>` の rotate 属性どおりに回し、四隅を囲む箱の左上を Python で求める。
    pos = page.evaluate(_LABEL_AND_MARKER_JS)
    x, y = _turned_top_left(pos["box"], *_rotate_of(pos["transform"]))
    assert abs(pos["cx"] - x) <= _MARKER_TOL_PT, pos
    assert abs(pos["cy"] - y) <= _MARKER_TOL_PT, pos

    # getScreenCTM が null を返す環境でもマーカーは描かれ、回す前の箱 (getBBox) の左上に付く。
    # 今のマーカーを消してから描き直させる。差し替えは確かめた直後に元へ戻し、この後の
    # 手順 3 の操作 (上書き・ドラッグ) へ持ち越さない。
    page.evaluate("""() => {
        window.__origGetScreenCTM = SVGSVGElement.prototype.getScreenCTM;
        SVGSVGElement.prototype.getScreenCTM = () => null;
        document.querySelector("#doc-master svg [data-editor-marks]").remove();
    }""")
    _jump_to_label_page(page, 2, "#doc-master", "縦軸")
    expect(page.locator("#doc-master svg [data-editor-marks] circle")).to_have_count(1)
    pos = page.evaluate(_LABEL_AND_MARKER_JS)
    page.evaluate(
        "() => { SVGSVGElement.prototype.getScreenCTM = window.__origGetScreenCTM; }"
    )
    assert abs(pos["cx"] - pos["box"][0]) <= _MARKER_TOL_PT, pos
    assert abs(pos["cy"] - pos["box"][1]) <= _MARKER_TOL_PT, pos

    page.click("#btn-next")
    expect(page.locator('[data-screen="3"]')).to_have_class(re.compile("on"))
    _jump_to_label_page(page, 3, "#trim-stage", "縦軸")
    page.click('[data-tool="cover"]')
    page.fill("#cover-text", "上書き語")
    _drag(page, *_LABEL_PICK_RECT)
    cover = page.locator("#trim-stage svg g[data-el] text", has_text="上書き語")
    expect(cover).to_have_count(1)
    cover_angle, _, _ = _rotate_of(cover.get_attribute("transform"))
    assert cover_angle == angle


def test_move_rotated_text(e2e_page, rotation_pdf):
    """移動ツールで縦の軸ラベルを右へ動かすと、サーバが描き直した `<text>` の rotate の中心が
    新しい origin (未編集の文字では x / y 属性) と一致する。"""
    page = e2e_page
    _goto_step2(page, rotation_pdf)
    page.click("#btn-next")
    expect(page.locator('[data-screen="3"]')).to_have_class(re.compile("on"))
    _jump_to_label_page(page, 3, "#trim-stage")
    label = page.locator("#trim-stage svg [data-el]", has_text=VERTICAL_LABEL)
    expect(label).to_have_count(1)
    el_id = label.get_attribute("data-el")
    _, cx0, cy0 = _rotate_of(label.get_attribute("transform"))

    page.click('[data-tool="move"]')
    _drag(page, *_LABEL_PICK_RECT)
    expect(page.locator("#trim-stage .move-box")).to_have_count(1)
    ob = page.locator("#trim-stage .move-box").bounding_box()
    sx = page.locator("#trim-stage svg").bounding_box()["width"] / PAGE_W
    mx, my = ob["x"] + ob["width"] / 2, ob["y"] + ob["height"] / 2
    page.mouse.move(mx, my)
    page.mouse.down()
    page.mouse.move(mx + _MOVE_DX_PT * sx, my, steps=5)
    page.mouse.up()

    # プレビューは translate(...) を前に足す。描き直されて rotate だけに戻り、中心が動くまで待つ
    page.wait_for_function(
        """([id, old]) => {
            const t = document.querySelector('#trim-stage svg [data-el="' + id + '"]');
            const tr = t && t.getAttribute("transform");
            const m = tr && /^rotate\\(\\S+ (\\S+) \\S+\\)$/.exec(tr);
            return !!m && Math.abs(+m[1] - old) > 1;
        }""",
        arg=[el_id, cx0],
        timeout=10_000,
    )
    moved = page.locator(f'#trim-stage svg [data-el="{el_id}"]')
    _, cx1, cy1 = _rotate_of(moved.get_attribute("transform"))
    assert abs(cx1 - (cx0 + _MOVE_DX_PT)) < 1
    assert abs(cy1 - cy0) < 1
    assert cx1 == pytest.approx(float(moved.get_attribute("x")), abs=0.01)
    assert cy1 == pytest.approx(float(moved.get_attribute("y")), abs=0.01)
