# =============================================================================
# test_grapheditor_e2e_ops.py — Undo/Redo・保存 bake・インスペクタ操作の E2E
# =============================================================================
# ドラッグ系の不変条件は `test_grapheditor_e2e_drag.py` が担当し、
# 本ファイルは「状態遷移 (履歴)」「保存出力のクリーン性」「インスペクタの実クリック配線」を
# 実ブラウザで固定する。
import os
import re
import threading

import app
import pytest

pytestmark = [pytest.mark.browser, pytest.mark.e2e]

_FIXTURE_PATH = os.path.join(os.path.dirname(__file__), "fixtures", "editor_pie.svg")
with open(_FIXTURE_PATH, "r", encoding="utf-8") as _f:
    SVG = _f.read()


@pytest.fixture(autouse=True)
def _load_fixture(e2e_page):
    page = e2e_page
    page.goto("/ui.html")
    page.wait_for_function("() => !!window.__editor")
    page.evaluate(
        "async (svg) => { await window.__editor.load({ name: 'fixture', id: 1, content: svg }); }",
        SVG,
    )
    page.wait_for_function(
        "() => window.__editor.labels && window.__editor.labels.length >= 2"
    )


def test_undo_redo_round_trips_label_position_and_new_op_discards_redo_branch(e2e_page):
    page = e2e_page
    r = page.evaluate("""
        () => {
            const ed = window.__editor;
            const s = ed.labels.find((l) => l.name === "Alpha");
            ed.selectLabel(s);
            const at = () => ({ x: s.textTx.x, y: s.textTx.y });

            ed.nudge(30, 20);
            ed.nudge(10, 0);
            const afterMoves = at();
            ed.undo();
            const afterUndo1 = at();
            ed.undo();
            const afterUndo2 = at();
            ed.redo();
            const afterRedo = at();
            // 新規操作 (nudge) は redo 分岐を破棄する
            ed.nudge(0, 5);
            const redoLenAfterNewOp = ed.redoStack.length;
            return { afterMoves, afterUndo1, afterUndo2, afterRedo, redoLenAfterNewOp };
        }
    """)

    assert r["afterMoves"] == {"x": 40, "y": 20}
    assert r["afterUndo1"] == {"x": 30, "y": 20}
    assert r["afterUndo2"] == {"x": 0, "y": 0}
    assert r["afterRedo"] == {"x": 30, "y": 20}
    assert r["redoLenAfterNewOp"] == 0


def test_save_bake_burns_in_transform_removes_editor_elements_restores_original_size(
    e2e_page,
):
    page = e2e_page
    out = page.evaluate("""
        () => {
            const ed = window.__editor;
            const s = ed.labels.find((l) => l.name === "Alpha");
            ed.selectLabel(s);
            ed.nudge(30, 20);
            ed.flushNow(); // 選択を移す前に Alpha の DOM 反映を確定 (描画は選択中ラベルのみ)
            // 非表示 leader が bake で除去されることも見る: Beta に leader を付けて非表示化
            const b = ed.labels.find((l) => l.name === "Beta");
            ed.selectLabel(b);
            ed.inspectorAction("leaderAdd");
            ed.inspectorAction("leaderOff");
            ed.flushNow();
            ed.zoom = 2; // 表示ズーム中でも出力は元サイズであること
            ed.applyZoom();
            return ed.bakeSvg();
        }
    """)

    assert out.startswith('<?xml version="1.0" encoding="UTF-8"?>')
    # 編集専用要素・クラスが残らない
    assert "data-editor" not in out
    assert "label-hit" not in out
    # Beta が選択状態のまま bake しても選択マーカー(予約 data-editor-sel)が残らない
    assert "data-editor-sel" not in out
    assert "editor-overlay" not in out
    # Alpha: x=529+30 / y=68+20 に焼き込まれ transform は残らない
    assert 'x="559"' in out
    assert 'y="88"' in out
    assert "translate(30" not in out
    # ズーム表示ではなく元サイズへ復元
    assert 'width="600"' in out
    assert 'height="450"' in out
    # Beta の非表示 leader は除去される (path は Alpha の leader と slices のみ)
    beta_group = re.search(
        r'<g[^>]*data-name="Beta"[^>]*class="label"[\s\S]*?</g>', out
    ) or re.search(r'<g[^>]*class="label"[^>]*data-name="Beta"[\s\S]*?</g>', out)
    assert beta_group is not None
    assert "<path" not in beta_group.group(0)


