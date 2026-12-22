"""画面の部品 (`geometry.js`・`move.js`・`rail.js`・`rect-overlay.js`) を、実ブラウザ (Edge) で
確かめる。画面の状態 (`state.js`) は `test_js_state.py`。"""

import pytest

from .test_rpc_move import SCALE_LIMIT_CASES

pytestmark = pytest.mark.browser


@pytest.fixture(scope="module")
def page(edge_page):
    """`geo`・`move`・`rail` の名前で部品を呼べるようにしたページ。"""
    edge_page.evaluate("""async () => {
      window.geo = await import('/geometry.js');
      window.move = await import('/move.js');
      window.rail = await import('/rail.js');
    }""")
    return edge_page


def _rect(x, y, w, h):
    return {"x": x, "y": y, "w": w, "h": h}


# ── geometry.js: ページの指定と座標 ──


@pytest.mark.parametrize(
    "spec, last, pages",
    [
        ("1-5, 8", 100, [1, 2, 3, 4, 5, 8]),
        ("5-3", 100, [3, 4, 5]),
        ("1, 1, 2-3, 3", 100, [1, 2, 3]),
        ("0-3", 2, [1, 2]),
        ("8-12", 10, [8, 9, 10]),
        ("", 10, []),
        (" , abc, 2", 10, [2]),
        (None, 10, []),
    ],
)
def test_parse_spec(page, spec, last, pages):
    assert page.evaluate("([s, n]) => geo.parseSpec(s, n)", [spec, last]) == pages


@pytest.mark.parametrize(
    "client, want", [((100, 50), (0, 0)), ((200, 250), (200, 400))]
)
def test_client_to_page_follows_the_view_box(page, client, want):
    """画面で 200x400 に縮めて表示した、400x800 のページ。"""
    got = page.evaluate(
        """([x, y]) => geo.clientToPage({
          getBoundingClientRect: () => ({ left: 100, top: 50, width: 200, height: 400 }),
          viewBox: { baseVal: { x: 0, y: 0, width: 400, height: 800 } },
        }, x, y)""",
        client,
    )
    assert got == dict(zip("xy", want))


def test_page_size_of_reads_the_view_box(page):
    assert page.evaluate("""() => {
      const box = document.createElement('div');
      box.innerHTML = '<svg viewBox="0 0 300 200"></svg>';
      return geo.pageSizeOf(box.firstChild);
    }""") == {"w": 300, "h": 200}


@pytest.mark.parametrize(
    "a, b, iou",
    [
        (_rect(0, 0, 100, 100), _rect(0, 0, 100, 100), 1),
        (_rect(0, 0, 10, 10), _rect(100, 100, 10, 10), 0),
        (_rect(0, 0, 100, 100), _rect(10, 0, 100, 100), 9000 / 11000),
        (_rect(0, 0, 0, 0), _rect(0, 0, 10, 10), 0),
    ],
    ids=["same", "apart", "partial", "zero_area"],
)
def test_rect_iou(page, a, b, iou):
    got = page.evaluate("([a, b]) => geo.rectIoU(a, b)", [a, b])
    assert got == pytest.approx(iou)


def test_copy_rect_returns_an_independent_copy(page):
    assert page.evaluate("""() => {
      const a = { x: 1, y: 2, w: 3, h: 4 };
      const b = geo.copyRect(a);
      b.x = 99;
      return [a, b];
    }""") == [_rect(1, 2, 3, 4), _rect(99, 2, 3, 4)]


@pytest.mark.parametrize(
    "rect, want",
    [
        (_rect(-10, -10, 40, 40), _rect(0, 0, 30, 30)),
        (_rect(200, 200, 10, 10), _rect(100, 100, 0, 0)),  # 全部がページの外
    ],
)
def test_clamp_to_page(page, rect, want):
    assert page.evaluate("(r) => geo.clampToPage(r, 100, 100)", rect) == want


# ── geometry.js: 角とドラッグで決める四角 ──


@pytest.mark.parametrize(
    "corner, to, want",
    [
        ("se", (40, 50), _rect(10, 10, 30, 40)),
        ("nw", (5, 5), _rect(5, 5, 25, 25)),
        ("se", (0, 0), _rect(0, 0, 10, 10)),  # 反対の角を越えて引いた
        ("se", (10, 10), _rect(10, 10, 4, 4)),  # 反対の角に寄せきった
    ],
)
def test_resize_by_corner_keeps_the_opposite_corner(page, corner, to, want):
    args = [_rect(10, 10, 20, 20), corner, dict(zip("xy", to))]
    assert page.evaluate("([r, c, p]) => geo.resizeByCorner(r, c, p)", args) == want


