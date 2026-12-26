"""手順 3「選んで編集」で文字を選び、文言・書体・大きさ・背景を直す流れを確かめる。

`sample.pdf` の "Revenue" を辞書で「売上高」へ置換した状態から始める。書体は、描き直した SVG の
`<text>` の `font-family` で見る。
"""

import time

import pytest
from playwright.sync_api import expect

from .test_pdftosvg_app_flow_e2e import FIXTURE, add_word, goto_step2, next_step

pytestmark = [pytest.mark.browser, pytest.mark.e2e]

_REPLACED = "売上高"
_UNREPLACED = "DeleteMe"


def _goto_step3_replaced(page):
    goto_step2(page, FIXTURE)
    page.click('[data-tab="dict"]')
    add_word(page, "Revenue", _REPLACED)
    page.click("#btn-reapply")
    expect(page.locator("#doc-master")).to_contain_text(_REPLACED, timeout=15_000)
    next_step(page, 3)
    expect(page.locator("#trim-stage")).to_contain_text(_REPLACED, timeout=15_000)


def _open_and_pick(page, text):
    """手順 3 まで進み、「選んで編集」の道具で `text` をクリックして選ぶ。"""
    _goto_step3_replaced(page)
    page.click('[data-tool="move"]')
    expect(page.locator("#textedit-opts")).to_be_hidden()
    page.locator("#trim-stage svg [data-el]", has_text=text).first.click()
    expect(page.locator("#te-text")).to_have_value(text)


def _text_attrs(page, text):
    """表示 SVG で `text` を含む `[data-el]` の内側の `<text>` の書体と大きさ。"""
    return page.evaluate(
        """(word) => {
            const els = document.querySelectorAll("#trim-stage svg [data-el]");
            for (const el of els) {
                if (!el.textContent.includes(word)) continue;
                const t = el.tagName.toLowerCase() === "text" ? el : el.querySelector("text");
                return { family: t.getAttribute("font-family") || "",
                         size: t.getAttribute("font-size") };
            }
            return null;
        }""",
        text,
    )


def _wait_family(page, text, pred, timeout_s=15):
    """表示 SVG が描き直され、`text` の書体が `pred` を満たすまで待つ。"""
    deadline = time.monotonic() + timeout_s
    while True:
        attrs = _text_attrs(page, text)
        if attrs and pred(attrs["family"]):
            return attrs
        assert time.monotonic() < deadline, attrs
        page.wait_for_timeout(100)


def _select_family(page, label):
    page.select_option("#te-family", label=label)


def test_text_edit_changes_family_and_size(e2e_page):
    page = e2e_page
    _open_and_pick(page, _REPLACED)
    expect(page.locator("#textedit-opts")).to_be_visible()
    before = _text_attrs(page, _REPLACED)
    # ページに同じ語は 1 か所だけなので、まとめて当てるボタンは押せない
    expect(page.locator("#te-apply-page")).to_be_disabled()
    _select_family(page, "MS 明朝")
    page.select_option("#te-size-mode", label="指定")
    page.fill("#te-size", "9")
    page.click("#te-apply-one")
    expect(page.locator("#trim-stage")).to_contain_text(_REPLACED, timeout=15_000)
    attrs = _wait_family(page, _REPLACED, lambda f: f.startswith('"MS Mincho"'))
    assert attrs["size"] == "9"
    # 適用のあとも同じ要素を選んだまま、欄は適用後の値を映す
    expect(page.locator("#te-family option:checked")).to_have_text("MS 明朝")
    expect(page.locator("#te-size")).to_have_value("9")

    page.keyboard.press("Control+z")
    attrs = _wait_family(page, _REPLACED, lambda f: f == before["family"])
    assert attrs == before
    family = page.locator("#te-family option:checked")
    expect(family).to_have_text("元のフォント（既定）")