def test_inspector_real_clicks_wire_leader_add_bend_lines_fill_reset(e2e_page):
    # Beta (leader なし・円内) を選択してインスペクタを開く
    page = e2e_page
    page.evaluate("""
        () => {
            const ed = window.__editor;
            ed.selectLabel(ed.labels.find((l) => l.name === "Beta"));
        }
    """)

    def state():
        return page.evaluate("""
            () => {
                const s = window.__editor.selected;
                return {
                    pts: s.leaderPts.length,
                    visible: s.leaderVisible,
                    fill: s.fill,
                    lineCount: s.lineCount,
                    tx: { ...s.textTx },
                };
            }
        """)

    # 引出線「表示」(leader 無し時は追加として動く)
    page.click('[data-act="leaderAdd"]')
    st = state()
    assert st["pts"] == 2
    assert st["visible"] is True

    # 曲げ点「あり」→ 3 点化
    page.click('[data-act="bendAdd"]')
    assert state()["pts"] == 3

    # 行数「2行」→ tspan が 2 行構成に組み直される
    page.click('[data-act="lines2"]')
    assert state()["lineCount"] == 2
    tspan_rows = page.evaluate("""
        () => {
            const s = window.__editor.selected;
            window.__editor.flushNow();
            return [...s.text.querySelectorAll("tspan")].filter((t) => t.hasAttribute("x")).length;
        }
    """)
    assert tspan_rows == 2

    # 文字色「白」
    page.click('[data-act="insideOn"]')
    assert state()["fill"] == "#ffffff"

    # このラベルをリセット → 初期状態 (leader なし・1 行・元色) へ戻る
    page.click('[data-act="resetOne"]')
    final = state()
    assert final["pts"] == 0
    assert final["visible"] is False
    assert final["lineCount"] == 1
    assert final["fill"] == "#111111"


def _open_two(page):
    """first.svg (開いている) と second.svg の 2 つを一覧に載せる。"""
    page.evaluate(
        """
        async (svg) => {
            const ed = window.__editor;
            ed.items = [
                { name: "first.svg", id: 1, content: svg },
                { name: "second.svg", id: 2, content: svg },
            ];
            ed._itemSeq = 2;
            await ed.load(ed.items[0]);
            ed.renderList();
        }
        """,
        SVG,
    )


def _move_alpha(page):
    page.evaluate("""
        () => {
            const ed = window.__editor;
            ed.selectLabel(ed.labels.find((l) => l.name === "Alpha"));
            ed.nudge(25, 15);
        }
    """)


def _alpha(page):
    return page.evaluate("""
        () => {
            const s = window.__editor.labels.find((l) => l.name === "Alpha");
            return { ...s.textTx, id: window.__editor.currentId };
        }
    """)


def _drop(page, name, content):
    """ファイルを 1 つドロップして開く (開き終わるまで待つ)。"""
    page.evaluate(
        "([name, text]) => window.__editor.handleDrop({ files: [new File([text], name)] })",
        [name, content],
    )


def _answer_dialogs(page, accept):
    """確認の画面に答え、出た文言をためる一覧を返す。"""
    messages = []

    def _on_dialog(dialog):
        messages.append(dialog.message)
        dialog.accept() if accept else dialog.dismiss()

    page.on("dialog", _on_dialog)
    return messages


@pytest.mark.parametrize("how", ["rail", "open another"])
@pytest.mark.parametrize("accept", [False, True], ids=["cancel", "accept"])
def test_leaving_unsaved_edits_asks_first(e2e_page, how, accept):
    """調整は履歴ごと消えて Undo でも戻せないので、別のファイルを開く前に必ず確かめる。"""
    page = e2e_page
    _open_two(page)
    _move_alpha(page)
    messages = _answer_dialogs(page, accept)
    if how == "rail":
        page.click('.fileitem[data-id="2"]')
        opened = 2
    else:
        _drop(page, "third.svg", SVG)
        opened = 3
        assert (
            page.locator('.fileitem[data-id="3"]').count() == 1
        )  # 断っても一覧には残る
    if accept:
        page.wait_for_function("(id) => window.__editor.currentId === id", arg=opened)
        assert _alpha(page) == {"x": 0, "y": 0, "id": opened}
    else:
        assert _alpha(page) == {"x": 25, "y": 15, "id": 1}
    assert len(messages) == 1 and "first.svg" in messages[0]