@pytest.mark.parametrize(
    "start, end, want",
    [
        ((10, 10), (60, 40), _rect(10, 10, 50, 30)),
        ((60, 40), (10, 10), _rect(10, 10, 50, 30)),  # 右下から左上へ
        ((250, 150), (400, 300), _rect(250, 150, 50, 50)),  # ページの外まで
        ((10, 10), (12, 12), None),  # 小さすぎる = 押し間違い
        ((310, 10), (400, 40), None),  # ページの外だけ
    ],
)
def test_rect_from_drag(page, start, end, want):
    points = [dict(zip("xy", p)) for p in (start, end)]
    got = page.evaluate("([a, b]) => geo.rectFromDrag(a, b, {w: 300, h: 200})", points)
    assert got == want


def test_corner_handles_html_has_four_corners(page):
    assert page.evaluate("""() => {
      const box = document.createElement('div');
      box.innerHTML = geo.CORNER_HANDLES_HTML;
      return [...box.querySelectorAll('.h')].map(e => [e.dataset.corner, e.className]);
    }""") == [[c, f"h {c}"] for c in ("nw", "ne", "sw", "se")]


# ── geometry.js: 拡大縮小 ──

_SIZE = {"w": 200, "h": 100}
_FRAME = _rect(20, 10, 40, 20)


def _handle(page, handle, x, y, frame=_FRAME, limit=None):
    return page.evaluate(
        "([f, l, h, p, s]) => geo.scaleFromHandle(f, l, h, p, s)",
        [frame, limit or frame, handle, {"x": x, "y": y}, _SIZE],
    )


@pytest.mark.parametrize(
    "box,origin,want,got",
    [c for c in SCALE_LIMIT_CASES if c[2][0] != c[2][1]],  # 同じ比の丸めは % の欄だけ
)
def test_scale_limit_matches_the_server(page, box, origin, want, got):
    """ページに収める丸めは画面とサーバ (`rpc_edit._clamp_scale`) の両方にある。

    片方だけ変わると、ドラッグ中の見た目と確定後がずれるので、サーバのテストと同じ表を流す。
    """
    r = page.evaluate(
        "([l, ox, oy, sx, sy, s]) => geo.scaleLimit(l, ox, oy, sx, sy, s)",
        [dict(zip("xywh", box)), *origin, *want, _SIZE],
    )
    assert (r["sx"], r["sy"]) == pytest.approx(got)


@pytest.mark.parametrize(
    "handle,p,origin,ratio",
    [
        ("se", (100, 20), (20, 10), (2, 0.5)),
        ("nw", (40, 0), (60, 30), (0.5, 1.5)),
        ("ne", (100, 0), (20, 30), (2, 1.5)),
        ("sw", (0, 50), (60, 10), (1.5, 2)),
        ("e", (100, 99), (20, None), (2, 1)),
        ("w", (0, 0), (60, None), (1.5, 1)),
        ("s", (99, 50), (None, 10), (1, 2)),
        ("n", (0, 0), (None, 30), (1, 1.5)),
    ],
)
def test_handle_scales_its_own_axes_from_the_opposite_side(
    page, handle, p, origin, ratio
):
    """角は縦横を別々に、辺はその向きだけを変える。反対の角・反対の辺は動かない。"""
    r = _handle(page, handle, *p)
    assert (r["sx"], r["sy"]) == pytest.approx(ratio)
    for got, want in zip((r["ox"], r["oy"]), origin):
        assert want is None or got == want


@pytest.mark.parametrize(
    "handle, to, frame, ratio",
    [
        # 反対の辺を越えて引いても、裏返らずに下限の比で止まる
        ("se", (0, 9), _FRAME, (0.1, 0.2)),
        ("e", (0, 9), _FRAME, (0.1, 1)),
        # 高さ 0 の枠 (横線) でも、0 で割らない
        ("se", (100, 50), _rect(20, 10, 40, 0), (2, 1)),
        ("e", (100, 50), _rect(20, 10, 40, 0), (2, 1)),
        ("s", (100, 50), _rect(20, 10, 40, 0), (1, 1)),
    ],
)
def test_handle_limits(page, handle, to, frame, ratio):
    r = _handle(page, handle, *to, frame=frame)
    assert (r["sx"], r["sy"]) == pytest.approx(ratio)


@pytest.mark.parametrize("handle", ["se", "e"])
def test_limit_box_wider_than_the_frame_stops_earlier(page, handle):
    """短い訳語は、描かれた枠より広いモデルの箱がページに届いた所で止まる。"""
    r = _handle(page, handle, 200, 100, limit=_rect(20, 10, 90, 20))
    assert r["sx"] == pytest.approx(2)


# ── move.js: 移動量 ──


@pytest.mark.parametrize(
    "dx, dy, want",
    [
        (5, -5, (5, -5)),
        (1000, 0, (240, 0)),
        (0, 1000, (0, 150)),
        (-1000, 0, (-10, 0)),
        (0, -1000, (0, -20)),
    ],
    ids=["inside", "right", "bottom", "left", "top"],
)
def test_clamp_delta_stops_at_the_page_edge(page, dx, dy, want):
    got = page.evaluate(
        "([b, dx, dy]) => move.clampDelta(b, dx, dy, 300, 200)",
        [_rect(10, 20, 50, 30), dx, dy],
    )
    assert got == {"dx": want[0], "dy": want[1]}