def test_raw_text_can_be_rewritten_and_reverted(e2e_page):
    """置換していない元の文字も直せる。「このページの編集」に出て、元の文字へ戻せる。"""
    page = e2e_page
    _open_and_pick(page, _UNREPLACED)
    expect(page.locator("#te-revert")).to_be_hidden()
    page.fill("#te-text", "修正後")
    page.click("#te-apply-one")
    expect(page.locator("#trim-stage svg")).to_contain_text("修正後", timeout=15_000)
    row = page.locator('#trim-dyn [data-kind="edited"]')
    expect(row).to_contain_text(f"{_UNREPLACED} → 修正後")
    expect(page.locator("#pagenav-3 .t-count")).to_have_text("文字修正 1")
    # 件数が増えても「1 ページ」は折れない
    label = page.locator("#pagenav-3 .pg-row2 .lbl").first
    assert label.bounding_box()["height"] < 24
    page.click("#te-revert")
    expect(page.locator("#trim-stage svg")).to_contain_text(_UNREPLACED, timeout=15_000)
    expect(row).to_have_count(0)
    expect(page.locator("#te-text")).to_have_value(_UNREPLACED)


def test_values_never_go_to_another_element(e2e_page):
    """欄に打ったまま選択を変えても、打った値は別の文字へ書かれない。"""
    page = e2e_page
    _open_and_pick(page, _UNREPLACED)
    page.fill("#te-text", "打ちかけ")
    other = page.locator("#trim-stage svg [data-el]", has_text="Total").first
    other.click(modifiers=["Control"])
    expect(page.locator("#textedit-opts")).to_be_hidden()  # 2 つ選んでいる間は出さない
    page.locator("#trim-stage svg [data-el]", has_text=_UNREPLACED).first.click(
        modifiers=["Control"], force=True
    )
    expect(page.locator("#te-text")).to_have_value("Total")
    page.click("#te-apply-one")
    page.wait_for_timeout(300)
    assert "打ちかけ" not in page.locator("#trim-stage svg").inner_html()


def test_blank_click_keeps_unapplied_input(e2e_page):
    page = e2e_page
    _open_and_pick(page, _UNREPLACED)
    page.fill("#te-text", "打ちかけ")
    box = page.locator("#trim-stage svg").bounding_box()
    blank = (box["x"] + box["width"] * 0.6, box["y"] + box["height"] * 0.6)
    page.mouse.click(*blank)
    expect(page.locator("#te-text")).to_have_value("打ちかけ")
    page.click("#te-apply-one")
    expect(page.locator("#trim-stage svg")).to_contain_text("打ちかけ", timeout=15_000)
    page.mouse.click(*blank)  # 適用済みなら、空白のクリックで解ける
    expect(page.locator("#textedit-opts")).to_be_hidden()


def test_emptying_the_text_does_not_tick_the_box(e2e_page):
    page = e2e_page
    _open_and_pick(page, _UNREPLACED)
    page.fill("#te-text", "")
    expect(page.locator("#te-box")).to_be_disabled()
    page.fill("#te-text", "別の文字")
    expect(page.locator("#te-box")).to_be_enabled()
    expect(page.locator("#te-box")).not_to_be_checked()


def test_escape_cancels_a_waiting_click(e2e_page):
    """矢印キーの移動を待っているクリックも、Esc で取り消せる。"""
    page = e2e_page
    _open_and_pick(page, _UNREPLACED)
    # 矢印キー 3 回・別の文字のクリック・Esc を、応答を待たずに続けて送る
    page.evaluate(
        """() => {
            const key = (k) => window.dispatchEvent(new KeyboardEvent("keydown", { key: k, bubbles: true }));
            key("ArrowRight"); key("ArrowRight"); key("ArrowRight");
            const t = [...document.querySelectorAll("#trim-stage svg text[data-el]")]
                .find((n) => n.textContent.includes("Total"));
            const r = t.getBoundingClientRect();
            t.dispatchEvent(new MouseEvent("click", { bubbles: true,
                clientX: r.x + r.width / 2, clientY: r.y + r.height / 2 }));
            key("Escape");
        }"""
    )
    page.wait_for_timeout(1500)
    expect(page.locator("#trim-stage .move-box")).to_have_count(0)
    expect(page.locator("#textedit-opts")).to_be_hidden()


def test_empty_placed_text_always_has_a_box(e2e_page):
    page = e2e_page
    _goto_step3_replaced(page)
    page.click('[data-tool="cover"]')
    box = page.locator("#cover-box")
    expect(box).to_be_checked()
    expect(box).to_be_disabled()
    page.fill("#cover-text", "注記")
    page.uncheck("#cover-box")
    page.fill("#cover-text", "")
    expect(box).to_be_checked()
    page.fill("#cover-text", "注記")
    expect(box).not_to_be_checked()  # 空欄にする前の値へ戻る