def test_switching_without_unsaved_edits_does_not_ask(e2e_page):
    page = e2e_page
    _open_two(page)
    messages = _answer_dialogs(page, False)
    page.click('.fileitem[data-id="2"]')
    page.wait_for_function("() => window.__editor.currentId === 2")
    assert messages == []


def test_saved_edits_are_kept_when_coming_back(e2e_page):
    """保存した調整は「保存されていません」と言われず、戻ってきたときも残っている。"""
    page = e2e_page
    _open_two(page)
    _move_alpha(page)
    with page.expect_download():
        page.evaluate("() => window.__editor.save()")
    messages = _answer_dialogs(page, False)
    page.click('.fileitem[data-id="2"]')
    page.wait_for_function("() => window.__editor.currentId === 2")
    page.click('.fileitem[data-id="1"]')
    page.wait_for_function(
        "() => window.__editor.currentId === 1 && window.__editor.labels.length >= 2"
    )
    assert messages == []
    # 動かした分は座標に焼き込まれている (元は x=529)
    alpha = page.locator('#labels g[data-name="Alpha"] text')
    assert alpha.get_attribute("x") == "554"


def test_file_reset_goes_back_to_the_opened_state_even_after_saving(e2e_page):
    page = e2e_page
    _open_two(page)
    _move_alpha(page)
    with page.expect_download():
        page.evaluate("() => window.__editor.save()")
    _answer_dialogs(page, True)
    page.click("#btnResetAll")
    page.wait_for_function(
        "() => window.__editor.labels.length >= 2 && !window.__editor.labels.some((l) => l.textTx.x)"
    )
    alpha = page.locator('#labels g[data-name="Alpha"] text')
    assert alpha.get_attribute("x") == "529"


def test_closing_with_unsaved_edits_asks_first(edge_browser, e2e_server):
    """確認の間もサーバへの知らせは続く (とだえると 60 秒でサーバが終了する)。保存すれば聞かない。"""
    context = edge_browser.new_context(base_url=e2e_server)
    page = context.new_page()
    page.goto("/ui.html")
    page.wait_for_function("() => !!window.__editor")
    _open_two(page)
    page.locator(
        '#labels g[data-name="Alpha"] .label-hit'
    ).click()  # 操作の無い画面では確認が出ない
    _move_alpha(page)
    dialogs = []
    page.on("dialog", lambda dialog: dialogs.append(dialog))
    with context.expect_event(
        "request", lambda r: r.url.endswith("/ping") and dialogs, timeout=25_000
    ):
        page.close(run_before_unload=True)
    dialogs.pop().dismiss()
    assert _alpha(page) == {"x": 25, "y": 15, "id": 1}

    with page.expect_download():
        page.evaluate("() => window.__editor.save()")
    with page.expect_event("close"):
        page.close(run_before_unload=True)
    assert dialogs == []
    context.close()


def test_opening_the_current_file_again_keeps_the_edits(e2e_page):
    page = e2e_page
    _open_two(page)
    _move_alpha(page)
    page.evaluate("() => window.__editor.goPhase(1)")
    page.locator(".file-card.clickable", has_text="first.svg").click()
    page.wait_for_function("() => window.__editor.phase === 2")
    assert _alpha(page) == {"x": 25, "y": 15, "id": 1}


def test_unreadable_file_reports_the_reason(e2e_page):
    """読めなかった理由が、続く画面の切り替えの知らせに上書きされない。"""
    page = e2e_page
    _open_two(page)
    _drop(page, "broken.svg", "not an svg")
    assert (
        "broken.svg: SVG を解釈できませんでした" in page.locator("#toast").inner_text()
    )
    assert page.evaluate("() => window.__editor.phase") == 1