@pytest.mark.parametrize(
    "dx, dy, straight, want",
    [
        (30, -8, False, (30, -8)),
        (30, -8, True, (30, 0)),
        (5, -8, True, (0, -8)),
        (0, 0, True, (0, 0)),
    ],
)
def test_straight_delta_keeps_the_longer_axis(page, dx, dy, straight, want):
    got = page.evaluate("(a) => move.straightDelta(...a)", [dx, dy, straight])
    assert got == {"dx": want[0], "dy": want[1]}


@pytest.mark.parametrize(
    "key, shift, want",
    [
        ("ArrowLeft", False, {"dx": -1, "dy": 0}),
        ("ArrowRight", False, {"dx": 1, "dy": 0}),
        ("ArrowUp", False, {"dx": 0, "dy": -1}),
        ("ArrowDown", False, {"dx": 0, "dy": 1}),
        ("ArrowLeft", True, {"dx": -10, "dy": 0}),
        ("ArrowDown", True, {"dx": 0, "dy": 10}),
        ("a", False, None),
    ],
)
def test_arrow_delta(page, key, shift, want):
    assert page.evaluate("([k, s]) => move.arrowDelta(k, s)", [key, shift]) == want


# ── rail.js: ページ番号の欄 ──


@pytest.mark.parametrize(
    "file, value, index",
    [
        (0, "1", 0),
        (0, "2", 1),
        (1, "1", 2),
        (1, "3", 4),
        (1, "99", 4),  # 範囲の外は端のページ
        (1, "0", 2),
        (1, "-3", 2),
        (1, "abc", 2),  # 数字でなければ最初のページ
        (1, "", 2),
        (0, "1.7", 0),
        (5, "1", -1),  # 無いファイル
    ],
)
def test_resolve_jump(page, file, value, index):
    files = [{"name": "a.pdf", "pages": 2}, {"name": "b.pdf", "pages": 3}]
    got = page.evaluate(
        "([files, start, f, v]) => rail.resolveJump(files, start, f, v)",
        [files, [0, 2], file, value],
    )
    assert got == index


# ── rect-overlay.js: 一覧の応答を待ってから箱を描く ──

_OVERLAY = """async () => {
  const ro = await import('/rect-overlay.js');
  const host = document.createElement('div');
  host.style.cssText = 'position:relative;width:300px;height:200px';
  host.innerHTML = '<svg viewBox="0 0 300 200" width="300" height="200"></svg>';
  document.body.appendChild(host);
  const c = { host, active: true, syncs: 0, replies: [] };  // replies: 一覧の要求ごとの応答
  let sel = null, drag = null;
  const ov = ro.createRectOverlay({
    ui: {
      rpc: () => new Promise((resolve) => { c.replies.push(resolve); }),
      afterEdit: async () => {},
      pageOf: () => ({ fileIndex: 0, pageInFile: 0 }),
      syncDeleteButton() { c.syncs++; },
    },
    boxClass: 't-box', isActive: () => c.active,
    listRpc: 'coverList', listKey: 'covers', updateRpc: 'updateCover',
    getSel: () => sel, setSel: (v) => { sel = v; },
    getDrag: () => drag, setDrag: (v) => { drag = v; },
    onSelect: () => {},
  });
  c.draw = () => ov.draw(host);
  c.ids = () => [...host.querySelectorAll('.t-box')].map(b => b.dataset.elId);
  c.reply = (n, elId) => c.replies[n]({
    covers: [{ elId, rect: { x: 10, y: 10, w: 50, h: 30 }, text: 'a' }] });
  window.ov = c;
}"""


@pytest.fixture
def overlay(page):
    page.evaluate(_OVERLAY)
    yield page
    page.evaluate("ov.host.remove()")


@pytest.mark.parametrize(
    "prepare",
    ["ov.active = false", "ov.host.querySelector('svg').remove()"],
    ids=["other_tool", "no_svg"],
)
def test_draw_without_a_target_only_syncs_the_delete_button(overlay, prepare):
    """描く相手が無いときも、「削除」を押せるかどうかは選択に合わせる。"""
    overlay.evaluate(prepare)
    overlay.evaluate("ov.draw()")
    assert overlay.evaluate("[ov.syncs, ov.replies.length, ov.ids()]") == [1, 0, []]


def test_draw_discards_a_stale_list_that_arrives_after_a_newer_one(overlay):
    """描画が 2 回重なり、先に頼んだ一覧が後から届いても、古い一覧で箱を作り直さない。"""
    overlay.evaluate("() => { ov.first = ov.draw(); ov.second = ov.draw(); }")
    assert overlay.evaluate("ov.replies.length") == 2
    overlay.evaluate("() => { ov.reply(1, 2); return ov.second; }")
    assert overlay.evaluate("ov.ids()") == ["2"]
    overlay.evaluate("() => { ov.reply(0, 1); return ov.first; }")
    assert overlay.evaluate("ov.ids()") == ["2"]