def test_background_box_toggle(e2e_page):
    page = e2e_page
    _open_and_pick(page, _UNREPLACED)
    expect(page.locator("#te-box")).not_to_be_checked()
    page.check("#te-box")
    page.click("#te-apply-one")
    boxed = page.locator("#trim-stage svg g[data-el]", has_text=_UNREPLACED)
    expect(boxed.locator("rect")).to_have_count(1)
    expect(page.locator("#te-box")).to_be_checked()


def test_text_edit_bold_disabled(e2e_page):
    page = e2e_page
    _open_and_pick(page, _REPLACED)
    expect(page.locator("#te-bold")).to_be_enabled()
    page.check("#te-bold")
    _select_family(page, "MS ゴシック")
    expect(page.locator("#te-bold")).to_be_disabled()
    expect(page.locator("#te-bold")).not_to_be_checked()
    # 太字を選べる書体へ戻すと、太字の無い書体で外れて見えていた太字が戻る
    _select_family(page, "元のフォント（既定）")
    expect(page.locator("#te-bold")).to_be_enabled()
    expect(page.locator("#te-bold")).to_be_checked()


def test_text_edit_empty_fixed_size_keeps_size(e2e_page):
    """「指定」で大きさの数値が空なら、大きさは変えない (「自動」へ戻さない)。"""
    page = e2e_page
    _open_and_pick(page, _REPLACED)
    page.select_option("#te-size-mode", label="指定")
    page.fill("#te-size", "9")
    page.click("#te-apply-one")
    page.wait_for_function(
        """() => [...document.querySelectorAll("#trim-stage svg text")]
            .some((t) => t.textContent.includes("%s")
                && t.getAttribute("font-size") === "9")"""
        % _REPLACED,
        timeout=15_000,
    )
    page.fill("#te-size", "")
    _select_family(page, "MS 明朝")
    page.click("#te-apply-one")
    attrs = _wait_family(page, _REPLACED, lambda f: f.startswith('"MS Mincho"'))
    assert attrs["size"] == "9"


def test_picked_text_can_be_deleted(e2e_page):
    page = e2e_page
    _open_and_pick(page, _REPLACED)
    page.click("#btn-deletesel")
    expect(page.locator("#trim-stage svg")).not_to_contain_text(_REPLACED)
    expect(page.locator("#btn-deletesel")).to_be_disabled()
    expect(page.locator("#textedit-opts")).to_be_hidden()


def test_apply_all_pages_button(e2e_page, vector_two_page_pdf):
    """辞書で置換した文字は、全ページの同じ文字へ 1 回で当てられ、Ctrl+Z 1 回で戻る。"""
    page = e2e_page
    goto_step2(page, vector_two_page_pdf)
    page.click('[data-tab="dict"]')
    add_word(page, "Header A", "見出し")
    page.click("#btn-reapply")
    next_step(page, 3)
    page.click('[data-tool="move"]')
    stage = page.locator("#trim-stage svg [data-el]")
    stage.filter(has_text="見出し").first.click()
    apply_all = page.locator("#te-apply-all")
    # 全ページの解析が済むと件数が出る
    expect(apply_all).to_have_text(
        "すべてのページの同じ文字 2 か所に適用", timeout=15_000
    )
    page.fill("#te-text", "新見出し")
    apply_all.click()
    expect(page.locator("#trim-stage svg")).to_contain_text("新見出し", timeout=15_000)
    page.click('#pagenav-3 .pg-row2[data-g="1"]')
    expect(page.locator("#trim-stage svg")).to_contain_text("新見出し", timeout=15_000)

    page.keyboard.press("Control+z")
    expect(page.locator("#trim-stage svg")).to_contain_text("見出し", timeout=15_000)
    expect(page.locator("#trim-stage svg")).not_to_contain_text("新見出し")
    page.click('#pagenav-3 .pg-row2[data-g="0"]')
    expect(page.locator("#trim-stage svg")).not_to_contain_text(
        "新見出し", timeout=15_000
    )

    # 置換していない文字には出さない
    stage.filter(has_text="Value 123").first.click()
    expect(page.locator("#te-text")).to_have_value("Value 123")
    expect(apply_all).to_be_hidden()