def test_shortcuts_gate_by_step_and_focus_and_arrow_repeat_does_not_pile_up_history(
    e2e_page,
):
    page = e2e_page

    def hist():
        return page.evaluate("() => window.__editor.history.length")

    def tx():
        return page.evaluate("""
            () => {
                const s = window.__editor.labels.find((l) => l.name === "Alpha");
                return { ...s.textTx };
            }
        """)

    page.evaluate("""
        () => {
            const ed = window.__editor;
            ed.selectLabel(ed.labels.find((l) => l.name === "Alpha"));
            ed.nudge(30, 20);
        }
    """)
    assert tx() == {"x": 30, "y": 20}

    # 手順 1 (開く画面) では文書の Undo を受け付けない。キャンバスが見えないまま
    # 状態だけ動くのを防ぐため。
    page.evaluate("() => window.__editor.goPhase(1)")
    page.keyboard.press("Control+z")
    assert tx() == {"x": 30, "y": 20}

    # 手順 2 へ戻せば効く。
    page.evaluate("() => window.__editor.goPhase(2)")
    page.keyboard.press("Control+z")
    assert tx() == {"x": 0, "y": 0}

    # 矢印キーのリピート: 1 回目だけ履歴へ積み、押しっぱなしの分はまとめて 1 回で戻る。
    before = hist()
    page.evaluate("""
        () => {
            const fire = (repeat) =>
                window.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", repeat, bubbles: true }));
            fire(false);
            fire(true);
            fire(true);
            fire(true);
        }
    """)
    assert tx() == {"x": 4, "y": 0}
    assert hist() == before + 1
    page.keyboard.press("Control+z")
    assert tx() == {"x": 0, "y": 0}


def test_reload_keeps_the_app_alive(edge_browser, monkeypatch):
    """メニューから再読み込みしても終わらない。キーは、入力欄にいても効かない。"""
    monkeypatch.setattr(app, "_QUIT_GRACE", 4)
    srv = app.create_server()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    page = edge_browser.new_page()
    page.goto(f"http://127.0.0.1:{srv.server_address[1]}/?token={srv.guard_token}")
    page.wait_for_function("() => !!window.__editor")
    page.evaluate("() => { window.__before = 1; }")
    for key in ("F5", "Control+r", "Control+Shift+R"):
        page.keyboard.press(key)
    assert page.evaluate("() => window.__before") == 1
    page.reload()
    page.wait_for_function("() => !!window.__editor")
    # 終了を待つ長さを過ぎても生きている
    assert srv.quit_event.wait(app._QUIT_GRACE + 1) is False
    page.close()
    srv.shutdown()
    srv.server_close()


# ── 読み込んで保存したときに、元と変わらないこと ──


def _load(page, svg):
    page.evaluate(
        "async (svg) => { await window.__editor.load({ name: 'x.svg', id: 9, content: svg }); }",
        svg,
    )


def _nudge(page, index, dx, dy):
    page.evaluate(
        """([i, dx, dy]) => {
            const ed = window.__editor;
            ed.selectLabel(ed.labels[i]);
            ed.nudge(dx, dy);
            ed.flushNow();
        }""",
        [index, dx, dy],
    )


def _root_tag(page):
    """保存する SVG の、`<svg ...>` の開きタグ。"""
    saved = page.evaluate("() => window.__editor.bakeSvg()")
    return re.search(r"<svg[^>]*>", saved).group(0)


@pytest.mark.parametrize(
    "size",
    [
        'viewBox="0,0,1200,900" width="1200" height="900"',
        'width="1200" height="900"',
        'viewBox="0 0 600 450" width="100%"',
        'viewBox="0 0 600 450"',
    ],
    ids=["commas", "no viewBox", "percent", "no size"],
)
def test_saved_size_is_the_original_one(e2e_page, size):
    page = e2e_page
    _load(page, SVG.replace('viewBox="0 0 600 450" width="600" height="450"', size))
    _nudge(page, 0, 1, 1)
    root = _root_tag(page)
    for name in ("viewBox", "width", "height"):
        want = re.search(rf'{name}="([^"]*)"', size)
        got = re.search(rf'\b{name}="([^"]*)"', root)
        assert (got and got.group(1)) == (want and want.group(1)), name


def test_size_without_viewbox_is_read_from_the_attributes(e2e_page):
    page = e2e_page
    size = 'viewBox="0 0 600 450" width="600" height="450"'
    _load(page, SVG.replace(size, 'width="1200" height="900"'))
    assert page.evaluate("() => [window.__editor.baseW, window.__editor.baseH]") == [
        1200,
        900,
    ]


def test_tspan_with_its_own_y_moves_too(e2e_page):
    page = e2e_page
    _load(page, SVG.replace('<tspan x="529" dy="0em">', '<tspan x="529" y="68">'))
    _nudge(page, 0, 0, 50)
    saved = page.evaluate("() => window.__editor.bakeSvg()")
    assert re.search(r'<tspan x="529" y="118"', saved)


def test_label_without_a_name_keeps_its_text(e2e_page):
    page = e2e_page
    _load(page, SVG.replace('class="label" data-name="Alpha"', 'class="label"'))
    page.evaluate("""() => {
        const ed = window.__editor;
        ed.selectLabel(ed.labels[0]);
        ed.inspectorAction("lines2");
        ed.flushNow();
    }""")
    text = page.locator("#labels g.label text").first.text_content()
    assert "".join(text.split()) == "Alpha50%"


def _starts(page):
    """全ラベルの引出線の根元 (整数に丸める)。"""
    return page.evaluate(
        "() => window.__editor.labels.map((s) => s.leaderPts.length"
        " ? [Math.round(s.leaderPts[0].x), Math.round(s.leaderPts[0].y)] : null)"
    )


_SECOND_LEADER = '<path d="M165,225 L60,400" fill="none" stroke="#111111"/>'


def _same_names(labels):
    """2 つのスライスを同じ名前にし、同名のラベルを `labels` 個にした SVG。"""
    svg = SVG.replace('data-name="Beta"', 'data-name="Alpha"')
    svg = svg.replace('<text x="281"', _SECOND_LEADER + '<text x="281"')
    if labels == 3:
        third = '<g class="label" data-name="Alpha"><path d="M10,10 L20,20" fill="none" stroke="#111"/><text x="20" y="20">Alpha</text></g>'
        svg = svg.replace("</svg>", "").rstrip()
        svg = svg[: svg.rindex("</g>")] + third + "</g></svg>"
    return svg


def test_leader_start_is_left_alone_without_names(e2e_page):
    """名前の無いラベルを、名前の無いスライスと組にしない。"""
    page = e2e_page
    svg = SVG.replace('class="label" data-name="Alpha"', 'class="label"')
    _load(page, svg.replace('class="slice" data-name="Beta"', 'class="slice"'))
    assert _starts(page)[0] == [405, 129]


def test_same_names_are_matched_in_order(e2e_page):
    """同名が 2 つずつあるとき、2 つ目の引出線の根元が 1 つ目のスライスへ飛ばない。"""
    page = e2e_page
    _load(page, _same_names(2))
    before = _starts(page)
    assert before[0] != before[1]
    _nudge(page, 1, 1, 0)
    assert _starts(page) == before


def test_leader_start_is_left_alone_when_names_do_not_match_up(e2e_page):
    page = e2e_page
    _load(page, _same_names(3))
    assert _starts(page) == [[405, 129], [165, 225], [10, 10]]


# ── 長体のスライダ ──


def _select_alpha(page):
    page.locator('#labels g[data-name="Alpha"] .label-hit').click()
    return page.locator("#scaleRange")


def _scale(page):
    return page.evaluate("() => window.__editor.labels[0].nameScaleX")


@pytest.mark.parametrize("how", ["Control+z", "reset"])
def test_slider_follows_undo_and_reset(e2e_page, how):
    page = e2e_page
    slider = _select_alpha(page)
    slider.focus()
    page.keyboard.press("Home")
    assert _scale(page) == 0.7
    if how == "reset":
        page.click('button[data-act="resetOne"]')
    else:
        page.keyboard.press(how)
    assert _scale(page) == 1
    # 画面は次の描き直しで変わる
    page.wait_for_function("() => document.querySelector('#scaleRange').value === '1'")
    assert page.locator("#scaleVal").inner_text() == "100%"


# ── 「このラベルをリセット」は変えたときだけ押せる ──

_RESET = '[data-act="resetOne"]'


def test_reset_one_disabled_until_edited(e2e_page):
    page = e2e_page
    _select_alpha(page)
    page.wait_for_selector(_RESET)
    assert page.locator(_RESET).is_disabled()
    assert page.locator("#btnUndo").is_disabled()
    page.click('[data-act="lines2"]')
    page.wait_for_function("(sel) => !document.querySelector(sel).disabled", arg=_RESET)
    page.click(_RESET)
    page.wait_for_function("(sel) => document.querySelector(sel).disabled", arg=_RESET)


def test_reset_one_enabled_after_slider(e2e_page):
    page = e2e_page
    slider = _select_alpha(page)
    slider.focus()
    page.keyboard.press("Home")
    page.wait_for_function("(sel) => !document.querySelector(sel).disabled", arg=_RESET)


def test_reset_one_enabled_after_fill_toggle(e2e_page):
    page = e2e_page
    _select_alpha(page)
    page.click('[data-act="insideOn"]')
    page.click('[data-act="insideOff"]')
    page.wait_for_function("(sel) => !document.querySelector(sel).disabled", arg=_RESET)


def test_holding_an_arrow_key_on_the_slider_is_one_step(e2e_page):
    page = e2e_page
    _select_alpha(page).focus()
    before = page.evaluate("() => window.__editor.history.length")
    page.keyboard.down("ArrowLeft")
    for _ in range(4):
        page.keyboard.down("ArrowLeft")  # 押しっぱなしの繰り返し
    page.keyboard.up("ArrowLeft")
    assert _scale(page) == pytest.approx(0.95)
    assert page.evaluate("() => window.__editor.history.length") == before + 1
    # スライダの矢印キーで、ラベルは動かない。文字を押し直すと、ラベルが動く
    assert _alpha(page)["x"] == 0
    _select_alpha(page)
    page.keyboard.press("ArrowRight")
    assert _alpha(page)["x"] == 1


# ── 描き直しの前の操作 ──


def test_moving_then_selecting_another_label_keeps_the_move(e2e_page):
    """描き直しを待つ間に別のラベルを選んでも、動かした分が保存に入る。"""
    page = e2e_page
    saved = page.evaluate("""() => {
        const ed = window.__editor;
        ed.selectLabel(ed.labels[0]);
        ed.nudge(30, 20);
        ed.selectLabel(ed.labels[1]);
        return ed.bakeSvg();
    }""")
    assert 'x="559"' in saved


def test_escape_is_ignored_while_dragging(e2e_page):
    """途中で選択を外すと、続きの移動が画面にも保存にも出ない。"""
    page = e2e_page
    box = page.locator('#labels g[data-name="Alpha"] .label-hit').bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x - 20, y, steps=2)
    page.keyboard.press("Escape")
    page.mouse.move(x - 40, y, steps=2)
    page.mouse.up()
    page.evaluate("() => window.__editor.flushNow()")
    drawn = page.locator('#labels g[data-name="Alpha"] text').get_attribute("transform")
    moved = page.evaluate("() => window.__editor.labels[0].textTx.x")
    assert moved != 0 and f"translate({round(moved)}" in drawn.replace(".0", "")


def test_undo_is_ignored_while_dragging(e2e_page):
    page = e2e_page
    box = page.locator('#labels g[data-name="Alpha"] .label-hit').bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x - 20, y, steps=2)
    page.keyboard.press("Control+z")
    page.mouse.move(x - 40, y, steps=2)
    page.mouse.up()
    assert _alpha(page)["x"] != 0
    page.keyboard.press("Control+z")
    assert _alpha(page)["x"] == 0


# ── Edge の動作を止めるキー ──


@pytest.mark.parametrize("phase", [1, 2])
@pytest.mark.parametrize("key", ["s", "o", "r"])
def test_browser_dialogs_do_not_open(e2e_page, phase, key):
    """Edge の保存とファイルを開く画面は、会社の環境で画面ごと落ちることがある。"""
    page = e2e_page
    prevented = page.evaluate(
        """([phase, key]) => {
            const ed = window.__editor;
            ed.goPhase(phase);
            ed.openFiles = ed.save = () => {};
            const e = new KeyboardEvent("keydown", { key, ctrlKey: true, cancelable: true });
            window.dispatchEvent(e);
            return e.defaultPrevented;
        }""",
        [phase, key],
    )
    assert prevented


# ── ファイルを開く・保存の印 ──


def _drop_on(page, selector, name, content):
    """`selector` の上でファイルを離す。`dragover` と `drop` が止められたかを返す。"""
    return page.evaluate(
        """([selector, name, text]) => {
            const files = new DataTransfer();
            files.items.add(new File([text], name, { type: "image/svg+xml" }));
            return ["dragover", "drop"].map((type) => {
                const e = new DragEvent(type, { dataTransfer: files, bubbles: true, cancelable: true });
                document.querySelector(selector).dispatchEvent(e);
                return e.defaultPrevented;
            });
        }""",
        [selector, name, content],
    )


@pytest.mark.parametrize("selector", ["#canvasPane", "body"])
def test_file_can_be_dropped_anywhere(e2e_page, selector):
    page = e2e_page
    _open_two(page)
    assert _drop_on(page, selector, "dropped.svg", SVG) == [True, True]
    page.wait_for_function("() => window.__editor.name === 'dropped.svg'")
    assert page.evaluate("() => window.__editor.items.length") == 3


def test_file_that_cannot_be_read_is_reported(e2e_page):
    page = e2e_page
    _open_two(page)
    page.evaluate(
        """async (svg) => {
            const bad = { name: "locked.svg", type: "", text: () => Promise.reject(new Error("x")) };
            await window.__editor.handleDrop({ files: [bad, new File([svg], "good.svg")] });
        }""",
        SVG,
    )
    # 読めたほうを開いた知らせで、上書きされない
    for shown in ("#toast", "#status"):
        assert (
            "locked.svg: ファイルを読み取れませんでした"
            in page.locator(shown).inner_text()
        ), shown
    assert page.evaluate("() => window.__editor.items.length") == 3
    assert page.evaluate("() => window.__editor.name") == "good.svg"


def test_saved_mark_follows_the_edits(e2e_page):
    page = e2e_page
    _open_two(page)
    mark = page.locator(".fileitem.cur .rok")

    def save():
        with page.expect_download():
            page.evaluate("() => window.__editor.save()")

    save()
    assert mark.count() == 1
    _move_alpha(page)
    page.wait_for_function("() => !document.querySelector('.fileitem.cur .rok')")
    page.evaluate("() => window.__editor.goPhase(1)")
    assert "未保存" in page.locator("#openList .file-card").first.inner_text()
    page.evaluate("() => window.__editor.goPhase(2)")
    save()
    assert mark.count() == 1
    _answer_dialogs(page, accept=True)
    page.click("#btnResetAll")
    page.wait_for_function("() => !document.querySelector('.fileitem.cur .rok')")


def _drag_handle(page):
    """選んだラベルの引出線の端点 (緑の丸) を動かす。"""
    box = page.locator("#editor-overlay circle").last.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 20, y + 20, steps=2)
    page.mouse.up()


@pytest.mark.parametrize("how", ["slider", "handle"])
def test_saved_mark_goes_away_without_moving_the_label(e2e_page, how):
    page = e2e_page
    _open_two(page)
    slider = _select_alpha(page)
    with page.expect_download():
        page.evaluate("() => window.__editor.save()")
    assert page.locator(".fileitem.cur .rok").count() == 1
    if how == "slider":
        slider.focus()
        page.keyboard.press("Home")
    else:
        _drag_handle(page)
    assert page.evaluate("() => window.__editor.hasUnsavedEdits()")
    page.wait_for_function(
        "() => !document.querySelector('.fileitem.cur .rok')", timeout=3000
    )
    assert page.locator(".lblrow .ld.ed").count() == 1


def test_choosing_the_color_back_is_not_an_edit(e2e_page):
    page = e2e_page
    _select_alpha(page)
    page.click('button[data-act="insideOn"]')
    assert page.evaluate("() => window.__editor.hasUnsavedEdits()")
    page.click('button[data-act="insideOff"]')
    assert not page.evaluate("() => window.__editor.hasUnsavedEdits()")


def test_broken_file_in_the_list_goes_back_to_step_1(e2e_page):
    page = e2e_page
    _open_two(page)
    page.evaluate("""() => {
        const ed = window.__editor;
        ed.items[1].content = "not an svg";
        ed.renderList();
    }""")
    page.locator(".fileitem").nth(1).click()
    page.wait_for_function("() => window.__editor.phase === 1")
