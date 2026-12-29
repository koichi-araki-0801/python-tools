"""手順 1〜4 の画面を、本物のサーバ (`e2e_server.py`) と実ブラウザ (Edge) で通して確かめる。

画面とサーバは `conftest.py` の `e2e_page` をファイルの中で使い回す。どのテストも最初に `load` などで
画面を開き直し、文書と辞書を空にするので、前のテストの影響は残らない。
"""

import io
import json
import os
import re
import threading
import zipfile
from pathlib import Path

import config
import pymupdf
import pytest
from dictionary.store import DictionaryStore
from PIL import Image
from playwright.sync_api import expect
from web import server as web_server
from web.rpc_common import WebSession
from web.undo_stack import UndoStack

from .e2e_server import TOKEN
from .pdfs import build_stewardship_pdf

pytestmark = [pytest.mark.browser, pytest.mark.e2e]

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "sample.pdf")

# ── 画面の操作 (ほかの E2E のファイルも使う) ──


def reset_session(page):
    """サーバに残っている文書と辞書を空にし、残っていた文書の数を返す。

    テストの最後ではなく最初に行う。最後だと、途中で落ちたときに次のテストへ残る。
    """
    return page.evaluate("""async () => {
        const w = window;
        const left = (await w.rpc("state")).files.length;
        for (let i = 0; i < 20; i++) {
            const st = await w.rpc("state");
            if (!st.files.length) break;
            await w.rpc("removeFile", { fileId: st.files[0].fileId });
        }
        const dict = await w.rpc("dictList");
        for (const e of dict.entries) await w.rpc("dictDelete", { id: e.id });
        return left;
    }""")


def open_home(page):
    page.goto(f"/?token={TOKEN}")
    if reset_session(page):
        page.reload()  # 画面は、前のテストの文書を出し直している


def pick_files(page, *files, button="#btn-pick"):
    """ファイルを選ぶ窓を開いて `files` を渡す。パスか、名前と中身の辞書 (`_file`) で指定する。"""
    with page.expect_file_chooser() as fc_info:
        page.click(button)
    fc_info.value.set_files([f if isinstance(f, dict) else str(f) for f in files])


def load(page, *files, gray=False):
    """画面を開き直し、手順 1 で PDF を読み込む。"""
    open_home(page)
    if gray:
        page.check("#mode-gray")
    pick_files(page, *files)
    expect(page.locator("#filelist-count")).to_contain_text(
        f"{len(files)} ファイル", timeout=30_000
    )


def on_step(page, step):
    """手順 `step` の画面になるまで待つ。"""
    expect(page.locator(f'[data-screen="{step}"]')).to_have_class(re.compile("on"))


def next_step(page, step):
    page.click("#btn-next")
    on_step(page, step)


def back_step(page, step):
    page.click("#btn-back")
    on_step(page, step)


def goto_step2(page, *files):
    load(page, *files)
    next_step(page, 2)


def goto_step3(page, *files):
    goto_step2(page, *files)
    next_step(page, 3)
    expect(page.locator("#trim-stage svg")).to_be_visible()


def _goto_step4(page, *files):
    goto_step3(page, *files)
    next_step(page, 4)


def _goto_dict(page):
    """`sample.pdf` を開き、手順 2 の「辞書」タブを出す。"""
    goto_step2(page, FIXTURE)
    page.click('[data-tab="dict"]')


def add_word(page, source, target):
    page.fill("#dict-src", source)
    page.fill("#dict-tgt", target)
    page.click("#dict-add")


def _export(page):
    """「書き出す」を押し、ダウンロードされたファイルを返す。"""
    with page.expect_download(timeout=60_000) as dl_info:
        page.click("#btn-export")
    return dl_info.value


def page_to_client(page, x, y):
    """手順 3 のページの座標 (pt) → 画面の座標 (px)。"""
    return page.locator("#trim-stage svg").evaluate(
        """(svg, [x, y]) => {
            const r = svg.getBoundingClientRect(), v = svg.viewBox.baseVal;
            return [r.x + x * r.width / v.width, r.y + y * r.height / v.height];
        }""",
        [x, y],
    )


def drag_px(page, x0, y0, x1, y1):
    """画面の座標でドラッグする。"""
    page.mouse.move(x0, y0)
    page.mouse.down()
    page.mouse.move(x1, y1, steps=5)
    page.mouse.up()


def drag_region(page, x0, y0, x1, y1):
    """手順 3 のページの座標でドラッグする。"""
    drag_px(page, *page_to_client(page, x0, y0), *page_to_client(page, x1, y1))


def drag_move_box(page, dx):
    """選択枠の中央をつかみ、右へ `dx` px 動かす。"""
    x, y = _center(page.locator("#trim-stage .move-box"))
    drag_px(page, x, y, x + dx, y)


def _center(locator):
    b = locator.bounding_box()
    return b["x"] + b["width"] / 2, b["y"] + b["height"] / 2


def _file(name, body, mime="application/pdf"):
    return {"name": name, "mimeType": mime, "buffer": body}


# ── 通しの流れと読み込み ──


def test_blank_screen_explains_missing_files(e2e_page, e2e_server):
    """画面の JS が 1 つでも欠けると全体が動かない。空のままにせず、理由を出す。"""
    # 欠けさせる設定を、ほかのテストに残さないよう、別の画面を開く
    page = e2e_page.context.browser.new_page(base_url=e2e_server)
    message = page.get_by_text("画面を表示できませんでした")
    page.goto(f"/?token={TOKEN}")
    page.wait_for_timeout(5500)
    expect(message).to_be_hidden()  # ふつうの起動では、待っても出ない
    page.route("**/dict.js", lambda route: route.fulfill(status=404))
    page.reload()
    expect(message).to_be_visible(timeout=8000)
    page.close()


def test_four_step_flow(e2e_page):
    page = e2e_page
    open_home(page)

    # ショートカットの発火を数えるため `rpc` を包む。押下ハンドラは同期に `rpc` を呼ぶので、
    # 押した直後に記録を見れば発火の有無が確定する。
    page.evaluate("""() => {
        const w = window;
        w.__rpcLog = [];
        const orig = w.rpc;
        w.rpc = function (method, args) { w.__rpcLog.push(method); return orig(method, args); };
    }""")
    # ファイルを 1 つも読み込んでいない間は文書のショートカットを撃たない
    page.keyboard.press("Control+z")
    assert page.evaluate("() => window.__rpcLog") == []

    # ── 1. PDF を選ぶ ──
    pick_files(page, FIXTURE)
    expect(page.locator("#filelist-count")).to_contain_text(
        "1 ファイル", timeout=30_000
    )

    # ── 2. 用語を置換(辞書タブ → 追加 → 適用。ヘッダ・本文を問わず全文が対象) ──
    next_step(page, 2)
    page.click('[data-tab="dict"]')
    add_word(page, "Revenue", "売上高")
    expect(page.locator("#dict-count")).to_have_text("（1 件）")
    # 辞書に語を足しただけで、その語に当たるページは「辞書に一致」に上がる(適用の前でも)
    expect(page.locator("#nav-hint")).to_contain_text("辞書に一致 1 ページ")
    page.click("#btn-reapply")
    expect(page.locator("#toast")).to_contain_text("適用しました（1 件置換）")
    expect(page.locator("#nav-hint")).to_contain_text("置換 1 か所")
    # 置き換えた和文は同梱書体で組む。画面のページは書体を `/fonts/` から読む (CSP で止まると
    # 代わりの書体に落ちるだけで、ほかの確かめは通ってしまう)
    page.wait_for_function(
        """() => document.fonts.status === "loaded"
            && [...document.fonts].some(f => f.status === "loaded")""",
        timeout=30_000,
    )
    assert page.evaluate(
        """() => [...document.fonts].every(f => f.status !== "error")"""
    )
    assert page.evaluate(
        """() => performance.getEntriesByType("resource")
            .some(e => e.name.includes("/fonts/") && e.responseStatus === 200)"""
    )
    expect(page.locator("#doc-master")).to_contain_text("売上高", timeout=15_000)

    # 箇所単位: 一覧の「戻す」で 1 件だけ置換前へ → 行は未置換(置換ボタン)になる → 「置換」で再び当たる
    page.click('[data-tab="confirm"]')
    rows = page.locator("#confirm-dyn .change-row")
    expect(rows.first.locator(".num")).to_have_text("1")
    # 番号マーカーは一覧の行数と同数だけページ上に描かれる
    expect(page.locator("#doc-master svg [data-editor-marks] > g")).to_have_count(
        rows.count()
    )
    rows.first.locator(".act-revert").click()
    expect(page.locator("#doc-master")).to_contain_text("Revenue", timeout=15_000)
    expect(page.locator("#confirm-dyn .count-card .num")).to_have_text("0")
    expect(page.locator("#confirm-dyn .count-card")).to_contain_text(
        "1 か所が未置換です"
    )
    page.locator("#confirm-dyn .change-row").first.locator(".act-apply").click()
    expect(page.locator("#doc-master")).to_contain_text("売上高", timeout=15_000)
    expect(page.locator("#confirm-dyn .count-card")).to_contain_text(
        "すべて置き換えました"
    )

    # 入力欄でのショートカットは文書の Undo を撃たない。辞書の語を打ち直そうと Ctrl+Z した
    # だけで直前の置換が消えると、消えたことに気付けないため。
    page.click('[data-tab="dict"]')
    page.click("#dict-src")
    page.evaluate("() => { window.__rpcLog.length = 0; }")
    page.press("#dict-src", "Control+z")
    page.press("#dict-src", "Control+y")
    assert page.evaluate("() => window.__rpcLog") == []

    # ── 3. 不要範囲を削除: 要素クリック選択 → 削除 → Undo → 再削除 ──
    next_step(page, 3)
    target = page.locator("#trim-stage svg [data-el]", has_text="DeleteMe")
    target.click()
    page.click("#btn-deletesel")
    expect(page.locator('#trim-dyn [data-kind="removed"]')).to_have_count(1)
    page.click("#btn-undo")  # 直近の削除を取り消す
    expect(page.locator('#trim-dyn [data-kind="removed"]')).to_have_count(0)
    page.locator("#trim-stage svg [data-el]", has_text="DeleteMe").click()
    page.click("#btn-deletesel")
    expect(page.locator('#trim-dyn [data-kind="removed"]')).to_have_count(1)

    # 行ごとの「戻す」は直近の undo ではなく、その要素だけを戻す
    page.locator("#trim-dyn [data-restore]").first.click()
    expect(page.locator('#trim-dyn [data-kind="removed"]')).to_have_count(0)
    page.locator("#trim-stage svg [data-el]", has_text="DeleteMe").click()
    page.click("#btn-deletesel")
    expect(page.locator('#trim-dyn [data-kind="removed"]')).to_have_count(1)

    # ── 4. SVG に書き出す(1 ページ → 単一 SVG ダウンロード) ──
    next_step(page, 4)
    # まとめは表 (置換の箇所数・編集したページ)
    expect(page.locator("#export-summary")).to_contain_text("置換 1 か所")
    expect(page.locator("#export-summary")).to_contain_text("編集したページ 1")
    # 書き出す範囲は 3 択 (「スキップを除く」は無い)
    expect(page.locator("#exp-modes [data-mode]")).to_have_count(3)

    # グレーモード専用のペインは色モードでは描かれない (hidden が .editor/.segment の display に負けない)
    expect(page.locator("#fig-editor")).to_be_hidden()
    expect(page.locator("#exp-modes-gray")).to_be_hidden()
    expect(page.locator("#exp-range-note")).to_be_visible()
    expect(page.locator("#pagenav-4")).to_be_hidden()
    expect(page.locator("#fig-selist-box")).to_be_hidden()
    # ファイル名の案内は色モードの文言のまま (グレーモード専用の _fig1_gray. にならない)
    expect(page.locator("#exp-name")).to_have_value(re.compile("_p1$"))

    # フッターの案内は書き出す範囲を変えるたびに追従する (範囲のボタンとページ指定の
    # 入力は `render()` を通らないため、古い件数が残る退行をここで止める)
    page.click("#exp-page")
    expect(page.locator("#nav-hint")).to_contain_text("1 個の SVG")
    page.click("#exp-spec-btn")
    page.fill("#exp-spec", "9")  # 1 ページの PDF なので範囲外 = 0 ページ
    expect(page.locator("#nav-hint")).to_contain_text("書き出すページがありません")
    page.click("#exp-all")
    expect(page.locator("#nav-hint")).to_contain_text("1 個の SVG を保存します")

    # 書き出しの失敗は握り潰さず通知し、ボタンを押せる状態へ戻す
    page.evaluate("""() => {
        const w = window;
        w.__origRpc = w.rpc;
        w.rpc = function (method, args) {
            if (method === "exportSvg") return Promise.reject(new Error("書き出し失敗テスト"));
            return w.__origRpc(method, args);
        };
    }""")
    page.click("#btn-export")
    expect(page.locator("#toast")).to_contain_text("書き出し失敗テスト")
    expect(page.locator("#btn-export")).to_be_enabled()
    page.evaluate("() => { window.rpc = window.__origRpc; }")

    download = _export(page)
    assert re.search(r"\.svg$", download.suggested_filename, re.IGNORECASE)
    saved = download.path()
    svg_text = Path(saved).read_text(encoding="utf8")
    assert "売上高" in svg_text  # 置換が成果物へ反映されている
    assert "DeleteMe" not in svg_text  # 削除が成果物へ反映されている


def test_stale_page_fetch_does_not_break_current_page(e2e_page):
    page = e2e_page
    goto_step3(page, FIXTURE, FIXTURE)

    # 2 ページ目の取得をわざと遅らせ、届く前に 1 ページ目へ戻る
    page.evaluate("""() => {
        const w = window;
        const orig = w.rpc;
        w.rpc = async function (method, args) {
            const r = await orig(method, args);
            if (method === "pageSvg") await new Promise((done) => setTimeout(done, 1500));
            return r;
        };
    }""")
    page.locator('#pagenav-3 .pg-row2[data-g="1"]').click()
    page.locator('#pagenav-3 .pg-row2[data-g="0"]').click()
    page.wait_for_timeout(2500)  # 遅らせた 2 ページ目の応答が届くまで待つ

    # 遅れて届いた分でクリック配線が二重にならない(二重なら Ctrl+クリックが往復して外れる)
    page.click('[data-tool="move"]')
    page.locator("#trim-stage svg [data-el]", has_text="DeleteMe").click(
        modifiers=["Control"]
    )
    page.wait_for_timeout(500)
    _wait_sel(page, 1)


def test_load_failure_in_the_middle_does_not_skip_later_files(e2e_page):
    """壊れた PDF の分だけ理由を知らせ、前後のファイルは読み込む。"""
    page = e2e_page
    open_home(page)
    good = Path(FIXTURE).read_bytes()
    pick_files(
        page,
        _file("first.pdf", good),
        _file("broken.pdf", b"not a pdf"),
        _file("last.pdf", good),
    )
    expect(page.locator("#toast")).to_contain_text("broken.pdf", timeout=30_000)
    expect(page.locator("#filelist-count")).to_contain_text("2 ファイル")
    expect(page.locator("#file-cards")).to_contain_text("last.pdf")


def test_list_fetch_failure_clears_rows_and_offers_retry(e2e_page):
    page = e2e_page
    _goto_dict(page)
    add_word(page, "Revenue", "売上高")
    page.click('[data-tab="confirm"]')
    expect(page.locator("#confirm-dyn .change-row")).to_have_count(1)

    # 指定した RPC だけを失敗させる差し替え
    def break_rpc(method):
        page.evaluate(
            """(m) => {
            const w = window;
            w.__origRpc = w.__origRpc || w.rpc;
            w.rpc = function (name, args) {
                if (name === m) return Promise.reject(new Error("取得テスト失敗"));
                return w.__origRpc(name, args);
            };
        }""",
            method,
        )

    def heal_rpc():
        page.evaluate("() => { window.rpc = window.__origRpc; }")

    break_rpc("planPage")
    page.locator('#pagenav .pg-row2[data-g="0"]').click()
    expect(page.locator("#confirm-dyn")).to_contain_text("取得できませんでした")
    expect(page.locator("#confirm-dyn .change-row")).to_have_count(0)
    heal_rpc()
    page.click("#confirm-dyn [data-retry]")
    expect(page.locator("#confirm-dyn .change-row")).to_have_count(1)

    page.click("#btn-next")
    expect(page.locator("#trim-dyn")).to_contain_text("このページに編集はありません")
    break_rpc("removedList")
    page.locator('#pagenav-3 .pg-row2[data-g="0"]').click()
    expect(page.locator("#trim-dyn")).to_contain_text("取得できませんでした")
    heal_rpc()
    page.click("#trim-dyn [data-retry]")
    expect(page.locator("#trim-dyn")).to_contain_text("このページに編集はありません")


FIG_FIXTURE = os.path.join(
    os.path.dirname(__file__), "fixtures", "stewardship_sample.pdf"
)


@pytest.fixture(scope="module")
def stewardship_pdf():
    return build_stewardship_pdf(FIG_FIXTURE)


def _adopted_rect(page):
    """採用した 1 つ目の図の四角 (画面の箱ではなく、書き出しに使う値)。"""
    return page.evaluate("""() => {
        const S = window.__state, pg = S.PAGES[S.page];
        return { ...S.figSel[pg.fileIndex + ":" + pg.pageInFile][0] };
    }""")


def test_gray_figure_flow(e2e_page, stewardship_pdf):
    """手順 1 でチェック → 手順 4 直行 → 検出図が採用済み → 切り出しグレー SVG を書き出す。"""
    page = e2e_page
    load(page, stewardship_pdf, gray=True)
    expect(page.locator("#mode-gray-box .d")).to_have_text(
        "「当社のスチュワードシップ活動」の図を自動で見つけます。"
    )
    expect(page.locator("#gray-skipnote")).to_be_visible()
    next_step(page, 4)

    # 手順 4 に入ると全ページを検出し、最初に見つかったページ (2 ページ目) へ自動で移動する
    # (`#exp-num` が "1" になることで「検出済み・採用済み」を非空虚に確認する)
    expect(page.locator("#exp-num")).to_have_text("1", timeout=15_000)
    expect(page.locator("#pagenav-4 .pg-row2.current")).to_have_text(
        re.compile("2 ページ")
    )

    expect(page.locator('#stepbar .step[data-step="2"]')).to_be_hidden()
    expect(page.locator("#pagenav-4")).to_be_visible()
    # 「ページを指定」はこのモードに無いので、その案内も出さない
    expect(page.locator("#exp-spec-btn")).to_be_hidden()
    expect(page.locator("#exp-range-note")).to_be_hidden()
    # 検出できたページは最初から採用済み (実線 1 つ)
    expect(page.locator("#fig-stage .fig-cand.sel")).to_have_count(1)
    expect(page.locator("#pagenav-4 .pg-row2.done")).to_have_count(1)
    # 書き出しファイル名の欄はグレーモード専用の名前になる
    expect(page.locator("#exp-name")).to_have_value("stewardship_sample_p2_fig1_gray")
    # 右ペインの「採用した図」一覧にもファイル名 (書き出し予定名) が出る
    expect(page.locator("#fig-selist .serow")).to_have_count(1)
    expect(page.locator("#fig-selist .serow")).to_contain_text(
        "stewardship_sample_p2_fig1_gray.svg"
    )

    # × で外すと 0 件になり書き出せない。候補 (点線) をクリックすると戻る
    page.click("#fig-stage .fig-cand.sel .del")
    expect(page.locator("#exp-num")).to_have_text("0")
    expect(page.locator("#btn-export")).to_be_disabled()
    expect(page.locator("#fig-selist .serow")).to_have_count(0)
    page.click("#fig-stage .fig-cand:not(.sel)")
    expect(page.locator("#exp-num")).to_have_text("1")
    expect(page.locator("#fig-selist .serow")).to_have_count(1)

    # 採用済みを角ハンドルで伸縮しても元候補は再出現しない (二重書き出しの防止)
    before = _adopted_rect(page)
    x, y = _center(page.locator("#fig-stage .fig-cand.sel .h.se"))
    # 表示の大きさに依らず、ページの高さの 4% だけ広げる (px で決めると図の外の文字まで入る)
    grow = page.locator("#fig-stage svg").bounding_box()["height"] * 0.04
    drag_px(page, x, y, x + grow, y + grow)
    after = _adopted_rect(page)
    assert after["w"] > before["w"] and after["h"] > before["h"], (before, after)
    expect(page.locator("#fig-stage .fig-cand:not(.sel)")).to_have_count(0)
    expect(page.locator("#exp-num")).to_have_text("1")

    download = _export(page)
    assert download.suggested_filename == "stewardship_sample_p2_fig1_gray.svg"
    svg_text = Path(download.path()).read_text(encoding="utf8")
    assert re.search(r'clip-path="url\(#clip-[\w-]+\)"', svg_text)
    assert not re.search(
        r'="#(?!([0-9a-f]{2})\1\1")[0-9a-f]{6}"', svg_text
    )  # 有彩色が残らない
    assert "投資リターンの最大化" in svg_text  # 文字は文字のまま
    assert "自社ESGスコア" not in svg_text  # 図の外は含まない

    # 余白からページの外まで引いても、足した図はページの中に収まる (はみ出すとサーバが断り、
    # 書き出しごと失敗する)
    box = page.locator("#fig-stage svg").bounding_box()
    right, bottom = box["x"] + box["width"], box["y"] + box["height"]
    drag_px(page, box["x"] + 15, box["y"] + 15, right + 300, bottom + 300)
    expect(page.locator("#exp-num")).to_have_text("2")
    expect(page.locator("#fig-stage .fig-cand.sel")).to_have_count(2)
    expect(page.locator("#fig-selist .serow")).to_have_count(2)

    with zipfile.ZipFile(_export(page).path()) as z:
        assert sorted(z.namelist()) == [
            "stewardship_sample_p2_fig1_gray.svg",
            "stewardship_sample_p2_fig2_gray.svg",
        ]
        fig2 = z.read("stewardship_sample_p2_fig2_gray.svg").decode("utf8")
    x, y, w, h = map(float, re.search(r'viewBox="([^"]+)"', fig2)[1].split())
    assert x >= 0 and y >= 0 and x + w <= 595.5 and y + h <= 842.5

    # 戻るは手順 1 へ (手順 3 ではない)
    back_step(page, 1)
    page.check("#mode-normal")


# ── スキャンの上に透明な文字がある PDF (`ocr_layer_pdf`) ──


def test_click_transparent_ocr_text_collects_into_dictionary(e2e_page, ocr_layer_pdf):
    """読み込むと OCR 文字のページを知らせ、手順 2 で透明な文字をクリックすると「元の語」に入る。"""
    page = e2e_page
    load(page, ocr_layer_pdf)
    expect(page.locator("#toast")).to_contain_text("OCR 文字のページを 1 ページ検出")
    next_step(page, 2)
    target = page.locator("#doc-master svg [data-el]", has_text="Header Text")
    expect(target).to_have_count(1)
    target.click()
    expect(page.locator("#dict-src")).to_have_value("Header Text")


def test_confirm_marker_is_drawn_over_replaced_invisible_text_group(
    e2e_page, ocr_layer_pdf
):
    """置換した透明な文字 (背景の四角と文字の組) にも、一覧の番号が四角の左上に付く。"""
    page = e2e_page
    goto_step2(page, ocr_layer_pdf)
    page.click('[data-tab="dict"]')
    add_word(page, "Header Text", "見出し")
    page.click("#btn-reapply")
    expect(page.locator("#doc-master")).to_contain_text("見出し", timeout=15_000)

    page.click('[data-tab="confirm"]')
    expect(page.locator("#confirm-dyn .change-row")).to_have_count(1)
    expect(page.locator("#doc-master svg [data-editor-marks] > g")).to_have_count(1)

    pos = page.evaluate("""() => {
        const svg = document.querySelector("#doc-master svg");
        const rect = svg.querySelector("g[data-el]:has(text) rect");
        const mark = svg.querySelector("[data-editor-marks] circle");
        return [mark.getAttribute("cx"), mark.getAttribute("cy"),
                rect.getAttribute("x"), rect.getAttribute("y")].map(Number);
    }""")
    assert pos[:2] == pytest.approx(pos[2:], abs=1)


# ── 文字追加と枠線 (手順 3) ──

_PLACE = (20, 110, 120, 135)  # 白地の上 (ページの座標)


def _place_cover(page, word):
    page.click('[data-tool="cover"]')
    expect(page.locator("#cover-opts")).to_be_visible()
    page.fill("#cover-text", word)
    drag_region(page, *_PLACE)
    expect(page.locator("#trim-stage .cover-box")).to_have_count(1)
    _expect_cover_text(page, word)


def _expect_cover_text(page, word):
    text = page.locator("#trim-stage svg g[data-el] text", has_text=word)
    expect(text).to_have_count(1)


def _place_border(page, width="2"):
    page.click('[data-tool="border"]')
    expect(page.locator("#border-opts")).to_be_visible()
    page.fill("#border-width", width)
    drag_region(page, *_PLACE)
    expect(page.locator("#trim-stage .border-box")).to_have_count(1)


def _expect_border_width(page, width):
    """描き直したページの、1 つ目の枠線の太さを待つ。

    待たずに次の操作をすると、描き直しが重なって順番が入れ替わることがある。
    """
    border = page.locator("#trim-stage svg rect[data-el]").first
    expect(border).to_have_attribute("stroke-width", width)


def _covers(page):
    return page.evaluate(
        "async () => (await rpc('coverList', { fileIndex: 0, pageInFile: 0 })).covers"
    )


def _borders(page):
    return page.evaluate(
        "async () => (await rpc('borderList', { fileIndex: 0, pageInFile: 0 })).borders"
    )


def _drag_past_the_corner(page, x, y):
    """ページの座標 (x, y) から、ページの右下の外までドラッグする。"""
    box = page.locator("#trim-stage svg").bounding_box()
    right, bottom = box["x"] + box["width"], box["y"] + box["height"]
    drag_px(page, *page_to_client(page, x, y), right + 80, bottom + 80)


def test_manual_cover_drag_past_the_page_edge_still_places_a_cover(
    e2e_page, ocr_layer_pdf
):
    """ページの外まで引いても、ページの中に収めて置く。

    収めずに送るとサーバが断り、画面では何も起きないように見える。
    """
    page = e2e_page
    goto_step3(page, ocr_layer_pdf)
    page.click('[data-tool="cover"]')
    page.fill("#cover-text", "端")
    _drag_past_the_corner(page, 250, 150)
    expect(page.locator("#trim-stage .cover-box")).to_have_count(1)
    [cover] = _covers(page)
    r = cover["rect"]
    assert r["x"] + r["w"] <= 300.5 and r["y"] + r["h"] <= 200.5


def test_manual_cover_jitter_click_does_not_push_noop_undo(e2e_page, ocr_layer_pdf):
    """クリックの手ブレ (ページの座標で 1pt 未満) は移動とみなさない。

    移動とみなすと取り消しの履歴に 1 つ積まれ、次の Ctrl+Z で何も起きないように見える。
    """
    page = e2e_page
    goto_step3(page, ocr_layer_pdf)
    _place_cover(page, "上書き語")
    x, y = _center(page.locator("#trim-stage .cover-box"))
    half_pt = page.locator("#trim-stage svg").bounding_box()["width"] / 300 * 0.5
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + half_pt, y)
    page.mouse.up()
    expect(page.locator("#cover-text")).not_to_be_focused()
    page.keyboard.press("Control+z")
    expect(page.locator("#trim-stage .cover-box")).to_have_count(0)
    assert _covers(page) == []


def test_undo_right_after_placing_removes_the_placed_one(e2e_page, ocr_layer_pdf):
    """欄に打ってから範囲を引いて置き、そのまま Ctrl+Z を押すと、置いた物が消える。

    引いた時に欄のフォーカスを外さないと、Ctrl+Z は欄の打ち直しに使われ、打った値の方が消える。
    """
    page = e2e_page
    goto_step3(page, ocr_layer_pdf)
    for place, value, box, field in (
        (_place_cover, "打った語", ".cover-box", "#cover-text"),
        (_place_border, "3", ".border-box", "#border-width"),
    ):
        place(page, value)
        expect(page.locator(field)).not_to_be_focused()
        page.keyboard.press("Control+z")
        expect(page.locator(f"#trim-stage {box}")).to_have_count(0)
        assert _covers(page) == [] and _borders(page) == []
        expect(page.locator(field)).to_have_value(value)


def test_border_width_outside_the_html_range_is_rejected_and_the_input_is_restored(
    e2e_page, ocr_layer_pdf
):
    """範囲の外の太さは受け付けず、直前の値へ戻す (欄の max だけでは 25 と打てる)。"""
    page = e2e_page
    goto_step3(page, ocr_layer_pdf)
    page.click('[data-tool="border"]')
    for typed in ("3", "25", "0.2"):
        page.fill("#border-width", typed)
        page.press("#border-width", "Enter")
        expect(page.locator("#border-width")).to_have_value("3")
        assert page.evaluate("() => window.__state.borderWidth") == 3


def _stretch(page, box):
    """`box` の右下の角を、ページの座標で (40, 20) ほど外へ引く。"""
    x, y = _center(page.locator(f"#trim-stage {box} .h.se"))
    svg = page.locator("#trim-stage svg").bounding_box()
    drag_px(page, x, y, x + 40 / 300 * svg["width"], y + 20 / 200 * svg["height"])


def test_manual_cover_resize_and_retext(e2e_page, ocr_layer_pdf):
    page = e2e_page
    goto_step3(page, ocr_layer_pdf)
    _place_cover(page, "初期")
    _stretch(page, ".cover-box")
    [cover] = _covers(page)
    assert cover["rect"]["w"] > 100 and cover["rect"]["h"] > 25

    # 選んで語を変え、取り消す
    page.locator("#trim-stage .cover-box").click()
    expect(page.locator("#cover-text")).to_have_value("初期")
    page.fill("#cover-text", "変更後")
    page.press("#cover-text", "Control+Enter")
    _expect_cover_text(page, "変更後")
    assert [c["text"] for c in _covers(page)] == ["変更後"]
    page.keyboard.press("Control+z")
    _expect_cover_text(page, "初期")


def test_manual_cover_selected_edit_does_not_leak_into_next_word(
    e2e_page, ocr_layer_pdf
):
    """選択中の文字を直しても、次に置く文字は変わらない。"""
    page = e2e_page
    goto_step3(page, ocr_layer_pdf)
    _place_cover(page, "次語")
    page.locator("#trim-stage .cover-box").click()
    expect(page.locator("#cover-text")).to_have_value("次語")
    page.fill("#cover-text", "選択中に編集した語")
    page.press("#cover-text", "Control+Enter")
    _expect_cover_text(page, "選択中に編集した語")

    page.mouse.click(*page_to_client(page, 250, 20))  # 空白で選択を解く
    expect(page.locator("#cover-text")).to_have_value("次語")
    drag_region(page, 20, 150, 120, 170)
    expect(page.locator("#trim-stage .cover-box")).to_have_count(2)
    texts = [c["text"] for c in _covers(page)]
    assert sorted(texts) == sorted(["選択中に編集した語", "次語"])


def test_border_overlay_resize_and_width_change(e2e_page, ocr_layer_pdf):
    """置いた枠線は、角で伸縮でき、選んで太さを変えられ、右の一覧からも消せる。"""
    page = e2e_page
    goto_step3(page, ocr_layer_pdf)
    _place_border(page, width="2")
    _stretch(page, ".border-box")
    page.wait_for_function("""() => {
        const r = document.querySelector("#trim-stage svg rect[data-el]");
        return r && r.getAttribute("width") > 100 && r.getAttribute("height") > 25;
    }""")

    page.locator("#trim-stage .border-box").click()
    expect(page.locator("#border-width")).to_have_value("2")
    page.fill("#border-width", "5")
    page.press("#border-width", "Enter")
    _expect_border_width(page, "5")
    page.keyboard.press("Control+z")
    _expect_border_width(page, "2")

    row = page.locator('#trim-dyn [data-kind="border"]')
    expect(row).to_have_count(1)
    expect(page.locator("#trim-dyn")).to_contain_text("枠線")
    page.locator("#trim-stage .border-box").click()
    expect(page.locator("#trim-stage .border-box.sel")).to_have_count(1)
    row.locator("[data-del]").click()
    expect(row).to_have_count(0)
    expect(page.locator("#btn-deletesel")).to_be_disabled()
    assert page.evaluate("() => window.__state.borderSel") is None


def test_border_selected_edit_does_not_leak_into_the_next_border(
    e2e_page, ocr_layer_pdf
):
    """選択中の枠線の太さを変えても、次に置く枠線の太さは変わらない。"""
    page = e2e_page
    goto_step3(page, ocr_layer_pdf)
    _place_border(page, width="2")
    page.locator("#trim-stage .border-box").click()
    page.fill("#border-width", "7")
    page.press("#border-width", "Enter")
    _expect_border_width(page, "7")
    drag_region(page, 150, 40, 250, 80)
    expect(page.locator("#trim-stage .border-box")).to_have_count(2)
    assert sorted(b["width"] for b in _borders(page)) == [2, 7]


@pytest.mark.parametrize("how", ["click", "drag"])
def test_typed_value_goes_to_the_one_it_was_typed_for(e2e_page, ocr_layer_pdf, how):
    """欄に打ちかけたまま別の箱を触っても、打った値は元の箱に入る。"""
    page = e2e_page
    goto_step3(page, ocr_layer_pdf)
    _place_cover(page, "あ")
    page.fill("#cover-text", "い")
    drag_region(page, 150, 40, 250, 80)
    boxes = page.locator("#trim-stage .cover-box")
    expect(boxes).to_have_count(2)
    boxes.nth(0).click()
    page.fill("#cover-text", "うう")
    x, y = _center(boxes.nth(1))
    if how == "click":
        page.mouse.click(x, y)
    else:
        drag_px(page, x, y, x + 30, y + 20)
    _expect_cover_text(page, "うう")
    assert [c["text"] for c in _covers(page)] == ["うう", "い"]
    expect(page.locator("#cover-text")).to_have_value("い")


def test_rejected_width_returns_to_the_selected_border(e2e_page, ocr_layer_pdf):
    page = e2e_page
    goto_step3(page, ocr_layer_pdf)
    _place_border(page, width="5")
    page.locator("#trim-stage .border-box").click()
    page.evaluate("() => { window.__state.borderWidth = 1; }")
    page.fill("#border-width", "99")
    page.press("#border-width", "Enter")
    expect(page.locator("#border-width")).to_have_value("5")


def test_paste_waits_for_the_arrow_keys(e2e_page, vector_pdf):
    """矢印キーを続けて押した直後に貼っても、残りの移動が貼ったものに当たらない。"""
    page = e2e_page
    goto_step3(page, vector_pdf)
    page.locator("#trim-stage svg text", has_text="Value 123").click()
    expect(page.locator("#trim-stage .move-box")).to_have_count(1)
    page.keyboard.press("Control+c")
    expect(page.locator("#btn-paste")).to_be_visible()
    page.evaluate("""() => {
        const press = (key, ctrlKey) =>
            window.dispatchEvent(new KeyboardEvent("keydown", { key, ctrlKey, bubbles: true }));
        for (let i = 0; i < 5; i++) { press("ArrowRight", false); }
        press("v", true);
    }""")
    texts = page.locator("#trim-stage svg text", has_text="Value 123")
    expect(texts).to_have_count(2)
    page.wait_for_timeout(500)
    # 元は 50 から 5 動き、写しは元の位置から 10 ずれた所に貼られる
    assert texts.evaluate_all("(els) => els.map((e) => +e.getAttribute('x'))") == [
        pytest.approx(55, abs=0.1),
        pytest.approx(60, abs=0.1),
    ]


@pytest.mark.parametrize("key", ["s", "o"])
def test_browser_dialogs_do_not_open(e2e_page, key):
    """Edge の保存とファイルを開く画面は、会社の環境で画面ごと落ちることがある。"""
    page = e2e_page
    open_home(page)
    assert page.evaluate(
        """(key) => {
            const e = new KeyboardEvent("keydown", { key, ctrlKey: true, cancelable: true });
            document.body.dispatchEvent(e);
            window.dispatchEvent(e);
            return e.defaultPrevented;
        }""",
        key,
    )


def test_export_button_stays_off_while_exporting(e2e_page, vector_two_page_pdf):
    page = e2e_page
    _goto_step4(page, vector_two_page_pdf)
    page.evaluate("""() => {
        const rpc = window.rpc;
        const gate = new Promise((r) => { window.__go = r; });
        window.rpc = async (m, a) => { if (m === "exportSvg") { await gate; } return rpc(m, a); };
    }""")
    button = page.locator("#btn-export")
    with page.expect_download() as dl:
        button.click()
        page.click('.segment [data-mode="page"]')
        expect(button).to_be_disabled()
        page.click('#stepbar .step[data-step="1"]')
        expect(page.locator("[data-removefile]")).to_be_disabled()
        pick_files(page, vector_two_page_pdf)
        expect(page.locator("#toast")).to_contain_text("書き出しが終わってから")
        page.evaluate("() => window.__go()")
    assert dl.value.suggested_filename.endswith(".zip")
    expect(page.locator("[data-removefile]")).to_have_count(1)
    expect(page.locator("[data-removefile]")).to_be_enabled()
    expect(button).to_be_enabled()


def test_gray_is_taken_once_when_the_export_starts(e2e_page, vector_two_page_pdf):
    """書き出しの途中でグレーのチェックを入れても、1 つの ZIP にカラーとグレーが混ざらない。"""
    page = e2e_page
    _goto_step4(page, vector_two_page_pdf)
    _log_rpc_calls(page)
    page.evaluate("""() => {
        const rpc = window.rpc;
        const gate = new Promise((r) => { window.__go = r; });
        window.rpc = async (m, a) => { if (m === "exportSvg") { await gate; } return rpc(m, a); };
    }""")
    with page.expect_download() as dl:
        page.click("#btn-export")
        page.locator("#exp-gray-check").check()
        page.evaluate("() => window.__go()")
    assert "_gray" not in dl.value.suggested_filename
    grays = page.evaluate(
        "() => window.__rpcCalls.filter(c => c.method === 'exportSvg')"
        ".map(c => c.args.grayscale)"
    )
    assert grays == [False, False]


def test_page_too_big_for_the_zip_is_saved_alone(e2e_page, vector_two_page_pdf):
    """1 ページで送れる量を超えると、全体が失敗していた。大きいページだけ別に保存する。"""
    page = e2e_page
    _goto_step4(page, vector_two_page_pdf)
    page.evaluate("""() => {
        const rpc = window.rpc;
        window.rpc = async (m, a) => {
            const res = await rpc(m, a);
            if (m === "exportSvg" && a.pageInFile === 1) { res.svg += " ".repeat(8 << 20); }
            return res;
        };
    }""")
    names = []
    page.on("download", lambda d: names.append(d.suggested_filename))
    page.click("#btn-export")
    expect(page.locator("#toast")).to_contain_text("大きい 1 個は ZIP に入れず")
    page.wait_for_timeout(500)
    assert sorted(n.rsplit(".", 1)[1] for n in names) == ["svg", "zip"]


def _select_visible_text(page):
    """道具を選ばずに文字をクリックし、「選んで編集」で選ばれるまで待つ。"""
    page.locator("#trim-stage svg [data-el]", has_text="visible text").first.click()
    expect(page.locator("#trim-stage .move-box")).to_have_count(1)


def _expect_no_tool(page):
    pressed = page.locator('.float-tools [data-tool][aria-pressed="true"]')
    expect(pressed).to_have_count(0)


def test_manual_cover_delete_button_removes_cover_selected_with_cover_tool(
    e2e_page, ocr_layer_pdf
):
    page = e2e_page
    goto_step3(page, ocr_layer_pdf)
    _place_cover(page, "消す語")
    page.locator("#trim-stage .cover-box").click()
    expect(page.locator("#trim-stage .cover-box.sel")).to_have_count(1)
    page.click("#btn-deletesel")
    expect(page.locator("#trim-stage .cover-box")).to_have_count(0)
    assert _covers(page) == []


def test_delete_button_is_disabled_until_something_is_selected(e2e_page, ocr_layer_pdf):
    """何も選んでいない間は「削除」ボタンを押せない (押しても何も起きない状態を見た目で示す)。"""
    page = e2e_page
    goto_step3(page, ocr_layer_pdf)
    expect(page.locator("#btn-deletesel")).to_be_disabled()
    _select_visible_text(page)
    expect(page.locator("#btn-deletesel")).to_be_enabled()
    page.click("#btn-deletesel")
    expect(page.locator("#trim-stage .move-box")).to_have_count(0)
    expect(page.locator("#btn-deletesel")).to_be_disabled()


def test_delete_button_is_enabled_by_a_border_selection_and_disabled_right_after_deleting(
    e2e_page, ocr_layer_pdf
):
    """枠線を消したら、サーバの応答を待たずにすぐ「削除」を押せなくする。"""
    page = e2e_page
    goto_step3(page, ocr_layer_pdf)
    _place_border(page)
    page.locator("#trim-stage .border-box").click()
    expect(page.locator("#trim-stage .border-box.sel")).to_have_count(1)
    expect(page.locator("#btn-deletesel")).to_be_enabled()
    page.click("#btn-deletesel")
    assert page.evaluate("() => window.__state.borderSel") is None
    assert page.locator("#btn-deletesel").is_disabled()
    expect(page.locator("#trim-stage .border-box")).to_have_count(0)
    assert _borders(page) == []


def test_deleting_a_selected_border_restores_the_width_input_to_the_next_value(
    e2e_page, ocr_layer_pdf
):
    """選んだ枠線を消すと、欄は消した枠線の太さではなく、次に置く太さに戻る。"""
    page = e2e_page
    goto_step3(page, ocr_layer_pdf)
    _place_border(page, width="3")
    page.locator("#trim-stage .border-box").click()
    expect(page.locator("#border-width")).to_have_value("3")
    page.fill("#border-width", "7")
    page.press("#border-width", "Enter")
    _expect_border_width(page, "7")
    page.click("#btn-deletesel")
    expect(page.locator("#trim-stage .border-box")).to_have_count(0)
    expect(page.locator("#border-width")).to_have_value("3")
    assert page.evaluate("() => window.__state.borderWidth") == 3


def test_switching_tool_clears_element_selection(e2e_page, ocr_layer_pdf):
    """道具を替えると、選択は解ける。"""
    page = e2e_page
    goto_step3(page, ocr_layer_pdf)
    _select_visible_text(page)
    page.click('[data-tool="cover"]')
    expect(page.locator("#trim-stage .move-box")).to_have_count(0)
    assert page.evaluate("() => window.__state.moveSel") is None


@pytest.mark.parametrize("tool", ["crop", "border", "cover"])
def test_click_with_a_drawing_tool_selects_nothing(e2e_page, vector_pdf, tool):
    """範囲を引く道具の間は、元の文字をクリックしても選ばず、道具も替えない。"""
    page = e2e_page
    goto_step3(page, vector_pdf)
    page.click(f'[data-tool="{tool}"]')
    _by_text(page, "Header A").click()
    page.wait_for_timeout(300)
    assert _sel_ids(page) == []
    assert page.evaluate("() => window.__state.tool") == tool
    expect(page.locator("#sel-acts")).to_be_hidden()


def test_pressing_the_active_tool_again_returns_to_no_tool(e2e_page, ocr_layer_pdf):
    """押下中のタブをもう一度押すと無選択へ戻り、ツール固有の入力欄が消える。"""
    page = e2e_page
    goto_step3(page, ocr_layer_pdf)
    page.click('[data-tool="border"]')
    expect(page.locator("#border-opts")).to_be_visible()
    page.click('[data-tool="border"]')
    expect(page.locator("#border-opts")).to_be_hidden()
    _expect_no_tool(page)


# 浮かぶツールバーの収まりを測る。1 行かどうかは、表示中の直下の子の縦の範囲がすべて
# 重なるかで見る (セグメントの中のボタンと .btn は上端が揃わないので、ボタンの上端では
# 数えない)。上書きの帯は入力欄が高いので、帯の高さを定数とは比べない
_MEASURE_FLOAT_TOOLS_JS = """() => {
    const ft = document.querySelector('.float-tools');
    const fb = ft.getBoundingClientRect();
    const eb = ft.closest('.editor').getBoundingClientRect();
    const shown = (el) => el.getClientRects().length > 0;
    let maxBtnRight = 0;
    for (const b of ft.querySelectorAll('button')) {
        if (shown(b)) { maxBtnRight = Math.max(maxBtnRight, b.getBoundingClientRect().right); }
    }
    let maxTop = -Infinity, minBottom = Infinity;
    for (const c of ft.children) {
        if (!shown(c)) { continue; }
        const r = c.getBoundingClientRect();
        maxTop = Math.max(maxTop, r.top);
        minBottom = Math.min(minBottom, r.bottom);
    }
    return { sw: ft.scrollWidth, cw: ft.clientWidth, bandRight: fb.right,
             editorRight: eb.right, maxBtnRight, maxTop, minBottom };
}"""


def test_float_tools_fit_in_one_row_at_1280px(e2e_page):
    """1280x720 の窓で、どの道具でも上の帯が見切れず 1 行に収まる。"""
    page = e2e_page
    assert page.viewport_size == {"width": 1280, "height": 720}
    goto_step3(page, FIXTURE)
    for tool in (None, "crop", "border", "cover", "move"):
        if tool:
            page.click(f'.float-tools [data-tool="{tool}"]')
            expect(page.locator(f'[data-tool="{tool}"]')).to_have_attribute(
                "aria-pressed", "true"
            )
        m = page.evaluate(_MEASURE_FLOAT_TOOLS_JS)
        assert m["sw"] <= m["cw"], (tool, m)
        right_limit = min(m["bandRight"], m["editorRight"]) + 0.5
        assert m["maxBtnRight"] <= right_limit, (tool, m)
        assert m["maxTop"] < m["minBottom"], (tool, m)
        if tool:
            page.click(f'.float-tools [data-tool="{tool}"]')


def test_click_after_offpage_drag_and_tool_toggle_off_selects_in_one_click(
    e2e_page, ocr_layer_pdf
):
    """ページの外で離したドラッグの直後でも、次のクリックが無視されない。

    ドラッグの直後の click はクリックとみなさない決まり (`S.dragMoved`) がある。ページの外で離すと
    click が来ないので、印を残したままにすると次のクリックが無視される。
    """
    page = e2e_page
    goto_step3(page, ocr_layer_pdf)
    page.click('[data-tool="crop"]')
    drag_px(page, *page_to_client(page, 5, 5), 5, 5)
    page.click('[data-tool="crop"]')  # 道具を外す
    _select_visible_text(page)


def test_click_after_offpage_drag_and_overlay_select_selects_in_one_click(
    e2e_page, ocr_layer_pdf
):
    """上と同じことを、ドラッグで置いた枠線の箱をクリックしてから確かめる。

    箱の上の操作はページには届かないので、箱を押したときにも印を消す必要がある。
    """
    page = e2e_page
    goto_step3(page, ocr_layer_pdf)
    page.click('[data-tool="border"]')
    _drag_past_the_corner(page, 200, 20)  # 後で押す「visible text」と重ならない所
    expect(page.locator("#trim-stage .border-box")).to_have_count(1)
    assert page.evaluate("() => window.__state.dragMoved") is True
    page.locator("#trim-stage .border-box").click()
    expect(page.locator("#trim-stage .border-box.sel")).to_have_count(1)
    assert page.evaluate("() => window.__state.dragMoved") is False
    page.click('[data-tool="border"]')  # 道具を外す
    _select_visible_text(page)


# ── 手順の行き来 ──


def test_going_back_keeps_the_page_and_clears_selection_and_tool(
    e2e_page, ocr_layer_two_page_pdf
):
    page = e2e_page
    goto_step3(page, ocr_layer_two_page_pdf)
    page.click('#pagenav-3 .pg-row2[data-g="1"]')
    expect(page.locator("#pgnav-3 .pj-num")).to_have_value("2")
    _select_visible_text(page)

    next_step(page, 4)
    back_step(page, 3)
    expect(page.locator("#pgnav-3 .pj-num")).to_have_value("2")
    expect(page.locator("#trim-stage svg")).to_be_visible()
    expect(page.locator("#trim-stage .move-box")).to_have_count(0)

    page.click('[data-tool="cover"]')
    expect(page.locator("#cover-opts")).to_be_visible()
    next_step(page, 4)
    page.click('#stepbar .step[data-step="3"]')
    on_step(page, 3)
    expect(page.locator("#pgnav-3 .pj-num")).to_have_value("2")
    _expect_no_tool(page)
    expect(page.locator("#cover-opts")).to_be_hidden()

    back_step(page, 2)
    expect(page.locator("#pgnav-2 .pj-num")).to_have_value("2")


def test_all_scanned_pdf_shows_banner_and_skips_step2_without_a_dialog(
    e2e_page, scanned_pdf
):
    """全ページが純スキャン: 手順 1 にバナーとバッジが出て、「次へ」でそのまま手順 3 へ進む。"""
    page = e2e_page
    load(page, scanned_pdf)
    # 常設バナー (全ページ用の文言) とカードのバッジ。モーダルもトーストも無い
    expect(page.locator("#scan-banner")).to_be_visible()
    expect(page.locator("#scan-banner")).to_contain_text(
        "すべてスキャン画像です（1 ページ）"
    )
    expect(page.locator("#scan-banner")).to_contain_text("手順 2「用語を置換」は省略し")
    expect(page.locator("#file-cards .chip")).to_have_text(
        re.compile(r"スキャン画像 1 / 1 ページ")
    )
    expect(page.locator("#skip2-dialog")).to_have_count(0)
    expect(page.locator("#toast")).not_to_contain_text("スキャン画像")
    # ステップバーの 2 が消え、注記が出る。流れ表示の「2 用語」も打ち消し
    expect(page.locator('#stepbar .step[data-step="2"]')).to_be_hidden()
    expect(page.locator("#scan-skipnote")).to_be_visible()
    expect(page.locator("#flow-step2")).to_have_class(re.compile("skip"))
    expect(page.locator("#nav-hint")).to_contain_text("ページの編集に進みます")

    next_step(page, 3)
    expect(page.locator("#howto")).to_contain_text("スキャン画像のページの使い方")
    # 「戻る」は手順 1 へ (手順 2 を飛ばしたので)
    back_step(page, 1)
    page.click("#btn-next")
    next_step(page, 4)
    expect(page.locator("#export-summary")).to_contain_text(
        "対象外（スキャン画像） 1 ページ"
    )
    expect(page.locator('#stepbar .step[data-step="2"]')).to_be_hidden()
    back_step(page, 3)


def test_mixed_scanned_and_vector_pdfs_hide_scanned_rows_without_a_dialog(
    e2e_page, scanned_pdf, vector_pdf
):
    """スキャン PDF とベクター PDF が混在するときはモーダルを出さず手順 2 へ進む。

    バナーとバッジは混在用の見せ方になり、手順 2 に入った時点の表示ページはベクター側になる
    (スキャンを先に読み込んで通し index 0 がスキャンページになる構成で確かめる)。
    """
    page = e2e_page
    load(page, scanned_pdf, vector_pdf)
    # 混在: バナーは混在用の文言、スキャン PDF のカードだけにバッジ
    expect(page.locator("#scan-banner")).to_contain_text(
        "スキャン画像のページが 1 ページあります"
    )
    expect(page.locator("#scan-banner")).to_contain_text("手順 2 の一覧には出ません")
    expect(
        page.locator("#file-cards .file-card").nth(0).locator(".chip")
    ).to_have_count(1)
    expect(
        page.locator("#file-cards .file-card").nth(1).locator(".chip")
    ).to_have_count(0)
    # 混在ならステップバーの 2 は残る
    expect(page.locator('#stepbar .step[data-step="2"]')).to_be_visible()
    expect(page.locator("#scan-skipnote")).to_be_hidden()
    expect(page.locator("#flow-step2")).not_to_have_class(re.compile("skip"))

    next_step(page, 2)
    # 表示中のページはスキャンページ (通し 0) ではなくベクター側
    expect(page.locator("#pgnav-2 .pj-file")).to_have_value("1")
    assert page.evaluate("() => window.__state.page") == 1
    assert page.evaluate("() => window.__state.scanned") == [True, False]
    # 手順 2 上部のまとめにも「対象外 1」
    expect(page.locator("#pagenav .pl-title")).to_contain_text("対象外 1")

    # 手順 3 へ進み、戻ると手順 2 のベクターページに戻る (3→2 のまま)
    next_step(page, 3)
    back_step(page, 2)
    assert page.evaluate("() => window.__state.page") == 1


def test_page_jump_moves_by_number_and_arrows_including_pages_hidden_from_the_rail(
    e2e_page, ocr_layer_two_page_pdf
):
    """画面下の「ページへ移動」: 番号 + 移動 / Enter / 前後ボタンで表示ページが変わる。
    手順 2 のレールは辞書に一致したページだけを出すが、移動はどのページへも効く。"""
    page = e2e_page
    goto_step2(page, ocr_layer_two_page_pdf)
    page.click('[data-tab="dict"]')
    add_word(page, "どこにも無い語", "語")
    # 一致するページが無いのでレールに行は無いが、番号で 2 ページ目へ行ける
    expect(page.locator("#pagenav .pg-row2")).to_have_count(0)
    expect(page.locator("#pagenav .empty-note")).to_contain_text(
        "この絞り込みに該当するページはありません"
    )
    page.fill("#pgnav-2 .pj-num", "2")
    page.click("#pgnav-2 .pj-go")
    assert page.evaluate("() => window.__state.page") == 1
    expect(page.locator("#pgnav-2 .pj-num")).to_have_value("2")
    # 前へ
    page.click('#pgnav-2 [data-pj="prev"]')
    assert page.evaluate("() => window.__state.page") == 0
    # Enter でも移動。範囲外は端に丸める
    page.fill("#pgnav-2 .pj-num", "9")
    page.press("#pgnav-2 .pj-num", "Enter")
    assert page.evaluate("() => window.__state.page") == 1
    expect(page.locator('#pgnav-2 [data-pj="next"]')).to_be_disabled()
    # 手順 3 でも同じ部品
    next_step(page, 3)
    expect(page.locator("#pgnav-3 .pj-num")).to_have_value("1")
    page.click('#pgnav-3 [data-pj="next"]')
    expect(page.locator("#pgnav-3 .pj-num")).to_have_value("2")


def test_page_jump_file_select_resets_number_and_arrows_cross_files(
    e2e_page, vector_pdf, ocr_layer_two_page_pdf
):
    """ファイル選択を変えても番号を 1 と上限に戻すだけで移動せず、「移動」で確定する。
    前後ボタンは通し番号なのでファイルをまたぐ。"""
    page = e2e_page
    goto_step2(page, vector_pdf, ocr_layer_two_page_pdf)
    # 2 つ目のファイルを選ぶ: 番号は 1、上限は 2 に変わるが、まだ移動しない
    page.select_option("#pgnav-2 .pj-file", "1")
    expect(page.locator("#pgnav-2 .pj-num")).to_have_value("1")
    assert page.evaluate("() => document.querySelector('#pgnav-2 .pj-num').max") == "2"
    assert page.evaluate("() => window.__state.page") == 0
    # 「移動」で 2 つ目のファイルの 1 ページ目 (通し 1) へ
    page.click("#pgnav-2 .pj-go")
    assert page.evaluate("() => window.__state.page") == 1
    expect(page.locator("#pgnav-2 .pj-file")).to_have_value("1")
    # 「前」で通し 0 (1 つ目のファイル) へ戻る = ファイルをまたぐ
    page.click('#pgnav-2 [data-pj="prev"]')
    assert page.evaluate("() => window.__state.page") == 0
    expect(page.locator("#pgnav-2 .pj-file")).to_have_value("0")
    # 「次」を 2 回で通し 2 (2 つ目のファイルの 2 ページ目)。末尾で無効
    page.click('#pgnav-2 [data-pj="next"]')
    page.click('#pgnav-2 [data-pj="next"]')
    assert page.evaluate("() => window.__state.page") == 2
    expect(page.locator("#pgnav-2 .pj-num")).to_have_value("2")
    expect(page.locator('#pgnav-2 [data-pj="next"]')).to_be_disabled()


# ── 辞書 (手順 2) ──


def _open_dict(page):
    """手順 2 の辞書タブを開き、1 語 (Revenue) を足す。"""
    _goto_dict(page)
    add_word(page, "Revenue", "売上")
    expect(page.locator("#dict-unsaved")).to_be_visible()


def _import_dict(page, name, *sources):
    words = [{"source": s, "target": "x"} for s in sources]
    body = json.dumps(words).encode()
    pick_files(page, _file(name, body, "application/json"), button="#btn-dict-import")


def test_disabled_word_is_marked_until_added_again(e2e_page):
    page = e2e_page
    _goto_dict(page)
    words = [{"source": "Revenue", "target": "売上", "enabled": False}]
    body = json.dumps(words).encode()
    pick_files(
        page, _file("a.json", body, "application/json"), button="#btn-dict-import"
    )
    mark = page.locator("#dict-rows .join-badge", has_text="無効")
    expect(mark).to_be_visible()
    add_word(page, "Revenue", "売上")
    expect(mark).to_have_count(0)


@pytest.mark.parametrize(
    "mode,sources,name,unsaved",
    [
        ("replace", ["Total"], "ファンドA.json", False),
        ("add", ["Revenue", "Total"], "名前なし", True),
        ("", ["Revenue"], "名前なし", True),
    ],
    ids=["replace", "add", "cancel"],
)
def test_import_asks_what_to_do_with_the_current_words(
    e2e_page, mode, sources, name, unsaved
):
    page = e2e_page
    _open_dict(page)
    _import_dict(page, "ファンドA.json", "Total")
    expect(
        page.locator("#dict-ask")
    ).to_be_visible()  # 開く前に Esc を押すと、何も起きない
    if mode:
        page.click(f'#dict-ask [value="{mode}"]')
    else:
        page.keyboard.press("Escape")
    expect(page.locator("#dict-ask")).to_be_hidden()
    expect(page.locator("#dict-rows .src")).to_have_text(sources)
    expect(page.locator("#dict-name")).to_have_text("今の辞書: " + name)
    expect(page.locator("#dict-unsaved")).to_be_visible(visible=unsaved)
    # 件数のタグも、取り込んだ辞書で数え直す
    count = page.evaluate("async () => (await rpc('state')).matches2[0][1]")
    assert count == len(sources)


def test_closing_with_unsaved_words_asks_first(e2e_page, e2e_server):
    """確認の間もサーバへの知らせは続く (とだえると 60 秒でサーバが終了する)。保存すれば聞かない。"""
    # 閉じるので、ほかのテストの画面とは分ける
    page = e2e_page.context.browser.new_context(base_url=e2e_server).new_page()
    _open_dict(page)
    dialogs = []
    page.on("dialog", lambda d: dialogs.append(d))
    with page.context.expect_event(
        "request", lambda r: r.url.endswith("/ping") and dialogs, timeout=25_000
    ):
        page.close(run_before_unload=True)
    assert [d.type for d in dialogs] == ["beforeunload"]
    dialogs.pop().dismiss()
    expect(page.locator("#dict-rows .src")).to_have_text(["Revenue"])

    with page.expect_download() as dl_info:
        page.click("#btn-dict-export")
    assert dl_info.value.suggested_filename == "dictionary.json"
    expect(page.locator("#dict-unsaved")).to_be_hidden()
    with page.expect_event("close"):
        page.close(run_before_unload=True)
    assert dialogs == []
    page.context.close()


def test_dict_list_scrolls_to_entries_beyond_the_visible_rows(e2e_page):
    page = e2e_page
    _goto_dict(page)
    for i in range(30):
        add_word(page, f"word{i:02d}", f"語{i:02d}")
        expect(page.locator("#dict-count")).to_have_text(f"（{i + 1} 件）")

    # scrollIntoView は overflow:hidden の枠でもスクロールしてしまうため、ホイールで確かめる
    page.mouse.move(*_center(page.locator("#dict-rows")))
    page.mouse.wheel(0, 5000)
    page.wait_for_function(
        """() => {
        const rows = document.getElementById("dict-rows");
        const last = rows.querySelector(".dict-row:last-child").getBoundingClientRect();
        // #dict-rows は内容に合わせて伸びうるので、切り取る枠 (.dict-list) の矩形でも見る
        return [rows, rows.closest(".dict-list")].every((el) => {
            const box = el.getBoundingClientRect();
            return last.top >= box.top - 1 && last.bottom <= box.bottom + 1;
        });
    }""",
        timeout=3000,
    )


def test_error_toast_stays_until_closed(e2e_page):
    page = e2e_page
    open_home(page)
    pick_files(page, _file("broken.pdf", b"%PDF-1.4 broken"))
    toast = page.locator("#toast")
    expect(toast).to_have_class(re.compile(r"\bon\b"), timeout=30_000)
    # 固定 3.2 秒の自動消去なら 5 秒後には消えている
    page.wait_for_timeout(5000)
    expect(toast).to_have_class(re.compile(r"\bon\b"))
    page.click("#toast .toast-close")
    expect(toast).not_to_have_class(re.compile(r"\bon\b"))


def test_failed_operation_is_reported(e2e_page):
    """受け止める処理を書いていない操作の失敗も、画面の下に理由を出す。"""
    page = e2e_page
    page.goto(f"/?token={TOKEN}")
    page.evaluate(
        "() => { window.rpc = () => Promise.reject(new Error('保存できません')); }"
    )
    page.evaluate("() => document.getElementById('btn-dict-export').click()")
    expect(page.locator("#toast.sticky")).to_contain_text("保存できません")


def test_info_waits_until_the_error_is_closed(e2e_page):
    """裏の解析のお知らせで、読んでいる途中の失敗の理由を消さない。"""
    page = e2e_page
    page.goto(f"/?token={TOKEN}")
    toast = page.locator("#toast")
    page.evaluate("() => window.__toast('失敗', 'error')")
    expect(toast).to_have_class(re.compile(r"\bsticky\b"))
    page.evaluate("() => { window.__toast('古い知らせ'); window.__toast('知らせ'); }")
    expect(toast).to_have_class(re.compile(r"\bsticky\b"))
    expect(toast).to_contain_text("失敗")
    page.click("#toast .toast-close")
    expect(toast.locator(".toast-body")).to_have_text("知らせ")
    expect(toast).not_to_have_class(re.compile(r"\bsticky\b"))
    expect(toast).not_to_have_class(re.compile(r"\bon\b"), timeout=10_000)


def test_dict_target_textarea_enter_newline_ctrl_enter_adds(e2e_page):
    page = e2e_page
    _goto_dict(page)
    page.fill("#dict-src", "X")
    page.click("#dict-tgt")
    page.keyboard.type("売上")
    page.keyboard.press("Enter")
    page.keyboard.type("総利益")
    page.keyboard.press("Control+Enter")
    expect(page.locator("#dict-count")).to_have_text("（1 件）")
    expect(page.locator("#dict-rows .tgt")).to_have_text("売上↵総利益")


def test_dict_target_textarea_height_is_two_to_four_lines(e2e_page):
    """「置換後」は 2〜4 行分の高さで伸び、「元の語」も同じ高さになる。"""
    page = e2e_page
    _goto_dict(page)
    measure = """() => { const t = document.getElementById("dict-tgt");
        const cs = getComputedStyle(t); const line = parseFloat(cs.lineHeight);
        const pad = parseFloat(cs.paddingTop) + parseFloat(cs.paddingBottom);
        return {lines: (t.clientHeight - pad) / line, h: t.clientHeight, sh: t.scrollHeight}; }"""
    empty = page.evaluate(measure)
    assert abs(empty["lines"] - 2) < 0.1
    _assert_same_height(page, "#dict-src", "#dict-tgt")
    page.fill("#dict-tgt", "\n".join("行%d" % i for i in range(4)))
    four = page.evaluate(measure)
    assert four["sh"] <= four["h"] + 1
    _assert_same_height(page, "#dict-src", "#dict-tgt")
    page.fill("#dict-tgt", "\n".join("行%d" % i for i in range(6)))
    six = page.evaluate(measure)
    assert abs(six["h"] - four["h"]) <= 1
    assert six["sh"] > six["h"]


def test_confirm_list_shows_newline_mark_for_multiline_target(e2e_page, ocr_layer_pdf):
    page = e2e_page
    load(page, ocr_layer_pdf)
    page.click("#btn-next")
    page.click('[data-tab="dict"]')
    page.fill("#dict-src", "Header Text")
    page.click("#dict-tgt")
    page.keyboard.type("見出し")
    page.keyboard.press("Enter")
    page.keyboard.type("二行目")
    page.keyboard.press("Control+Enter")
    page.click("#btn-reapply")
    page.click('[data-tab="confirm"]')
    expect(page.locator("#confirm-dyn .change-row .to")).to_have_text("見出し↵二行目")


# ── 「選んで編集」の道具: 囲んで選ぶ・動かす ──

# `vector_pdf` の "Header A" だけを囲む範囲 (ページの座標)
_MOVE_PICK_RECT = (40, 30, 140, 60)


def _sel_ids(page):
    return page.evaluate("() => (window.__state.moveSel || { elIds: [] }).elIds")


def _wait_sel(page, n):
    page.wait_for_function(
        "(n) => (window.__state.moveSel || { elIds: [] }).elIds.length === n",
        arg=n,
        timeout=10_000,
    )


def _by_text(page, text):
    return page.locator("#trim-stage svg [data-el]", has_text=text).first


def _select_header_with_move_tool(page):
    """「選んで編集」の道具で "Header A" を囲んで選び、その要素の id を返す。"""
    page.click('[data-tool="move"]')
    drag_region(page, *_MOVE_PICK_RECT)
    expect(page.locator("#trim-stage .move-box")).to_have_count(1)
    [el_id] = _sel_ids(page)
    return el_id


def _el_x(page, el_id):
    return page.evaluate(
        "(id) => +document.querySelector('#trim-stage svg [data-el=\"' + id + '\"]').getAttribute('x')",
        el_id,
    )


def _wait_el_x(page, el_id, old_x, *, changed):
    """`[data-el=id]` の x 属性が old_x から変わる (changed=True) / old_x へ戻る (changed=False)
    まで待ち、その値を返す。プレビューの `transform` が付いたノードは見ない (サーバの再描画後の
    ページ SVG で確かめる)。CSP が `eval` を禁じるので条件は式で渡さず引数で分ける。"""
    handle = page.wait_for_function(
        """([id, old, changed]) => {
            var t = document.querySelector('#trim-stage svg [data-el="' + id + '"]');
            if (!t || t.getAttribute('transform')) return false;
            var x = +t.getAttribute('x');
            var same = Math.abs(x - old) < 1e-6;
            return (changed ? !same : same) ? x : false;
        }""",
        arg=[el_id, old_x, changed],
        timeout=10_000,
    )
    return handle.json_value()


def _header_xy(page):
    """サーバが持つ "Header A" の箱の左上。"""
    return page.evaluate(
        """async () => {
            const b = (await window.rpc("selectRegion", {
                fileIndex: 0, pageInFile: 0, rect: { x: 0, y: 0, w: 300, h: 64 } })).bbox;
            return [b.x, b.y];
        }"""
    )


def _replace_and_goto_step3(page, pdf, source, target, joined=False):
    """`pdf` の `source` を辞書で `target` へ置換してから手順 3 へ進む。

    `joined` は、折り返した複数行に 1 つの語として一致させる印。
    """
    goto_step2(page, pdf)
    page.evaluate(
        "(a) => window.rpc('dictAdd', a)",
        {"source": source, "target": target, "joined": joined},
    )
    page.click('[data-tab="dict"]')
    page.click("#btn-reapply")
    expect(page.locator("#doc-master")).to_contain_text(target, timeout=15_000)
    next_step(page, 3)
    expect(page.locator("#trim-stage")).to_contain_text(target, timeout=15_000)


def _pick_glyphs(page, text, pad=6):
    """「選んで編集」の道具で、見えている `text` のすぐ外 (`pad` px) を囲む。文字の矩形を返す。"""
    page.click('[data-tool="move"]')
    r = _by_text(page, text).bounding_box()
    right, bottom = r["x"] + r["width"], r["y"] + r["height"]
    drag_px(page, r["x"] - pad, r["y"] - pad, right + pad, bottom + pad)
    expect(page.locator("#trim-stage .move-box")).to_have_count(1)
    return r


def test_move_selects_replaced_text_by_visible_glyphs(e2e_page):
    """短い訳語に置換した文字は元の広い箱を持つが、見えている文字だけを囲めば選べる。"""
    page = e2e_page
    _replace_and_goto_step3(page, FIXTURE, "Sample body text", "銘柄")
    r = _pick_glyphs(page, "銘柄")
    ob = page.locator("#trim-stage .move-box").bounding_box()
    assert ob["width"] == pytest.approx(r["width"], abs=4)
    assert ob["x"] == pytest.approx(r["x"], abs=4)


def test_move_selects_joined_wrap_by_visible_glyphs(e2e_page, tmp_path):
    """折返し 3 行を 1 行の訳語へ置換した文字 (縦に大きい箱) も、見えている文字だけで選べる。"""
    doc = pymupdf.open()
    pg = doc.new_page(width=300, height=200)
    for i, line in enumerate(("Name of the", "security held", "by the fund")):
        pg.insert_text((60, 60 + 12 * i), line, fontsize=10)
    pdf = tmp_path / "wrap.pdf"
    doc.save(pdf)
    doc.close()
    page = e2e_page
    _replace_and_goto_step3(
        page, pdf, "Name of the security held by the fund", "銘柄", True
    )
    _pick_glyphs(page, "銘柄", pad=3)
    box = page.evaluate("() => window.__state.moveSel.limit")
    assert box["h"] > 25  # 3 行分の箱のまま


def test_move_tool_arrow_keys_move_by_1_and_10(e2e_page, vector_pdf):
    """矢印キーは押した向きへ 1pt、Shift を押しながらなら 10pt 動かす。"""
    page = e2e_page
    goto_step3(page, vector_pdf)
    _select_header_with_move_tool(page)
    x, y = _header_xy(page)
    for key, dx, dy in (
        ("ArrowRight", 1, 0),
        ("Shift+ArrowRight", 10, 0),
        ("ArrowDown", 0, 1),
    ):
        old = page.evaluate("() => window.__state.moveSel.limit")
        page.keyboard.press(key)
        page.wait_for_function(
            """(old) => { const s = window.__state.moveSel;
                return !!s && (s.limit.x !== old.x || s.limit.y !== old.y); }""",
            arg=old,
            timeout=10_000,
        )
        x, y = x + dx, y + dy
        assert _header_xy(page) == pytest.approx([x, y]), key


def _table_pdf(tmp_path):
    """3x3 の表 (罫線は 1 本ずつの線) の真ん中のセルに "B2" を置いた PDF。"""
    doc = pymupdf.open()
    pg = doc.new_page(width=400, height=300)
    xs, ys = (50, 110, 170, 230), (50, 80, 110, 140)
    for y in ys:
        pg.draw_line((xs[0], y), (xs[-1], y), width=1)
    for x in xs:
        pg.draw_line((x, ys[0]), (x, ys[-1]), width=1)
    pg.insert_text((125, 100), "B2", fontsize=10)
    pdf = tmp_path / "table.pdf"
    doc.save(pdf)
    doc.close()
    return pdf


def _pick_table_text(page, tmp_path):
    """表の PDF を開き、「選んで編集」で "B2" を選ぶ。描いた要素の数を返す。"""
    goto_step3(page, _table_pdf(tmp_path))
    page.click('[data-tool="move"]')
    _by_text(page, "B2").click()
    _wait_sel(page, 1)
    return page.locator("#trim-stage svg [data-el]").count()


def _move_table_text_right(page, el_id):
    """選んでいる表の文字を矢印キーで右へ動かし、付いてきた枠 4 本が選択に入り、描き直すまで待つ。"""
    x = _el_x(page, el_id)
    page.keyboard.press("ArrowRight")
    _wait_sel(page, 5)
    _wait_el_x(page, el_id, x, changed=True)


def _wait_reselected(page, action):
    """`action` のあと、選択が引き直されるまで待つ。"""
    page.evaluate("() => { window.__oldSel = window.__state.moveSel; }")
    action()
    page.wait_for_function(
        "() => window.__state.moveSel && window.__state.moveSel !== window.__oldSel",
        timeout=10_000,
    )


def test_moving_a_table_text_keeps_the_text_form(e2e_page, tmp_path):
    """表の文字を 1 つ選んで動かすと、セルの枠 4 本が付いてきて選択に加わる。それでも文字の欄は
    出たままで、打ちかけの入力も残る。適用したあとも、枠は選択に残り、欄も出たまま。"""
    page = e2e_page
    _pick_table_text(page, tmp_path)
    [el_id] = _sel_ids(page)
    expect(page.locator("#textedit-opts")).to_be_visible()
    page.fill("#te-text", "typed")
    page.evaluate("() => document.activeElement.blur()")
    _move_table_text_right(page, el_id)
    expect(page.locator("#textedit-opts")).to_be_visible()
    expect(page.locator("#te-text")).to_have_value("typed")
    expect(page.locator("#sel-head")).to_have_text("選んだ文字")

    _wait_reselected(page, lambda: page.click("#te-apply-one"))
    expect(page.locator("#trim-stage svg")).to_contain_text("typed")
    assert len(_sel_ids(page)) == 5
    expect(page.locator("#textedit-opts")).to_be_visible()


def _boxes(page, ids):
    return page.evaluate(
        """(ids) => ids.map((id) => {
            const r = document.querySelector('#trim-stage svg [data-el="' + id + '"]').getBoundingClientRect();
            return [r.x, r.y, r.width, r.height];
        })""",
        ids,
    )


def test_alt_leaves_frames_that_came_before(e2e_page, tmp_path):
    """先の移動で付いてきた枠が選択に入っていても、Alt を押しながら動かすと文字だけが動き、
    枠は選択から外れてその場に残る。"""
    page = e2e_page
    count = _pick_table_text(page, tmp_path)
    [el_id] = _sel_ids(page)
    _move_table_text_right(page, el_id)
    frames = [i for i in _sel_ids(page) if i != el_id]
    before = _boxes(page, frames)
    x = _el_x(page, el_id)
    page.keyboard.press("Alt+ArrowRight")
    _wait_el_x(page, el_id, x, changed=True)
    _wait_sel(page, 1)
    assert _sel_ids(page) == [el_id]
    assert _boxes(page, frames) == before
    expect(page.locator("#trim-stage svg [data-el]")).to_have_count(count + 4)


@pytest.mark.parametrize("how", ["key", "drag"])
def test_alt_moves_only_the_text(e2e_page, tmp_path, how):
    """Alt を押しながら動かすと、セルの枠は付いてこず、文字だけが動く (Alt+← でブラウザの
    「戻る」も起きない)。"""
    page = e2e_page
    count = _pick_table_text(page, tmp_path)
    [el_id] = _sel_ids(page)
    x = _el_x(page, el_id)
    if how == "key":
        page.keyboard.press("Alt+ArrowLeft")
    else:
        page.keyboard.down("Alt")
        drag_move_box(page, -20)
        page.keyboard.up("Alt")
    _wait_el_x(page, el_id, x, changed=True)
    assert _el_x(page, el_id) < x
    assert _sel_ids(page) == [el_id]
    expect(page.locator("#trim-stage svg [data-el]")).to_have_count(count)


def test_select_all_takes_everything_but_a_page_wide_frame(e2e_page, vector_pdf):
    page = e2e_page
    goto_step3(page, vector_pdf)
    drawn = page.locator("#trim-stage svg [data-el]")
    total = drawn.count()
    page.click('[data-tool="border"]')
    drag_region(page, 5, 5, 295, 195)
    expect(drawn).to_have_count(total + 1)
    page.click('[data-tool="move"]')
    page.keyboard.press("Control+a")
    _wait_sel(page, total)
    assert page.evaluate("() => String(getSelection())") == ""  # 画面の文字は選ばない


def test_delete_key_yields_to_a_drag_and_to_text_fields(e2e_page, vector_pdf):
    page = e2e_page
    goto_step3(page, vector_pdf)
    drawn = page.locator("#trim-stage svg [data-el]")
    total = drawn.count()
    page.click('[data-tool="move"]')
    _by_text(page, "Header A").click()
    _wait_sel(page, 1)
    cx, cy = _center(page.locator("#trim-stage .move-box"))
    page.mouse.move(cx, cy)
    page.mouse.down()
    page.mouse.move(cx + 20, cy + 20, steps=3)
    page.keyboard.press("Delete")  # 引いている間は消さない
    page.mouse.up()
    page.click("#te-text")
    page.keyboard.press("Control+a")
    page.keyboard.press("Delete")
    expect(page.locator("#te-text")).to_have_value("")
    assert drawn.count() == total
    page.locator("#te-text").fill("Header A")
    page.click("#te-box")  # チェックボックスに焦点があっても効く
    page.keyboard.press("Delete")
    expect(drawn).to_have_count(total - 1)
    page.keyboard.press("Control+z")
    expect(drawn).to_have_count(total)


@pytest.fixture(scope="module")
def open_table_pdf(tmp_path_factory):
    """縦線の無い表 (横線 3 本は x 40..260) に、数字の列が 2 つあるページと、線の無いページの PDF。"""
    path = tmp_path_factory.mktemp("open-table") / "open_table.pdf"
    doc = pymupdf.open()
    pg = doc.new_page(width=400, height=200)
    for y in (60, 80, 100):
        pg.draw_line((40, y), (260, y), color=(0, 0, 0), width=0.5)
    for x, y in ((120, 74), (120, 94), (210, 74), (210, 94)):
        pg.insert_text((x, y), f"{x}{y}", fontsize=10)
    # `_goto_page_in_step3` が待つ文字
    doc.new_page(width=400, height=200).insert_text((40, 40), "Value 123", fontsize=10)
    doc.save(str(path))
    doc.close()
    return path


def _h_lines(page):
    """ページの横線の [左端, 右端] を、左からの順で。"""
    return page.locator("#trim-stage svg line[data-el]").evaluate_all(
        """els => els.map(e => [e.x1.baseVal.value, e.x2.baseVal.value].map(Math.round))
              .sort((a, b) => a[0] - b[0])"""
    )


def test_enclosed_rules_follow_the_column(e2e_page, open_table_pdf):
    """囲んで動かすと、囲んだ範囲の横線も動く。取り消してから動かし直しても、囲み足しても付いてくる。"""
    page = e2e_page
    goto_step3(page, open_table_pdf)
    lines = page.locator("#trim-stage svg line[data-el]")
    page.click('[data-tool="move"]')
    drag_region(page, 200, 50, 250, 110)
    _wait_sel(page, 2)
    page.keyboard.press("Shift+ArrowRight")
    expect(lines).to_have_count(6)
    page.keyboard.press("Shift+ArrowRight")  # 付いてきた線は選択に入っている
    page.wait_for_function(
        """() => [...document.querySelectorAll('#trim-stage svg line[data-el]')]
                 .filter(e => Math.abs(e.x1.baseVal.value - 220) < 1.5).length === 3"""
    )
    want = [[40, 200]] * 3 + [[220, 280]] * 3  # 右の切れ端 (250..260) も付いてくる
    for got, ends in zip(_h_lines(page), want, strict=True):
        assert got == pytest.approx(ends, abs=1.5)

    page.keyboard.press("Control+z")
    page.keyboard.press("Control+z")
    expect(lines).to_have_count(3)
    page.keyboard.press("Escape")
    drag_region(page, 110, 50, 160, 110)
    _wait_sel(page, 2)
    page.keyboard.down("Control")
    drag_region(page, 200, 50, 250, 110)
    page.keyboard.up("Control")
    _wait_sel(page, 4)
    page.keyboard.press("Shift+ArrowDown")
    expect(lines).to_have_count(3 * 3)  # 囲みの間 (160..200) は、先に囲んだ列と動く
    want = [[40, 110]] * 3 + [[110, 200]] * 3 + [[200, 260]] * 3
    for got, ends in zip(_h_lines(page), want, strict=True):
        assert got == pytest.approx(ends, abs=1.5)


@pytest.mark.parametrize("how", ["move", "turn", "redo"])
def test_enclosed_rules_follow_after_undo(e2e_page, open_table_pdf, how):
    """取り消して元の場所へ戻れば、囲み直さなくても線が付いてくる。"""
    page = e2e_page
    goto_step3(page, open_table_pdf)
    lines = page.locator("#trim-stage svg line[data-el]")
    page.click('[data-tool="move"]')
    drag_region(page, 200, 50, 250, 110)
    _wait_sel(page, 2)
    home = page.evaluate("() => window.__state.moveSel.limit")

    def undo():
        page.keyboard.press("Control+z")
        page.wait_for_function(
            """(h) => { const s = window.__state.moveSel;
                        return s && s.bbox && s.elIds.length === 2 && Math.abs(s.limit.x - h.x) < 0.01
                          && Math.abs(s.limit.w - h.w) < 0.01; }""",
            arg=home,
        )

    if how == "turn":
        page.click("#btn-turn")
        page.wait_for_function(
            "(w) => Math.abs(window.__state.moveSel.limit.w - w) > 1", arg=home["w"]
        )
    else:
        page.keyboard.press("Shift+ArrowRight")
        expect(lines).to_have_count(6)
    undo()
    if how == "redo":
        page.keyboard.press("Control+y")
        expect(lines).to_have_count(6)
        undo()
    expect(lines).to_have_count(3)
    page.keyboard.press("Shift+ArrowRight")
    expect(lines).to_have_count(6)


def test_enclosed_rules_go_with_cut_and_paste(e2e_page, open_table_pdf):
    page = e2e_page
    goto_step3(page, open_table_pdf)
    page.click('[data-tool="move"]')
    drag_region(page, 200, 50, 250, 110)
    _wait_sel(page, 2)
    page.keyboard.press("Control+x")
    expect(page.locator("#btn-paste")).to_be_enabled()
    _goto_page_in_step3(page, 1)
    page.keyboard.press("Control+v")
    expect(page.locator("#trim-stage svg line[data-el]")).to_have_count(3)


@pytest.mark.parametrize("how", ["alt", "click"])
def test_enclosed_area_is_dropped(e2e_page, open_table_pdf, how):
    """Alt で文字だけを動かした後と、囲んだ文字をクリックで選び直した後は、線を切らない。"""
    page = e2e_page
    goto_step3(page, open_table_pdf)
    page.click('[data-tool="move"]')
    drag_region(page, 200, 50, 250, 82)
    _wait_sel(page, 1)
    if how == "alt":
        page.keyboard.press("Alt+ArrowRight")
    else:
        page.mouse.click(*_center(page.locator("#trim-stage .move-box")))
    x = page.evaluate("() => window.__state.moveSel.limit.x")
    page.keyboard.press("Shift+ArrowRight")
    page.wait_for_function("(x) => window.__state.moveSel.limit.x > x + 9", arg=x)
    assert len(_sel_ids(page)) == 1  # 線を切っていれば、選択に加わっている


def test_shift_drag_moves_straight(e2e_page, vector_pdf):
    page = e2e_page
    goto_step3(page, vector_pdf)
    page.click('[data-tool="move"]')
    _by_text(page, "Header A").click()
    _wait_sel(page, 1)
    x, y = _header_xy(page)
    cx, cy = _center(page.locator("#trim-stage .move-box"))
    page.mouse.move(cx, cy)
    page.mouse.down()
    page.keyboard.down("Shift")
    page.mouse.move(cx + 60, cy + 20, steps=5)
    page.mouse.up()
    page.keyboard.up("Shift")
    page.wait_for_function("(x) => window.__state.moveSel.limit.x > x + 5", arg=x)
    assert _header_xy(page)[1] == pytest.approx(y)


def _slow_rpc(page, *methods):
    """`methods` の応答だけを遅らせる。"""
    page.evaluate(
        """(methods) => {
            const real = window.fetch;
            window.fetch = async (url, opts) => {
                const res = await real(url, opts);
                const body = String(opts && opts.body);
                if (methods.some((m) => body.includes(`"${m}"`))) { await new Promise((r) => setTimeout(r, 600)); }
                return res;
            };
        }""",
        methods,
    )


@pytest.mark.parametrize("key, left", [("Escape", None), ("Delete", 0)])
def test_keys_act_on_a_selection_that_is_still_loading(e2e_page, vector_pdf, key, left):
    """Ctrl+A の応答を待つ間の Esc は選択を取りやめ、Delete は選びかけた全部を消す。"""
    page = e2e_page
    goto_step3(page, vector_pdf)
    drawn = page.locator("#trim-stage svg [data-el]")
    total = drawn.count()
    page.click('[data-tool="move"]')
    if key == "Delete":  # 前の選択だけを消してしまわないこと
        _by_text(page, "Header A").click()
        _wait_sel(page, 1)
    _slow_rpc(page, "selectRegion")
    page.keyboard.press("Control+a")
    page.keyboard.press(key)
    page.wait_for_timeout(1200)
    expect(page.locator("#trim-stage .move-box")).to_have_count(0)
    expect(drawn).to_have_count(total if left is None else left)


def test_a_selection_abandoned_by_a_page_change_is_forgotten(
    e2e_page, vector_two_page_pdf
):
    """応答の前にページを移ったら、戻ってきても選んだことにならず、Delete で消えない。"""
    page = e2e_page
    goto_step3(page, vector_two_page_pdf)
    drawn = page.locator("#trim-stage svg [data-el]")
    total = drawn.count()
    page.click('[data-tool="move"]')
    _slow_rpc(page, "selectRegion")
    page.keyboard.press("Control+a")
    page.click('#pgnav-3 [data-pj="next"]')
    page.wait_for_function("() => window.__state.page === 1")
    # 応答の前: 移った先で、前のページの選びかけに足さない
    _by_text(page, "Value 123").click(modifiers=["Control"])
    page.wait_for_timeout(1500)
    want = int(_by_text(page, "Value 123").get_attribute("data-el"))
    assert page.evaluate("() => window.__state.moveSel.elIds") == [want]
    page.keyboard.press("Escape")
    page.click('#pgnav-3 [data-pj="prev"]')
    page.wait_for_function("() => window.__state.page === 0")
    expect(page.locator("#btn-deletesel")).to_be_disabled()
    page.keyboard.press("Delete")
    page.wait_for_timeout(500)
    expect(drawn).to_have_count(total)


def _move_header_twice(page, vector_pdf):
    """ "Header A" を選んで右へ 2 回動かす。動かす前の箱の左端を返す。"""
    goto_step3(page, vector_pdf)
    page.click('[data-tool="move"]')
    _by_text(page, "Header A").click()
    _wait_sel(page, 1)
    x = page.evaluate("() => window.__state.moveSel.limit.x")
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowRight")
    page.wait_for_function("(x) => window.__state.moveSel.limit.x > x + 1.9", arg=x)
    page.wait_for_timeout(300)
    return x


@pytest.mark.parametrize("slow, gap", [("state", 0), ("selectRegion", 300)])
def test_undo_twice_keeps_the_selection_in_place(e2e_page, vector_pdf, slow, gap):
    """1 回目の選び直しの途中で 2 回目を押しても、枠は最後の位置に付く。"""
    page = e2e_page
    x = _move_header_twice(page, vector_pdf)
    _slow_rpc(page, slow)
    page.keyboard.press("Control+z")
    page.wait_for_timeout(gap)
    page.keyboard.press("Control+z")
    page.wait_for_timeout(2500)
    _wait_sel(page, 1)
    assert page.evaluate("() => window.__state.moveSel.limit.x") == pytest.approx(x)


def test_escape_during_an_undo_drops_the_selection(e2e_page, vector_pdf):
    page = e2e_page
    _move_header_twice(page, vector_pdf)
    _slow_rpc(page, "state")
    page.keyboard.press("Control+z")
    page.wait_for_timeout(200)
    page.keyboard.press("Escape")
    page.wait_for_timeout(1500)
    expect(page.locator("#trim-stage .move-box")).to_have_count(0)


@pytest.mark.parametrize("action", ["apply", "undo"])
def test_a_new_selection_survives_a_redraw(e2e_page, vector_pdf, action):
    """「適用」や Ctrl+Z の描き直しを待つ間に選んだ文字を、前の選択へ戻さない。"""
    page = e2e_page
    goto_step3(page, vector_pdf)
    page.click('[data-tool="move"]')
    _by_text(page, "Header A").click()
    _wait_sel(page, 1)
    page.locator("#te-text").fill("Header B")
    if action == "undo":
        page.click("#te-apply-one")
        expect(_by_text(page, "Header B")).to_have_count(1)
        page.wait_for_timeout(500)
        page.locator("#te-text").blur()
    _slow_rpc(page, "state", "selectRegion")
    if action == "undo":
        page.keyboard.press("Control+z")
    else:
        page.click("#te-apply-one")
    page.wait_for_timeout(200)
    # 「適用」の後は選択が残っているので、Ctrl で足す (ふつうのクリックは先に選択を解く)
    _by_text(page, "Value 123").click(
        modifiers=["Control"] if action == "apply" else []
    )
    page.wait_for_timeout(2500)
    want = int(_by_text(page, "Value 123").get_attribute("data-el"))
    ids = page.evaluate("() => window.__state.moveSel.elIds")
    assert want in ids and len(ids) == (2 if action == "apply" else 1)


def test_select_all_on_a_scanned_page_without_editable_text_explains(
    e2e_page, ocr_layer_pdf
):
    page = e2e_page
    goto_step3(page, ocr_layer_pdf)
    page.click('[data-tool="move"]')
    page.keyboard.press("Control+a")
    expect(page.locator("#toast")).to_contain_text("「文字追加」で直してください")


def _view_box(page):
    box = page.locator("#trim-stage svg").get_attribute("viewBox").split()
    return [float(v) for v in box[2:]]


def _wait_turn(page, turn):
    page.wait_for_function("(t) => window.__state.edits3[0].turn === t", arg=turn)


def test_page_turns_with_its_content_and_undo(e2e_page, vector_pdf):
    page = e2e_page
    goto_step3(page, vector_pdf)
    page.click('[data-tool="move"]')
    _by_text(page, "Header A").click()
    _wait_sel(page, 1)
    page.fill("#te-text", "打ちかけ")
    page.click("#turn-right")
    _wait_turn(page, 90)
    assert _view_box(page) == [200, 300]
    page.wait_for_timeout(800)
    _wait_sel(page, 1)  # 選んでいたものも、打ちかけの文字も、回した後に残る
    expect(page.locator("#te-text")).to_have_value("打ちかけ")
    page.locator("#te-text").blur()
    page.keyboard.press("Control+z")
    _wait_turn(page, 0)
    assert _view_box(page) == [300, 200]


def test_page_turns_after_the_waiting_arrow_moves(e2e_page, vector_pdf):
    """矢印キーの移動が残っていれば、全部済んでから回す。途中に入ると、残りが回した後に当たる。"""
    page = e2e_page
    goto_step3(page, vector_pdf)
    page.click('[data-tool="move"]')
    _by_text(page, "Header A").click()
    _wait_sel(page, 1)
    page.evaluate("""() => {
        const real = window.fetch; window.__sent = [];
        window.fetch = (url, opts) => {
            const m = /"method":"(moveElements|rotatePage)"/.exec(String(opts && opts.body));
            if (m) { window.__sent.push(m[1]); }
            return real(url, opts);
        };
        for (let i = 0; i < 4; i++) {
            window.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true }));
        }
        document.getElementById("turn-right").click();
    }""")
    _wait_turn(page, 90)
    page.wait_for_timeout(1000)
    assert page.evaluate("() => window.__sent") == ["moveElements"] * 4 + ["rotatePage"]


def test_turned_page_can_be_put_back_from_the_list(e2e_page, vector_pdf):
    page = e2e_page
    goto_step3(page, vector_pdf)
    page.click('[data-tool="move"]')
    page.click("#turn-left")
    _wait_turn(page, 270)
    row = page.locator('#trim-dyn [data-kind="turn"]')
    expect(row).to_contain_text("左へ 90°")
    expect(page.locator("#pagenav-3")).to_contain_text("向き")
    row.locator("button").click()
    _wait_turn(page, 0)
    expect(row).to_have_count(0)


def test_turn_button_applies_the_typed_percent_first(e2e_page, vector_pdf):
    """打った % は欄を離れたときに当たり、そのあとで回る。"""
    page = e2e_page
    goto_step3(page, vector_pdf)
    page.click('[data-tool="move"]')
    _by_text(page, "Header A").click()
    _wait_sel(page, 1)
    before = page.evaluate("() => window.__state.moveSel.limit")
    page.fill("#scale-w", "200")
    page.click("#btn-turn")
    page.wait_for_timeout(1000)
    after = page.evaluate("() => window.__state.moveSel.limit")
    assert (after["w"], after["h"]) == pytest.approx((before["h"], before["w"] * 2))


def test_turning_a_page_tells_about_unreplaced_words(e2e_page, vector_pdf):
    page = e2e_page
    goto_step2(page, vector_pdf)
    page.click('[data-tab="dict"]')
    add_word(page, "Value 123", "値")
    next_step(page, 3)
    page.click('[data-tool="move"]')
    page.click("#turn-right")
    expect(page.locator("#toast")).to_contain_text(
        "まだ置き換えていない言葉が 1 か所あります"
    )


@pytest.mark.parametrize("pick", ["Header A", None], ids=["one", "all"])
def test_turn_button_turns_the_selection(e2e_page, vector_pdf, pick):
    page = e2e_page
    goto_step3(page, vector_pdf)
    page.click('[data-tool="move"]')
    if pick:
        _by_text(page, pick).click()
        _wait_sel(page, 1)
    else:
        page.keyboard.press("Control+a")
    expect(page.locator("#trim-stage .move-box")).to_have_count(1)
    ids = page.evaluate("() => window.__state.moveSel.elIds")
    before = page.evaluate("() => window.__state.moveSel.limit")
    page.click("#btn-turn")
    if pick is None:  # 横 220pt は、高さ 200pt の紙に縦では入らない。選択は残す
        expect(page.locator("#toast")).to_contain_text("回すとページに収まりません")
        assert page.evaluate("() => window.__state.moveSel.limit") == before
    else:
        page.wait_for_function(
            "(h) => Math.abs(window.__state.moveSel.limit.w - h) < 0.01",
            arg=before["h"],
        )
    assert page.evaluate("() => window.__state.moveSel.elIds") == ids


def _outline(page, rect):
    """枠線 `rect` を、左の辺をクリックして選ぶ。"""
    svg = page.locator("#trim-stage svg").bounding_box()
    k = svg["width"] / 300
    page.mouse.click(svg["x"] + rect[0] * k, svg["y"] + (rect[1] + rect[3]) / 2 * k)
    _wait_sel(page, 1)


def test_scanned_page_cannot_be_turned(e2e_page, ocr_layer_pdf):
    page = e2e_page
    goto_step3(page, ocr_layer_pdf)
    page.click('[data-tool="move"]')
    expect(page.locator("#turn-left")).to_be_disabled()
    expect(page.locator("#turn-right")).to_be_disabled()
    expect(page.locator("#turn-right")).to_have_attribute(
        "title", re.compile("スキャンした画像のページは回せません")
    )


def test_ocr_page_edits_only_editable_text(e2e_page, ocr_layer_pdf):
    """見えている字が画像のページでは、置いた文字だけを選んで直せる。動かすことはできない。"""
    page = e2e_page
    goto_step3(page, ocr_layer_pdf)
    _place_cover(page, "注記")
    page.click('[data-tool="move"]')
    # 画像の字に重なる透明な文字は、消すことだけができる。直すときに使う道具も知らせる
    _select_visible_text(page)
    assert _shown(page, *_ACTS, "scale-opts", "te-foot") == ["btn-deletesel"]
    expect(page.locator("#blocked-hint")).to_contain_text("「文字追加」で直して")
    page.keyboard.press("Escape")
    page.mouse.click(*page_to_client(page, 70, 122))
    expect(page.locator("#trim-stage .move-box")).to_have_count(1)
    expect(page.locator("#trim-stage .move-box .h")).to_have_count(0)
    expect(page.locator("#te-text")).to_have_value("注記")
    assert _shown(page, *_ACTS, "scale-opts") == ["btn-deletesel"]
    before = page.locator("#trim-stage .move-box").bounding_box()
    page.keyboard.press("ArrowRight")
    page.wait_for_timeout(200)
    assert page.locator("#trim-stage .move-box").bounding_box() == before
    page.fill("#te-text", "訂正")
    page.click("#te-apply-one")
    expect(page.locator("#trim-stage svg")).to_contain_text("訂正")
    # 置いた枠線を選んだときは、画像の中の文字ではないので案内を出さない
    page.keyboard.press("Escape")
    page.click('[data-tool="border"]')
    drag_region(page, 200, 20, 260, 60)
    page.click('[data-tool="move"]')
    page.mouse.click(*page_to_client(page, 200, 40))
    expect(page.locator("#sel-head")).to_have_text("選んだもの（1 個）")
    expect(page.locator("#blocked-hint")).to_be_hidden()


def test_move_tool_empty_region_toasts_and_escape_clears(e2e_page, vector_pdf):
    """何も完全に入らない範囲は案内を出して終わり、選択中の Esc とツールの押し直しは選択を解く。"""
    page = e2e_page
    goto_step3(page, vector_pdf)
    _select_header_with_move_tool(page)
    page.keyboard.press("Escape")
    expect(page.locator("#trim-stage .move-box")).to_have_count(0)
    assert page.evaluate("() => window.__state.moveSel") is None

    # 何も無い右上の余白を囲む
    drag_region(page, 200, 10, 280, 40)
    expect(page.locator("#toast")).to_contain_text("範囲に完全に入る要素がありません")
    expect(page.locator("#trim-stage .move-box")).to_have_count(0)

    # 選び直してからツールを押し直すと、ツールも選択も外れる
    page.click(
        '[data-tool="move"]'
    )  # いったん外す (_select_header_with_move_tool が押し直す)
    _select_header_with_move_tool(page)
    page.click('[data-tool="move"]')
    _expect_no_tool(page)
    expect(page.locator("#trim-stage .move-box")).to_have_count(0)


def test_move_tool_escape_during_drag_cancels_preview(e2e_page, vector_pdf):
    """選択枠をドラッグ中に Esc を押すと、プレビューの transform が外れ、離しても移動しない。"""
    page = e2e_page
    goto_step3(page, vector_pdf)
    el_id = _select_header_with_move_tool(page)
    x0 = _el_x(page, el_id)
    xy = _header_xy(page)
    node = page.locator(f'#trim-stage svg [data-el="{el_id}"]')
    orig_transform = node.get_attribute("transform")

    cx, cy = _center(page.locator("#trim-stage .move-box"))
    page.mouse.move(cx, cy)
    page.mouse.down()
    page.mouse.move(cx + 50, cy, steps=5)
    assert (node.get_attribute("transform") or "").startswith(
        "translate("
    )  # プレビュー中
    page.keyboard.press("Escape")
    page.mouse.up()

    expect(page.locator("#trim-stage .move-box")).to_have_count(0)
    assert node.get_attribute("transform") == orig_transform
    assert _el_x(page, el_id) == pytest.approx(x0)
    assert _header_xy(page) == pytest.approx(xy)


# ── 「選んで編集」の切り取り・コピー・貼り付け ──

_CUT_MARKS = "#trim-stage svg .cut-pending"


def _goto_page_in_step3(page, g):
    """手順 3 のレールで通し g ページ目を開き、"Value 123" (各ページに 1 つずつある) が描かれるまで待つ。"""
    page.click(f'#pagenav-3 .pg-row2[data-g="{g}"]')
    expect(page.locator("#pgnav-3 .pj-num")).to_have_value(str(g + 1))
    expect(
        page.locator("#trim-stage svg [data-el]", has_text="Value 123")
    ).to_have_count(1)


def _header_xs(page, count):
    """ "Header A" のノードがちょうど count 個になるまで待ち、それぞれの x を小さい順で返す。"""
    handle = page.wait_for_function(
        """(n) => {
            var xs = Array.from(document.querySelectorAll('#trim-stage svg [data-el]'))
                .filter(function (t) { return t.textContent.indexOf('Header A') >= 0; })
                .map(function (t) { return +t.getAttribute('x'); });
            return xs.length === n ? xs.sort(function (a, b) { return a - b; }) : false;
        }""",
        arg=count,
        timeout=10_000,
    )
    return handle.json_value()


def _server_clipboard(page):
    return page.evaluate('async () => (await window.rpc("state")).clipboard')


def test_move_tool_cut_paste_to_next_page_and_undo(e2e_page, vector_two_page_pdf):
    """1 ページ目で切り取った要素を 2 ページ目へ貼ると移り、1 ページ目で Ctrl+Z を押すと
    ページは移らずに戻り、どのページの操作を戻したかをトーストで知らせる。"""
    page = e2e_page
    goto_step3(page, vector_two_page_pdf)
    el_id = _select_header_with_move_tool(page)
    node = page.locator(f'#trim-stage svg [data-el="{el_id}"]')

    page.keyboard.press("Control+x")
    expect(page.locator(_CUT_MARKS)).not_to_have_count(0)
    expect(node).to_have_class(re.compile(r"\bcut-pending\b"))

    _goto_page_in_step3(page, 1)
    page.keyboard.press("Control+v")
    expect(node).to_have_count(
        1
    )  # 2 ページ目に移った (自分の "Header A" と合わせて 2 つ)
    assert len(_header_xs(page, 2)) == 2
    expect(page.locator("#trim-stage .move-box")).to_have_count(
        1
    )  # 貼った要素が選ばれている
    expect(page.locator(_CUT_MARKS)).to_have_count(0)
    assert _server_clipboard(page) is None

    _goto_page_in_step3(page, 0)
    expect(node).to_have_count(0)  # 1 ページ目からは消えた
    page.keyboard.press("Control+z")
    expect(page.locator("#toast")).to_contain_text("ページ 2 の操作を取り消しました")
    expect(node).to_have_count(1)
    expect(page.locator("#pgnav-3 .pj-num")).to_have_value("1")
    assert page.evaluate("() => window.__state.page") == 0


def test_move_tool_copy_paste_same_page_offsets(e2e_page, vector_pdf):
    """同じページへのコピーの貼り付けは、元から右下へ 10pt ずらした複製を作る。"""
    page = e2e_page
    goto_step3(page, vector_pdf)
    _select_header_with_move_tool(page)

    page.keyboard.press("Control+c")
    page.wait_for_function("() => !!window.__state.clipboard")
    expect(page.locator(_CUT_MARKS)).to_have_count(0)  # コピーは印を付けない
    page.keyboard.press("Control+v")
    xs = _header_xs(page, 2)
    assert xs[1] == pytest.approx(xs[0] + 10)
    # コピーは何度でも貼れるので置き場は残る
    assert _server_clipboard(page)["kind"] == "copy"


def test_cut_mark_survives_redraw_and_escape_clears(e2e_page, vector_two_page_pdf):
    """切り取り待ちの印はページを描き直しても付き直し、Esc で印も置き場も消える。"""
    page = e2e_page
    goto_step3(page, vector_two_page_pdf)
    _select_header_with_move_tool(page)
    page.keyboard.press("Control+x")
    expect(page.locator(_CUT_MARKS)).to_have_count(1)
    expect(page.locator("#btn-paste")).to_be_enabled()

    _goto_page_in_step3(page, 1)
    expect(page.locator(_CUT_MARKS)).to_have_count(0)  # 2 ページ目の要素には付けない
    _goto_page_in_step3(page, 0)
    expect(page.locator(_CUT_MARKS)).to_have_count(1)

    page.click('[data-tool="move"]')  # 道具を外しても、貼り付けと同じく Esc も効く
    page.keyboard.press("Escape")
    expect(page.locator(_CUT_MARKS)).to_have_count(0)
    expect(page.locator("#btn-paste")).to_be_hidden()
    assert _server_clipboard(page) is None


def test_escape_keeps_copied_clipboard(e2e_page, vector_two_page_pdf):
    """Esc は移動の選択を外すが、コピーの置き場は残す (切り取り待ちだけが Esc で消える)。
    残った置き場は次のページでそのまま貼れる。"""
    page = e2e_page
    goto_step3(page, vector_two_page_pdf)
    _select_header_with_move_tool(page)
    page.keyboard.press("Control+c")
    page.wait_for_function("() => !!window.__state.clipboard")

    page.keyboard.press("Escape")
    expect(page.locator("#trim-stage .move-box")).to_have_count(0)
    expect(page.locator("#btn-paste")).to_be_enabled()
    assert _server_clipboard(page)["kind"] == "copy"

    _goto_page_in_step3(page, 1)
    page.keyboard.press("Control+v")
    assert len(_header_xs(page, 2)) == 2


def test_arrow_key_without_selection_bbox_does_nothing(e2e_page, vector_pdf):
    """貼り付け直後のように選択の外接矩形がまだ無い間は、矢印キーを押しても何も起きない
    (TypeError で未処理の例外を出さない)。"""
    page = e2e_page
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    goto_step3(page, vector_pdf)
    _select_header_with_move_tool(page)
    page.evaluate("() => { window.__state.moveSel.bbox = null; }")
    page.keyboard.press("ArrowRight")
    page.wait_for_timeout(500)
    assert errors == []


def test_ctrl_c_in_text_input_is_not_taken(e2e_page, vector_pdf):
    """入力欄にフォーカスがある間の Ctrl+X / Ctrl+C / Ctrl+V は入力欄のもので、要素を
    置き場へ入れも貼りもしない。手順 3 の入力欄として「ページへ移動」の番号欄を使う。"""
    page = e2e_page
    goto_step3(page, vector_pdf)
    _select_header_with_move_tool(page)
    num = page.locator("#pgnav-3 .pj-num")

    num.focus()
    page.keyboard.press("Control+x")
    page.keyboard.press("Control+c")
    assert _server_clipboard(page) is None
    expect(page.locator(_CUT_MARKS)).to_have_count(0)

    # 置き場があっても、入力欄での Ctrl+V は貼らない
    page.click("#btn-copy")
    page.wait_for_function("() => !!window.__state.clipboard")
    num.focus()
    page.keyboard.press("Control+v")
    page.wait_for_timeout(500)
    assert len(_header_xs(page, 1)) == 1


_ZOOM_IN_CLICKS = 6  # 1.25^6 ≈ 3.8 倍。ページが画面より大きくなる


def _zoom_in_and_measure(page, screen, host_sel):
    """手順 `screen` で拡大ボタンを押し、白い土台とページ SVG の大きさ (px) を返す。"""
    for _ in range(_ZOOM_IN_CLICKS):
        page.click(f'[data-screen="{screen}"] .zoom-ctrl [data-zoomact="in"]')
    host = page.locator(host_sel).evaluate(
        "(h) => { const r = h.getBoundingClientRect(); return [r.width, r.height]; }"
    )
    svg = page.locator(f"{host_sel} svg").evaluate(
        "(s) => { const r = s.getBoundingClientRect(); return [r.width, r.height]; }"
    )
    return host, svg


def test_zoomed_page_keeps_white_ground_under_the_whole_svg(e2e_page, vector_pdf):
    """拡大してページが画面より大きくなっても、白い土台がページ全体の下に敷かれる (手順 2・3)。

    土台が画面の高さで止まると、はみ出した所で灰色のキャンバスが透け、PDF の白い矩形だけが浮いて見える。
    """
    page = e2e_page
    goto_step3(page, vector_pdf)
    host, svg = _zoom_in_and_measure(page, 3, "#trim-stage")
    assert host[0] >= svg[0] - 1 and host[1] >= svg[1] - 1

    back_step(page, 2)
    host, svg = _zoom_in_and_measure(page, 2, "#doc-master")
    assert host[0] >= svg[0] - 1 and host[1] >= svg[1] - 1


def _page_element_tags(page):
    return page.evaluate(
        "() => Array.from(document.querySelectorAll('#trim-stage svg [data-el]'))"
        ".map(e => e.tagName.toLowerCase())"
    )


def _wait_page_remounted(page):
    """編集の後、取り直したページの SVG が載るまで待つ。

    編集のあとはページの SVG を捨てて取り直すので、その間は「読み込み中」の表示になり、
    要素は 0 個に見える。待たずに数えると、取り直しが遅いとき (全件実行の負荷など) だけ落ちる。
    """
    expect(page.locator("#trim-stage svg")).to_have_count(1)


def test_delete_region(e2e_page, vector_pdf):
    """「線や図形も消す」のチェックを外すと文字だけを、入れると線や図形も消す。"""
    page = e2e_page
    goto_step3(page, vector_pdf)
    page.click('[data-tool="crop"]')
    expect(page.locator("#crop-opts")).to_be_visible()
    page.uncheck("#crop-all")
    before = _page_element_tags(page)
    rules = [t for t in before if t != "text"]
    assert rules and len(rules) < len(before)

    drag_region(page, 30, 95, 280, 110)  # 罫線だけの所。何も消えず、案内が出る
    expect(page.locator("#toast")).to_contain_text("文字がありません")
    _wait_page_remounted(page)
    assert _page_element_tags(page) == before

    drag_region(page, 30, 30, 280, 175)
    expect(page.locator("#trim-stage svg text")).to_have_count(0)
    _wait_page_remounted(page)
    assert _page_element_tags(page) == rules

    page.check("#crop-all")
    drag_region(page, 30, 30, 280, 175)
    expect(page.locator("#trim-stage svg [data-el]")).to_have_count(0)
    _wait_page_remounted(page)
    assert _page_element_tags(page) == []

    drag_region(page, 30, 30, 280, 175)
    expect(page.locator("#toast")).to_contain_text("消せるものがありません")


def test_delete_region_leaves_rules_outside(e2e_page, vector_pdf):
    """最初から線も消す。範囲からはみ出す線は囲んだ分だけ消え、切れない枠線は残して知らせる。"""
    page = e2e_page
    goto_step3(page, vector_pdf)
    page.click('[data-tool="crop"]')
    expect(page.locator("#crop-all")).to_be_checked()
    drag_region(page, 100, 90, 200, 110)  # 横線 (x 40..260) の真ん中
    expect(page.locator("#trim-stage svg line[data-el]")).to_have_count(2)
    ends = page.locator("#trim-stage svg line[data-el]").evaluate_all(
        "els => els.map(e => [e.x1.baseVal.value, e.x2.baseVal.value])"
    )
    for got, want in zip(sorted(ends), [[40, 100], [200, 260]]):
        assert got == pytest.approx(want, abs=1.5)

    page.click('[data-tool="border"]')
    drag_region(page, 150, 20, 250, 60)
    expect(page.locator("#trim-stage .border-box")).to_have_count(1)
    page.click('[data-tool="crop"]')
    drag_region(page, 200, 10, 280, 40)
    expect(page.locator("#toast")).to_contain_text("切れないものは残しました")


# ── 書き出しの形式 (SVG / PDF) ──

_MANY_PAGES = 22  # PDF 書き出しの 1 回の送信 (20 ページ) を超え、2 回に分かれるページ数


@pytest.fixture(scope="module")
def many_page_pdf(tmp_path_factory):
    """各ページに「Page n」を置いた 22 ページの PDF。ページ指定と送信の分割を確かめる。"""
    path = tmp_path_factory.mktemp("many-pages") / "many_pages.pdf"
    doc = pymupdf.open()
    for n in range(1, _MANY_PAGES + 1):
        pg = doc.new_page(width=300, height=200)
        pg.insert_text((50, 50), f"Page {n}", fontsize=14)
    doc.save(str(path))
    doc.close()
    return path


def _log_rpc_calls(page):
    """`rpc` を包み、呼んだメソッドと引数を `window.__rpcCalls` に記録する。"""
    page.evaluate("""() => {
        const w = window;
        w.__rpcCalls = [];
        const orig = w.rpc;
        w.rpc = function (method, args) {
            w.__rpcCalls.push({ method, args });
            return orig(method, args);
        };
    }""")


def _pdf_page_texts(path):
    """書き出した PDF の各ページの文字。"""
    with pymupdf.open(str(path)) as doc:
        return [pg.get_text().strip() for pg in doc]


def _download_pdf(page):
    download = _export(page)
    path = download.path()
    assert Path(path).read_bytes()[:4] == b"%PDF"
    return download.suggested_filename, path


def test_pdf_export_all_pages_uses_default_name(e2e_page, many_page_pdf):
    """PDF を選ぶと文言が PDF 用に替わり、全ページを 1 個の PDF に既定の名前で保存する。"""
    page = e2e_page
    _goto_step4(page, many_page_pdf)
    expect(page.locator("#exp-format [data-format]")).to_have_count(2)
    expect(page.locator('#exp-format [data-format="svg"]')).to_have_attribute(
        "aria-pressed", "true"
    )
    expect(page.locator("#exp-name")).to_have_value("many_pages")

    page.click('#exp-format [data-format="pdf"]')
    expect(page.locator('#exp-format [data-format="pdf"]')).to_have_attribute(
        "aria-pressed", "true"
    )
    expect(page.locator("#step4-label")).to_have_text("PDFに書き出す")
    expect(page.locator("#export-title")).to_have_text("PDF に書き出す")
    expect(page.locator("#btn-export")).to_have_text("PDFに書き出す")
    expect(page.locator("#nav-hint")).to_contain_text(
        f"{_MANY_PAGES} ページを 1 個の PDF に保存します"
    )
    expect(page.locator("#exp-name")).to_be_visible()
    expect(page.locator("#exp-name")).to_have_value("many_pages_抽出")

    _log_rpc_calls(page)
    name, path = _download_pdf(page)
    assert name == "many_pages_抽出.pdf"
    texts = _pdf_page_texts(path)
    assert texts == [f"Page {n}" for n in range(1, _MANY_PAGES + 1)]
    adds = page.evaluate(
        "() => window.__rpcCalls.filter(c => c.method === 'exportPdfAdd')"
        ".map(c => [c.args.items.length, !!c.args.last])"
    )
    assert adds == [[20, False], [2, True]]
    expect(page.locator("#toast")).to_contain_text("1個のPDF")


def test_pdf_export_of_a_range_with_a_typed_name(e2e_page, many_page_pdf):
    page = e2e_page
    _goto_step4(page, many_page_pdf)
    page.click('#exp-format [data-format="pdf"]')
    page.click("#exp-spec-btn")
    page.fill("#exp-spec", "1, 3-5")
    expect(page.locator("#nav-hint")).to_contain_text(
        "4 ページを 1 個の PDF に保存します"
    )
    page.fill("#exp-name", "月報まとめ")
    name, path = _download_pdf(page)
    assert name == "月報まとめ.pdf"
    assert _pdf_page_texts(path) == ["Page 1", "Page 3", "Page 4", "Page 5"]

    # 形式を切り替えると、名前は既定に戻る
    page.click('#exp-format [data-format="svg"]')
    page.click('#exp-format [data-format="pdf"]')
    expect(page.locator("#exp-name")).to_have_value("many_pages_抽出")
    page.click("#exp-page")  # 表示中のページのみ
    name, path = _download_pdf(page)
    assert name == "many_pages_抽出.pdf"
    assert _pdf_page_texts(path) == ["Page 1"]


def test_pdf_name_follows_the_source_file_after_removal(
    e2e_page, vector_pdf, many_page_pdf
):
    """先頭の元ファイルを外し、同じ番号に別の元ファイルが来たら、名前の既定値もそれに替わる。"""
    page = e2e_page
    _goto_step4(page, vector_pdf, many_page_pdf)
    page.click('#exp-format [data-format="pdf"]')
    page.click("#exp-page")
    expect(page.locator("#exp-name")).to_have_value("vector_sample_抽出")

    page.click('#stepbar .step[data-step="1"]')
    on_step(page, 1)
    page.locator("[data-removefile]").first.click()
    expect(page.locator("#filelist-count")).to_contain_text("1 ファイル")
    next_step(page, 2)
    next_step(page, 3)
    next_step(page, 4)
    page.click("#exp-page")
    expect(page.locator("#exp-name")).to_have_value("many_pages_抽出")


def test_pdf_export_of_two_sources_is_a_zip(e2e_page, vector_pdf, many_page_pdf):
    """元が 2 本なら名前の入力欄を出さず、元ごとの PDF を pdf_export.zip にまとめる。"""
    page = e2e_page
    _goto_step4(page, vector_pdf, many_page_pdf)
    page.click('#exp-format [data-format="pdf"]')
    expect(page.locator("#exp-name")).to_be_hidden()
    expect(page.locator("#exp-name-hint")).to_have_text(
        "元ファイル名_抽出.pdf（元が複数なら pdf_export.zip にまとめます）"
    )
    expect(page.locator("#nav-hint")).to_contain_text(
        "2 個の PDF を zip にまとめて保存します"
    )
    download = _export(page)
    assert download.suggested_filename == "pdf_export.zip"
    with zipfile.ZipFile(download.path()) as z:
        assert sorted(z.namelist()) == [
            "many_pages_抽出.pdf",
            "vector_sample_抽出.pdf",
        ]


def test_pdf_export_failure_aborts_the_job(e2e_page, many_page_pdf):
    """途中で失敗したら仕事を捨ててから失敗を知らせ、ボタンを押せる状態へ戻す。"""
    page = e2e_page
    _goto_step4(page, many_page_pdf)
    page.click('#exp-format [data-format="pdf"]')
    page.evaluate("""() => {
        const w = window;
        w.__rpcCalls = [];
        const orig = w.rpc;
        w.rpc = function (method, args) {
            w.__rpcCalls.push({ method, args });
            if (method === "exportPdfAdd") return Promise.reject(new Error("PDF 失敗テスト"));
            return orig(method, args);
        };
    }""")
    page.click("#btn-export")
    expect(page.locator("#toast")).to_contain_text("PDF 失敗テスト")
    expect(page.locator("#btn-export")).to_be_enabled()
    methods = page.evaluate("() => window.__rpcCalls.map(c => c.method)")
    assert methods == ["exportPdfBegin", "exportPdfAdd", "exportPdfAbort"]


def test_switching_back_to_svg_exports_svg_as_before(e2e_page, many_page_pdf):
    """PDF から SVG に戻すと、文言も書き出しも今までどおり (ZIP の名前も変わらない)。"""
    page = e2e_page
    _goto_step4(page, many_page_pdf)
    page.click('#exp-format [data-format="pdf"]')
    page.click('#exp-format [data-format="svg"]')
    expect(page.locator("#step4-label")).to_have_text("SVGに書き出す")
    expect(page.locator("#export-title")).to_have_text("SVG に書き出す")
    expect(page.locator("#btn-export")).to_have_text("SVGに書き出す")
    expect(page.locator("#exp-name")).to_have_value("many_pages")
    expect(page.locator("#exp-name-suffix")).to_have_text(
        "_p1.svg, _p2.svg …（ZIP は _svg.zip）"
    )
    page.click("#exp-spec-btn")
    page.fill("#exp-spec", "1-2")
    expect(page.locator("#nav-hint")).to_contain_text(
        "2 個の SVG を zip にまとめて保存します"
    )
    download = _export(page)
    assert download.suggested_filename == "many_pages_svg.zip"
    with zipfile.ZipFile(download.path()) as z:
        assert sorted(z.namelist()) == ["many_pages_p1.svg", "many_pages_p2.svg"]


def test_svg_export_uses_the_typed_name(e2e_page, many_page_pdf):
    """SVG も名前を決められる。1 個ならその名前、2 個以上なら ZIP と中の SVG の前半になる。"""
    page = e2e_page
    _goto_step4(page, many_page_pdf)
    name, suffix = page.locator("#exp-name"), page.locator("#exp-name-suffix")
    page.click("#exp-spec-btn")
    page.fill("#exp-spec", "1-2")
    name.fill("月報")
    # ページ指定を打ち直す途中 (対象 0 件) を通っても、名前は残る
    page.fill("#exp-spec", "1-")
    expect(name).to_be_hidden()
    page.fill("#exp-spec", "1-3")
    expect(name).to_have_value("月報")
    dl = _export(page)
    assert dl.suggested_filename == "月報_svg.zip"
    with zipfile.ZipFile(dl.path()) as z:
        assert z.namelist() == ["月報_p1.svg", "月報_p2.svg", "月報_p3.svg"]

    # 1 個に替わると欄の意味が変わるので、既定に戻る
    page.click("#exp-page")
    expect(name).to_have_value("many_pages_p1")
    expect(suffix).to_have_text(".svg")
    assert _export(page).suggested_filename == "many_pages_p1.svg"
    name.fill("表紙/案.svg")
    assert _export(page).suggested_filename == "表紙_案.svg"
    # 書き換えた名前はページを移っても残り、書き換えていなければページに付いていく
    page.evaluate("() => { window.__state.page = 1; }")
    page.click("#exp-page")  # 書き出しの欄を描き直す
    expect(name).to_have_value("表紙/案.svg")
    page.click("#exp-all")
    page.click("#exp-page")
    expect(name).to_have_value("many_pages_p2")


def test_split_zip_keeps_the_typed_name(e2e_page, many_page_pdf):
    """1 回に送れる量を超えて ZIP が分かれても、番号の前は入れた名前になる。"""
    page = e2e_page
    _goto_step4(page, many_page_pdf)
    page.click("#exp-spec-btn")
    page.fill("#exp-spec", "1-2")
    page.fill("#exp-name", "月報")
    page.evaluate("""() => {
        const orig = window.rpc;
        window.rpc = async (method, args) => {
            const r = await orig(method, args);
            if (method === "exportSvg") { r.svg += "<!--" + "x".repeat(5e6) + "-->"; }
            return r;
        };
    }""")
    names = []
    page.on("download", lambda d: names.append(d.suggested_filename))
    page.click("#btn-export")
    expect(page.locator("#toast")).to_contain_text("2 ファイルに分けて", timeout=60_000)
    page.wait_for_timeout(500)
    assert sorted(names) == ["月報_svg_1.zip", "月報_svg_2.zip"]


def test_svg_name_input_is_hidden_for_two_sources(e2e_page, vector_pdf, many_page_pdf):
    page = e2e_page
    _goto_step4(page, vector_pdf, many_page_pdf)
    expect(page.locator("#exp-name")).to_be_hidden()
    expect(page.locator("#exp-name-hint")).to_have_text(
        "元ファイル名_p1.svg, _p2.svg …（svg_export.zip にまとめます）"
    )
    assert _export(page).suggested_filename == "svg_export.zip"


def test_gray_export_uses_the_typed_name(e2e_page, stewardship_pdf):
    """図だけの書き出しでも名前を決められ、「採用した図」の一覧もその名前になる。"""
    page = e2e_page
    load(page, stewardship_pdf, gray=True)
    page.click("#btn-next")
    expect(page.locator("#exp-num")).to_have_text("1", timeout=15_000)
    page.fill("#exp-name", "図A")
    row = page.locator("#fig-selist .serow .fn")
    expect(row).to_have_text("図A.svg")
    assert _export(page).suggested_filename == "図A.svg"
    # 図を 1 つ足すと 2 個になり、前半だけを決める欄に替わる
    page.evaluate("""() => {
        const S = window.__state, k = Object.keys(S.figSel).find((k) => S.figSel[k].length);
        S.figSel[k].push({ x: 10, y: 10, w: 40, h: 40 });
    }""")
    page.click('#exp-modes-gray [data-mode="all"]')  # 書き出しの欄を描き直す
    expect(page.locator("#exp-name")).to_have_value("stewardship_sample")
    page.fill("#exp-name", "図B")
    expect(row).to_have_text(["図B_p2_fig1_gray.svg", "図B_p2_fig2_gray.svg"])
    dl = _export(page)
    assert dl.suggested_filename == "図B_gray_svg.zip"
    with zipfile.ZipFile(dl.path()) as z:
        assert z.namelist() == ["図B_p2_fig1_gray.svg", "図B_p2_fig2_gray.svg"]


def test_gray_mode_hides_format_and_exports_svg(e2e_page, stewardship_pdf):
    """グレーモードでは形式の切り替えを隠して SVG で書き出し、通常モードへ戻ると PDF の
    選択が残る。"""
    page = e2e_page
    _goto_step4(page, stewardship_pdf)
    page.click('#exp-format [data-format="pdf"]')
    expect(page.locator("#btn-export")).to_have_text("PDFに書き出す")

    for step in (3, 2, 1):
        back_step(page, step)
    page.check("#mode-gray")
    page.click("#btn-next")
    expect(page.locator("#exp-num")).to_have_text("1", timeout=15_000)
    expect(page.locator("#step4-label")).to_have_text("図をモノクロで書き出す")
    expect(page.locator("#export-title")).to_have_text("図をモノクロで書き出す")
    expect(page.locator("#exp-format")).to_be_hidden()
    expect(page.locator("#btn-export")).to_have_text("SVGに書き出す")
    expect(page.locator("#exp-name")).to_have_value("stewardship_sample_p2_fig1_gray")
    expect(page.locator("#fig-selist .serow")).to_contain_text(
        "stewardship_sample_p2_fig1_gray.svg"
    )
    assert _export(page).suggested_filename == "stewardship_sample_p2_fig1_gray.svg"

    back_step(page, 1)
    page.check("#mode-normal")
    next_step(page, 2)
    next_step(page, 3)
    next_step(page, 4)
    expect(page.locator("#exp-format")).to_be_visible()
    expect(page.locator('#exp-format [data-format="pdf"]')).to_have_attribute(
        "aria-pressed", "true"
    )
    expect(page.locator("#btn-export")).to_have_text("PDFに書き出す")


def _has_saturated_color(svg):
    """SVG の `#rrggbb` に、R・G・B が揃っていない色があるか。"""
    return any(
        not (c[0:2] == c[2:4] == c[4:6])
        for c in re.findall(r"#([0-9a-fA-F]{6})\b", svg)
    )


def test_export_gray_checkbox(e2e_page, stewardship_pdf):
    """手順 4 のチェックで SVG も PDF も `_gray` の名前になり、手順 3 へ戻るとカラーに戻る。"""
    page = e2e_page
    _goto_step4(page, stewardship_pdf)
    box = page.locator("#exp-gray-check")
    expect(box).to_be_visible()
    box.check()  # 複数ページの案内は、カラーの案内に `_gray` を挟んだ形
    expect(page.locator("#exp-name-suffix")).to_have_text(
        "_p1_gray.svg, _p2_gray.svg …（ZIP は _gray_svg.zip）"
    )
    box.uncheck()
    page.click("#exp-spec-btn")
    page.fill("#exp-spec", "2")
    plain = _export(page)
    assert plain.suggested_filename == "stewardship_sample_p2.svg"
    assert _has_saturated_color(Path(plain.path()).read_text(encoding="utf-8"))

    box.check()
    expect(page.locator("#exp-name")).to_have_value("stewardship_sample_p2_gray")
    gray = _export(page)
    assert gray.suggested_filename == "stewardship_sample_p2_gray.svg"
    assert not _has_saturated_color(Path(gray.path()).read_text(encoding="utf-8"))

    page.click('#exp-format [data-format="pdf"]')
    expect(page.locator("#exp-name")).to_have_value("stewardship_sample_抽出_gray")
    name, _path = _download_pdf(page)
    assert name == "stewardship_sample_抽出_gray.pdf"

    back_step(page, 3)
    page.click('#pagenav-3 .pg-row2[data-g="1"]')
    expect(page.locator("#pgnav-3 .pj-num")).to_have_value("2")
    svg = page.locator("#trim-stage svg").evaluate("el => el.outerHTML")
    assert _has_saturated_color(svg)
    next_step(page, 4)
    expect(box).to_be_checked()


def test_export_gray_checkbox_is_hidden_in_figure_mode(e2e_page, stewardship_pdf):
    page = e2e_page
    load(page, stewardship_pdf, gray=True)
    page.click("#btn-next")
    expect(page.locator("#exp-num")).to_have_text("1", timeout=15_000)
    expect(page.locator("#exp-gray")).to_be_hidden()


# ── 並んだ欄の枠の高さ ──


def _heights(page, *selectors):
    return [page.locator(s).bounding_box()["height"] for s in selectors]


def _assert_same_height(page, *selectors):
    hs = _heights(page, *selectors)
    assert max(hs) - min(hs) <= 1, dict(zip(selectors, hs))


def _ink_center(page, selector):
    """欄の中の文字の、画面上の縦の中心。欄の中の文字の位置は DOM から取れないので画像で測る。"""
    b = page.locator(selector).bounding_box()
    edge = 4  # 枠と角丸を除く
    box = (
        round(b["x"]) + edge,
        round(b["y"]) + edge,
        round(b["x"] + b["width"]) - edge,
        round(b["y"] + b["height"]) - edge,
    )
    im = Image.open(io.BytesIO(page.screenshot())).convert("L").crop(box)
    bg = im.getpixel((0, 0))
    ink = im.point(lambda v: 255 if abs(v - bg) > 25 else 0).getbbox()
    assert ink, selector
    return box[1] + (ink[1] + ink[3]) / 2


def _assert_same_ink(page, *selectors, tol=1):
    ys = [_ink_center(page, s) for s in selectors]
    assert max(ys) - min(ys) <= tol, dict(zip(selectors, ys))


def test_dict_inputs_keep_their_text_at_the_same_height(e2e_page):
    """「元の語」と「置換後」の文字は、空のとき (薄い案内) も 1 行のときも同じ高さに並ぶ。"""
    page = e2e_page
    _goto_dict(page)
    for word in ("", "銘柄"):
        page.fill("#dict-src", word)
        page.fill("#dict-tgt", word)
        page.locator("#dict-tgt").blur()
        _assert_same_ink(page, "#dict-src", "#dict-tgt")
    # 改行した語も、固まりごと中央に置く
    page.fill("#dict-tgt", "銘柄\n銘柄\n銘柄")
    page.locator("#dict-tgt").blur()
    _assert_same_ink(page, "#dict-src", "#dict-tgt", tol=2)


def test_join_badge_stays_on_one_line(e2e_page):
    """「連結」の印は、語の長さによらず途中で折れない。"""
    page = e2e_page
    goto_step3(page, FIXTURE)
    page.click("#btn-back")
    words = ["Maturity Date", "Principal Amount", "% of Net Assets", "Fair Value US$"]
    for w in words:
        page.evaluate(
            "(w) => window.rpc('dictAdd', {source: w, target: '訳', joined: true})", w
        )
    page.click('[data-tab="dict"]')
    page.fill("#dict-src", "Coupon Rate")  # 画面から足して一覧を描き直させる
    page.fill("#dict-tgt", "クーポン")
    page.click("#dict-add")
    badges = page.locator("#dict-rows .join-badge")
    expect(badges).to_have_count(len(words))
    # 追加の後に一覧がもう一度描き直されるので、要素を取るのと測るのを 1 回で済ませる
    lines = page.evaluate(
        """() => Array.from(document.querySelectorAll('#dict-rows .join-badge'))
            .map((b) => b.getClientRects().length)"""
    )
    assert lines == [1] * len(words)
    # 次の行へ送られた印は、語の左端に揃う
    off = page.evaluate(
        """() => Array.from(document.querySelectorAll('#dict-rows .join-badge')).map((b) => {
            const s = b.parentElement.getBoundingClientRect(), r = b.getBoundingClientRect();
            return r.top > s.top + 8 ? Math.abs(r.left - s.left) : 0; })"""
    )
    assert max(off) <= 1, off


def test_number_inputs_match_neighbour_height(e2e_page, vector_pdf):
    """数値の欄は、余白と枠の分だけ隣より高くならない。"""
    page = e2e_page
    goto_step3(page, vector_pdf)
    _assert_same_height(page, "#pgnav-3 .pj-file", "#pgnav-3 .pj-num")
    _assert_same_ink(page, "#pgnav-3 .pj-file", "#pgnav-3 .pj-num", "#pgnav-3 .pj-go")
    page.click('[data-tool="border"]')
    _assert_same_height(page, "#border-color", "#border-width")
    page.click('[data-tool="move"]')
    page.locator("#trim-stage svg [data-el]", has_text="Header A").first.click()
    expect(page.locator("#te-size")).to_be_visible()  # 選択の応答を待つ
    _assert_same_ink(page, "#scale-w", "#scale-h")
    _assert_same_height(page, "#te-size-mode", "#te-size")
    expect(page.locator('label[for="te-family"]')).to_have_text("フォント")
    page.click("#btn-next")
    page.click("#exp-spec-btn")
    _assert_same_height(page, "#exp-file", "#exp-spec")
    page.fill("#exp-spec", "123")
    page.locator("#exp-spec").blur()
    _assert_same_ink(page, "#exp-file", "#exp-spec")
    radius = "(e) => getComputedStyle(e).borderTopLeftRadius"
    assert page.locator("#exp-file").evaluate(radius) == "8px"
    assert page.locator("#exp-spec").evaluate(radius) == "8px"


# ── 「選んで編集」のクリックでの選択 ──


def test_click_selects_one_and_drag_moves_it(e2e_page, vector_pdf):
    page = e2e_page
    goto_step3(page, vector_pdf)
    page.click('[data-tool="move"]')
    _by_text(page, "Header A").click()
    _wait_sel(page, 1)
    [el_id] = _sel_ids(page)
    x0 = _el_x(page, el_id)
    expect(page.locator("#btn-deletesel")).to_be_enabled()
    drag_move_box(page, 40)
    assert _wait_el_x(page, el_id, x0, changed=True) > x0
    page.keyboard.press("Control+z")
    _wait_el_x(page, el_id, x0, changed=False)
    _wait_sel(page, 1)  # Undo のあとも選んだまま
    assert _sel_ids(page) == [el_id]
    # 別の文字のクリックは選び直し、空白のクリックは解除
    _by_text(page, "Value 123").click()
    page.wait_for_function(
        "(id) => (window.__state.moveSel || { elIds: [id] }).elIds[0] !== id", arg=el_id
    )
    assert len(_sel_ids(page)) == 1
    page.mouse.click(*page_to_client(page, 280, 10))
    _wait_sel(page, 0)


def test_modifier_click_adds_and_removes(e2e_page, vector_pdf):
    page = e2e_page
    goto_step3(page, vector_pdf)
    page.click('[data-tool="move"]')
    a, b = _by_text(page, "Header A").bounding_box(), _by_text(page, "Value 123")
    _by_text(page, "Header A").click()
    b.click(modifiers=["Control"])  # 応答を待たずに続けて押しても、先の分が落ちない
    _wait_sel(page, 2)
    # 枠の中の 1 つを Shift+クリックで外す
    page.keyboard.down("Shift")
    page.mouse.click(a["x"] + a["width"] / 2, a["y"] + a["height"] / 2)
    page.keyboard.up("Shift")
    _wait_sel(page, 1)
    assert _sel_ids(page) == [int(b.get_attribute("data-el"))]


def test_click_inside_the_frame_picks_the_element_below(e2e_page, vector_pdf):
    page = e2e_page
    goto_step3(page, vector_pdf)
    page.click('[data-tool="move"]')
    _by_text(page, "Header A").click()
    _by_text(page, "Value 123").click(modifiers=["Control"])
    _wait_sel(page, 2)
    a, b = (_by_text(page, t).bounding_box() for t in ("Header A", "Value 123"))
    gap = (a["x"] + 5, (a["y"] + a["height"] + b["y"]) / 2)
    page.mouse.click(*gap)  # すき間のクリックでは、選択を保つ
    page.wait_for_timeout(200)
    assert len(_sel_ids(page)) == 2
    page.mouse.click(a["x"] + a["width"] / 2, a["y"] + a["height"] / 2)
    _wait_sel(page, 1)
    assert _sel_ids(page) == [int(_by_text(page, "Header A").get_attribute("data-el"))]


def test_page_wide_background_counts_as_blank(e2e_page, tmp_path):
    """ページ全体を覆う背景は、クリックでは選ばない (枠が全面に出て解けなくなるため)。"""
    doc = pymupdf.open()
    pg = doc.new_page(width=300, height=200)
    pg.draw_rect((0, 0, 300, 200), color=None, fill=(1, 1, 0.9))
    pg.insert_text((60, 90), "Alpha", fontsize=14)
    pdf = tmp_path / "bg.pdf"
    doc.save(pdf)
    doc.close()
    page = e2e_page
    goto_step3(page, pdf)
    page.click('[data-tool="move"]')
    page.mouse.click(*page_to_client(page, 220, 160))
    page.wait_for_timeout(200)
    assert _sel_ids(page) == []
    _by_text(page, "Alpha").click()
    _wait_sel(page, 1)
    page.mouse.click(*page_to_client(page, 220, 160))
    _wait_sel(page, 0)
    # 手ブレはクリックとみなす。細長いドラッグはクリックにしない
    r = _by_text(page, "Alpha").bounding_box()
    x, y = r["x"] + 10, r["y"] + r["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 3, y + 1)
    page.mouse.up()
    _wait_sel(page, 1)
    page.keyboard.press("Escape")
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 25, y, steps=4)
    page.mouse.up()
    page.wait_for_timeout(200)
    assert _sel_ids(page) == []


def test_delete_button_follows_the_page(e2e_page, vector_two_page_pdf):
    """選んだままページを移ると、前のページの選択では削除できない。"""
    page = e2e_page
    goto_step3(page, vector_two_page_pdf)
    page.click('[data-tool="move"]')
    _by_text(page, "Header A").click()
    _wait_sel(page, 1)
    expect(page.locator("#btn-deletesel")).to_be_enabled()
    page.click('#pgnav-3 [data-pj="next"]')
    expect(page.locator("#btn-deletesel")).to_be_disabled()


def test_additive_drag_keeps_the_selection(e2e_page, vector_pdf):
    page = e2e_page
    goto_step3(page, vector_pdf)
    page.click('[data-tool="move"]')
    _by_text(page, "Header A").click()
    _wait_sel(page, 1)
    r = _by_text(page, "Value 123").bounding_box()
    page.keyboard.down("Shift")
    drag_px(
        page, r["x"] - 6, r["y"] - 3, r["x"] + r["width"] + 6, r["y"] + r["height"] + 3
    )
    page.keyboard.up("Shift")
    _wait_sel(page, 2)


def test_click_without_a_tool_selects_for_editing(e2e_page, vector_pdf):
    """道具を選んでいなくても、要素のクリック 1 回で「選んで編集」に替わって選べる。"""
    page = e2e_page
    goto_step3(page, vector_pdf)
    page.mouse.click(*page_to_client(page, 280, 10))  # 空白では替わらない
    page.wait_for_timeout(200)
    _expect_no_tool(page)
    _by_text(page, "Header A").click()
    _wait_sel(page, 1)
    expect(page.locator('[data-tool="move"]')).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#trim-stage .sel-box")).to_have_count(0)
    expect(page.locator("#te-text")).to_have_value("Header A")


# ── 手順 3 の右のパネル: 選んだものに合わせて替わる ──


@pytest.mark.parametrize("leave", ["#btn-paste", '[data-tool="crop"]'])
def test_typed_cover_text_is_kept_when_leaving_the_tool(e2e_page, vector_pdf, leave):
    """追加した文字を書き直してすぐ貼り付けや別の道具を押しても、書き直しは消えない。"""
    page = e2e_page
    goto_step3(page, vector_pdf)
    _by_text(page, "Header A").click()
    _wait_sel(page, 1)
    page.click("#btn-copy")
    expect(page.locator("#btn-paste")).to_be_visible()
    _place_cover(page, "one")
    page.locator("#trim-stage .cover-box").click()
    page.fill("#cover-text", "two")
    page.click(leave)
    expect(page.locator("#trim-stage svg")).to_contain_text("two")


@pytest.mark.parametrize("then", ["click", "drag"])
@pytest.mark.parametrize("kind", ["cover", "border"])
def test_blank_press_confirms_what_was_typed(e2e_page, vector_pdf, kind, then):
    """欄を書き換えてページの空いた所を押すと、書き換えが確定する。続けて引けば、次の 1 つも置ける。"""
    page = e2e_page
    goto_step3(page, vector_pdf)
    if kind == "cover":
        _place_cover(page, "one")
        field, before, items, key = "#cover-text", "one", _covers, "text"
    else:
        _place_border(page)
        field, before, items, key = "#border-width", 2, _borders, "width"
    page.locator(f"#trim-stage .{kind}-box").click()
    page.fill(field, "7")
    want = ["7" if kind == "cover" else 7]
    if then == "click":
        page.mouse.click(*page_to_client(page, 280, 10))
    else:
        drag_region(page, 200, 10, 280, 35)
        want.append(before)  # 次に置く値は、選んでいた物の書き換えに引きずられない
    expect(page.locator(f"#trim-stage .{kind}-box")).to_have_count(len(want))
    page.wait_for_timeout(500)
    assert [i[key] for i in items(page)] == want


def _delay_send(page, method):
    """`method` の送信を遅らせる。後から送った RPC が先にサーバへ届く、遅い PC の順を作る。"""
    page.evaluate(
        """(method) => {
            const real = window.fetch;
            window.fetch = async (url, opts) => {
                const body = String(opts && opts.body);
                if (body.includes(`"${method}"`)) { await new Promise((r) => setTimeout(r, 300)); }
                return real(url, opts);
            };
        }""",
        method,
    )


@pytest.mark.parametrize("button", ["#btn-deletesel", "#trim-dyn [data-del]"])
@pytest.mark.parametrize("kind", ["cover", "border"])
def test_delete_right_after_typing_does_not_fail(e2e_page, vector_pdf, kind, button):
    """欄を書き換えてすぐ「削除」を押しても、消したものへの更新が後から飛んで失敗を出さない。"""
    page = e2e_page
    goto_step3(page, vector_pdf)
    if kind == "cover":
        _place_cover(page, "one")
    else:
        _place_border(page)
    page.locator(f"#trim-stage .{kind}-box").click()
    _delay_send(page, "updateCover" if kind == "cover" else "updateBorder")
    page.fill("#cover-text" if kind == "cover" else "#border-width", "7")
    page.click(button)
    expect(page.locator(f"#trim-stage .{kind}-box")).to_have_count(0)
    page.wait_for_timeout(500)
    expect(page.locator("#toast.on")).to_have_count(0)


@pytest.mark.parametrize("kind", ["cover", "border"])
def test_undo_right_after_typing_takes_back_the_typing(e2e_page, vector_pdf, kind):
    """欄を書き換えてすぐ「元に戻す」を押すと、置いた操作でなく、書き換えが戻る。"""
    page = e2e_page
    goto_step3(page, vector_pdf)
    if kind == "cover":
        _place_cover(page, "one")
        field, items, key, before = "#cover-text", _covers, "text", "one"
    else:
        _place_border(page)
        field, items, key, before = "#border-width", _borders, "width", 2
    page.locator(f"#trim-stage .{kind}-box").click()
    _delay_send(page, "updateCover" if kind == "cover" else "updateBorder")
    page.fill(field, "7")
    page.click("#btn-undo")
    page.wait_for_timeout(1000)
    assert [i[key] for i in items(page)] == [before]
    expect(page.locator("#toast.on")).to_have_count(0)


def test_box_off_right_after_typing_into_an_empty_cover(e2e_page, vector_pdf):
    """空欄だった文字に打ってすぐ「背景を四角で隠す」を外しても、空欄とみなして断らない。"""
    page = e2e_page
    goto_step3(page, vector_pdf)
    page.click('[data-tool="cover"]')
    drag_region(page, *_PLACE)
    page.locator("#trim-stage .cover-box").click()
    _delay_send(page, "updateCover")
    page.fill("#cover-text", "7")
    page.click("#cover-box")
    page.wait_for_timeout(1000)
    assert [(c["text"], c["coverBox"]) for c in _covers(page)] == [("7", False)]
    expect(page.locator("#toast.on")).to_have_count(0)


def test_undo_right_after_an_arrow_key_takes_back_the_move(e2e_page, vector_pdf):
    page = e2e_page
    goto_step3(page, vector_pdf)
    _place_border(page)
    page.click('[data-tool="border"]')  # 道具をやめて「選んで編集」に戻す
    before = _by_text(page, "Header A").bounding_box()
    _by_text(page, "Header A").click()
    _wait_sel(page, 1)
    _delay_send(page, "moveElements")
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowRight")
    page.keyboard.press("Control+z")
    page.keyboard.press("Control+z")
    page.wait_for_timeout(1000)
    assert len(_borders(page)) == 1  # 移動より前に置いた枠線は残る
    assert _by_text(page, "Header A").bounding_box() == before


def test_undo_right_after_delete_takes_back_the_delete(e2e_page, vector_pdf):
    page = e2e_page
    goto_step3(page, vector_pdf)
    _place_border(page)
    page.locator("#trim-stage .border-box").click()
    _delay_send(page, "applyDelete")
    page.click("#btn-deletesel")
    page.keyboard.press("Control+z")
    page.wait_for_timeout(1000)
    assert len(_borders(page)) == 1


def test_panel_drops_the_old_form_while_the_next_page_loads(
    e2e_page, vector_two_page_pdf
):
    page = e2e_page
    goto_step3(page, vector_two_page_pdf)
    _by_text(page, "Header A").click()
    _wait_sel(page, 1)
    _slow_rpc(page, "pageSvg")
    page.click('#pgnav-3 [data-pj="next"]')
    expect(page.locator("#trim-dyn")).to_be_visible(timeout=1000)
    assert _shown(page, *_SEL_PARTS) == []


def _shown(page, *ids):
    """`ids` のうち、見えているもの。"""
    return [i for i in ids if page.locator(f"#{i}").is_visible()]


_ACTS = ("btn-cut", "btn-copy", "btn-turn", "btn-deletesel")
_SEL_PARTS = ("sel-head", "sel-acts", "textedit-opts", "scale-opts", "te-foot")


def test_panel_starts_with_the_edits_of_the_page(e2e_page, vector_pdf):
    """手順 3 を開いた直後は、道具なし・編集の一覧・閉じた使い方だけ。"""
    page = e2e_page
    goto_step3(page, vector_pdf)
    _expect_no_tool(page)
    assert _shown(page, *_SEL_PARTS, "btn-paste") == []
    expect(page.locator("#trim-dyn")).to_be_visible()
    expect(page.locator("#howto li").first).to_be_hidden()
    page.click("#howto summary")
    page.click('[data-tool="border"]')
    drag_region(page, 180, 20, 250, 60)
    expect(page.locator('#trim-dyn [data-kind="border"]')).to_have_count(1)
    expect(page.locator("#howto li").first).to_be_visible()  # 編集しても閉じない


def test_panel_follows_what_is_selected(e2e_page, vector_pdf):
    page = e2e_page
    goto_step3(page, vector_pdf)
    _by_text(page, "Header A").click()
    _wait_sel(page, 1)
    expect(page.locator("#sel-head")).to_have_text("選んだ文字")
    assert _shown(page, *_SEL_PARTS) == list(_SEL_PARTS)
    assert _shown(page, *_ACTS) == list(_ACTS)
    assert _shown(page, "trim-dyn", "howto") == []
    _by_text(page, "Value 123").click(modifiers=["Control"])
    _wait_sel(page, 2)
    expect(page.locator("#sel-head")).to_have_text("選んだもの（2 個）")
    assert _shown(page, *_SEL_PARTS) == ["sel-head", "sel-acts", "scale-opts"]
    page.keyboard.press("Escape")
    assert _shown(page, *_SEL_PARTS, "trim-dyn") == ["trim-dyn"]


def test_apply_button_is_visible_without_scrolling(e2e_page, resize, vector_pdf):
    """ノート PC の低い画面でも、適用のボタンはスクロールせずに押せる。"""
    page = e2e_page
    resize(1366, 650)
    goto_step3(page, vector_pdf)
    _by_text(page, "Header A").click()
    _wait_sel(page, 1)
    btn = page.locator("#te-apply-one").bounding_box()
    assert btn["y"] + btn["height"] <= page.locator(".footer").bounding_box()["y"]


def test_placed_border_shows_only_delete(e2e_page, vector_pdf):
    page = e2e_page
    goto_step3(page, vector_pdf)
    _place_border(page)
    page.locator("#trim-stage .border-box").click()
    expect(page.locator("#btn-deletesel")).to_be_enabled()
    assert _shown(page, *_ACTS, "sel-head", "border-opts") == [
        "btn-deletesel",
        "border-opts",
    ]


@pytest.mark.parametrize("how", ["button", "key"])
@pytest.mark.parametrize("tool", [None, "crop"])
def test_paste_works_with_any_tool(e2e_page, vector_two_page_pdf, how, tool):
    """コピーして別のページへ移ると選択は外れる。それでも貼れて、貼ったものが選ばれる。"""
    page = e2e_page
    goto_step3(page, vector_two_page_pdf)
    _by_text(page, "Header A").click()
    _wait_sel(page, 1)
    page.click("#btn-copy")
    page.click(f'[data-tool="{tool or "move"}"]')  # 押下中のものを押すと道具なしになる
    page.click('#pagenav-3 .pg-row2[data-g="1"]')
    expect(page.locator("#pgnav-3 .pj-num")).to_have_value("2")
    expect(page.locator("#btn-paste")).to_be_enabled()
    if how == "button":
        page.click("#btn-paste")
    else:
        page.keyboard.press("Control+v")
    _wait_sel(page, 1)
    assert page.evaluate("() => window.__state.tool") == "move"


@pytest.mark.parametrize(
    "rect,want",
    [
        ((60, 180, 160, 184), ["e", "se", "w"]),
        ((250, 60, 254.4, 160), ["n", "s", "se"]),
    ],
    ids=["short", "narrow"],
)
def test_thin_selection_has_fewer_handles(e2e_page, vector_pdf, rect, want):
    """つまみより細い枠では、まわりの行を覆わないよう、つまみを 3 つに減らす。"""
    page = e2e_page
    goto_step3(page, vector_pdf)
    page.click('[data-tool="border"]')
    drag_region(page, *rect)
    page.click('[data-tool="move"]')
    _outline(page, rect)
    seen = page.evaluate("""() => [...document.querySelectorAll("#trim-stage .move-box .h")]
        .filter((h) => h.getClientRects().length).map((h) => h.dataset.corner).sort()""")
    assert seen == want


# ── 「選んで編集」の拡大縮小 ──


def _drawn(page, text):
    return _by_text(page, text).bounding_box()


def _drag_handle(page, handle, dx, dy, *, release=True):
    """選択枠の角か辺のつまみを (dx, dy) px 動かす。"""
    h = page.locator(f'#trim-stage .move-box .h[data-corner="{handle}"]').bounding_box()
    x, y = h["x"] + h["width"] / 2, h["y"] + h["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + dx, y + dy, steps=5)
    if release:
        page.mouse.up()


def _wait_drawn_width(page, text, old, ratio):
    """描き直しが済み (プレビューの印が外れ)、`text` の描画幅が old の ratio 倍になるまで待つ。"""
    page.wait_for_function(
        """([text, want]) => {
            var n = Array.from(document.querySelectorAll('#trim-stage svg [data-el]'))
                .find(function (t) { return t.textContent.indexOf(text) >= 0; });
            return n && !document.querySelector('#trim-stage.scaling')
                && Math.abs(n.getBoundingClientRect().width - want) < 3;
        }""",
        arg=[text, old * ratio],
        timeout=10_000,
    )


def test_scale_by_corner_and_undo(e2e_page, vector_pdf):
    page = e2e_page
    goto_step3(page, vector_pdf)
    _select_header_with_move_tool(page)
    a = _drawn(page, "Header A")
    _drag_handle(page, "se", a["width"] * 0.5, a["height"] * 0.5)
    _wait_drawn_width(page, "Header A", a["width"], 1.5)
    b = _drawn(page, "Header A")
    assert (b["x"], b["y"]) == pytest.approx((a["x"], a["y"]), abs=2)
    assert b["height"] == pytest.approx(a["height"] * 1.5, abs=3)
    expect(page.locator("#trim-stage .move-box")).to_have_count(1)
    page.keyboard.press("Control+z")
    _wait_drawn_width(page, "Header A", a["width"], 1)


@pytest.mark.parametrize("handle,dx,dy", [("s", 25, 30), ("e", 30, 25), ("se", 0, 30)])
def test_free_scale_preview_matches_the_result(e2e_page, handle, dx, dy):
    """縦だけ・横だけ伸ばした置換文字は、離す前の見た目のまま確定する。辺のつまみは、
    斜めに引いてもその向きだけを変える。"""
    page = e2e_page
    _replace_and_goto_step3(page, FIXTURE, "Sample body text", "銘柄")
    # 数 px の文字では字幅が画素単位に丸められ、伸ばす前後で比べられないので大きく表示する
    for _ in range(6):
        page.click('[data-screen="3"] [data-zoomact="in"]')
    page.locator(
        "#trim-stage svg [data-el]", has_text="銘柄"
    ).scroll_into_view_if_needed()
    a = _pick_glyphs(page, "銘柄")
    _drag_handle(page, handle, dx, dy, release=False)
    preview = _drawn(page, "銘柄")
    page.mouse.up()
    page.wait_for_function("() => !document.querySelector('#trim-stage.scaling')")
    page.wait_for_function(
        "() => !!window.__state.moveSel && !!window.__state.moveSel.bbox"
    )
    done = _drawn(page, "銘柄")
    for k in ("x", "y", "width", "height"):
        assert done[k] == pytest.approx(preview[k], abs=2), k
    grown, kept = ("width", "height") if handle == "e" else ("height", "width")
    assert done[grown] > a[grown] + 20
    assert done[kept] == pytest.approx(a[kept], abs=2)


def test_shrinking_by_corner_stops_each_axis_on_its_own(e2e_page, vector_pdf):
    """角で縮めると、高さが下限で止まったあとも幅は縮む。"""
    page = e2e_page
    goto_step3(page, vector_pdf)
    _select_header_with_move_tool(page)
    a = _drawn(page, "Header A")
    limit = page.evaluate("() => window.__state.moveSel.limit")
    _drag_handle(page, "se", -a["width"] * 0.9, -a["height"] * 0.9)
    _wait_drawn_width(page, "Header A", a["width"], 0.1)
    b = _drawn(page, "Header A")
    assert b["height"] == pytest.approx(a["height"] * 4 / limit["h"], abs=2)


def _handles(page):
    """出ているつまみの名前 → 画面の矩形。"""
    return page.evaluate("""() => Object.fromEntries(
        Array.from(document.querySelectorAll('#trim-stage .move-box .h'))
            .filter((h) => h.getClientRects().length).map((h) => {
            const r = h.getBoundingClientRect();
            return [h.dataset.corner, [r.left, r.top, r.right, r.bottom]];
        }))""")


def _overlapping(boxes):
    names = sorted(boxes)
    return [
        (m, n)
        for i, m in enumerate(names)
        for n in names[i + 1 :]
        if min(boxes[m][2], boxes[n][2]) - max(boxes[m][0], boxes[n][0]) > 0.5
        and min(boxes[m][3], boxes[n][3]) - max(boxes[m][1], boxes[n][1]) > 0.5
    ]


def test_handles_of_a_small_shape_do_not_overlap(e2e_page, tmp_path):
    """縦も横もつまみより小さい枠は、右下のつまみだけ。引いて広げている間も重ならない。"""
    doc = pymupdf.open()
    pg = doc.new_page(width=600, height=800)
    pg.draw_rect((100, 100, 110, 110), color=None, fill=(1, 0, 0))
    pdf = tmp_path / "small.pdf"
    doc.save(pdf)
    doc.close()
    page = e2e_page
    goto_step3(page, pdf)
    page.click('[data-tool="move"]')
    shape = page.locator("#trim-stage svg rect[data-el]")
    a = shape.bounding_box()
    page.mouse.click(a["x"] + a["width"] / 2, a["y"] + a["height"] / 2)
    expect(page.locator("#trim-stage .move-box")).to_have_count(1)
    boxes = _handles(page)
    assert sorted(boxes) == ["se"]
    _drag_handle(page, "se", 40, 0, release=False)
    assert _overlapping(_handles(page)) == []  # 引いている間に枠が広がっても重ならない
    page.mouse.up()
    page.wait_for_function("() => !document.querySelector('#trim-stage.scaling')")
    b = shape.bounding_box()
    assert b["width"] == pytest.approx(a["width"] + 40, abs=3)
    assert b["height"] == pytest.approx(a["height"], abs=2)


def test_single_line_and_rule_scale_only_along_their_length(e2e_page, tmp_path):
    """線・罫線 1 本は、長さの向きのつまみと % の欄だけが使える。"""
    doc = pymupdf.open()
    pg = doc.new_page(width=300, height=200)
    pg.draw_line((40, 50), (140, 50), width=1)
    pg.draw_rect((200, 40, 200.5, 120), color=None, fill=(0, 0, 0))
    pg.draw_line((250, 150), (253, 150), width=1)  # つまみより短くても、両端に出す
    pdf = tmp_path / "rules.pdf"
    doc.save(pdf)
    doc.close()
    page = e2e_page
    goto_step3(page, pdf)
    page.click('[data-tool="move"]')
    for rect, handles, on, off in (
        ((240, 140, 263, 160), ["e", "w"], "#scale-w", "#scale-h"),
        ((30, 40, 150, 60), ["e", "w"], "#scale-w", "#scale-h"),
        ((190, 30, 210, 130), ["n", "s"], "#scale-h", "#scale-w"),
    ):
        drag_region(page, *rect)
        page.wait_for_function(
            "(want) => Array.from(document.querySelectorAll('#trim-stage .move-box .h'))"
            ".filter((h) => h.getClientRects().length).map((h) => h.dataset.corner).sort().join() === want",
            arg=",".join(handles),
        )
        expect(page.locator(on)).to_be_enabled()
        expect(page.locator(off)).to_be_disabled()
    before = page.evaluate("() => window.__state.moveSel.limit")
    _drag_handle(page, "s", 30, 40)
    page.wait_for_function(
        "(h) => window.__state.moveSel.limit.h > h + 5", arg=before["h"]
    )
    after = page.evaluate("() => window.__state.moveSel.limit")
    assert (after["x"], after["w"]) == pytest.approx((before["x"], before["w"]))


def test_scale_by_percent(e2e_page, vector_pdf):
    page = e2e_page
    goto_step3(page, vector_pdf)
    page.click('[data-tool="move"]')
    expect(page.locator("#scale-w")).to_be_disabled()
    page.click('[data-tool="move"]')
    _select_header_with_move_tool(page)
    a = _drawn(page, "Header A")
    page.fill("#scale-h", "150")
    page.fill("#scale-w", "150")
    page.keyboard.press("Enter")
    _wait_drawn_width(page, "Header A", a["width"], 1.5)
    expect(page.locator("#scale-w")).to_have_value("100")
    # 片方の欄だけを変えると、その向きだけ変わる
    page.fill("#scale-w", "50")
    expect(page.locator("#scale-h")).to_have_value("100")
    page.keyboard.press("Enter")
    _wait_drawn_width(page, "Header A", a["width"], 0.75)
    assert _drawn(page, "Header A")["height"] == pytest.approx(a["height"] * 1.5, abs=3)


def _font_size(page, text):
    return page.evaluate(
        """(text) => +Array.from(document.querySelectorAll('#trim-stage svg text[data-el]'))
            .find(function (t) { return t.textContent.indexOf(text) >= 0; })
            .getAttribute('font-size')""",
        text,
    )


def test_unconfirmed_percent_is_dropped_by_a_drag(e2e_page, vector_pdf):
    """% を入れて確定しないまま枠を動かしたら、移動だけが当たる。"""
    page = e2e_page
    goto_step3(page, vector_pdf)
    el_id = _select_header_with_move_tool(page)
    x0, size = _el_x(page, el_id), _font_size(page, "Header A")
    page.fill("#scale-w", "150")
    drag_move_box(page, 50)
    _wait_el_x(page, el_id, x0, changed=True)
    page.wait_for_timeout(500)
    assert _font_size(page, "Header A") == size
    expect(page.locator("#scale-w")).to_have_value("100")


def test_percent_waits_until_leaving_both_fields(e2e_page, vector_pdf):
    """矢印キーの増減と、幅から高さへの移りでは確定しない。2 つの欄を離れたら確定する。"""
    page = e2e_page
    goto_step3(page, vector_pdf)
    _select_header_with_move_tool(page)
    size = _font_size(page, "Header A")
    page.click("#scale-w")
    page.keyboard.press("ArrowUp")
    page.keyboard.press("ArrowUp")
    expect(page.locator("#scale-w")).to_have_value("102")
    page.keyboard.press("Tab")
    expect(page.locator("#scale-h")).to_be_focused()
    page.fill("#scale-h", "200")
    page.wait_for_timeout(300)
    assert _font_size(page, "Header A") == size
    page.locator("#scale-h").blur()
    expect(page.locator("#scale-h")).to_have_value("100")
    page.wait_for_function(
        """(want) => Array.from(document.querySelectorAll('#trim-stage svg text[data-el]'))
            .some(function (t) { return +t.getAttribute('font-size') === want; })""",
        arg=size * 2,
        timeout=10_000,
    )


def test_scale_beyond_the_page_tells_the_actual_size(e2e_page, vector_pdf):
    page = e2e_page
    goto_step3(page, vector_pdf)
    _select_header_with_move_tool(page)
    limit = page.evaluate("() => window.__state.moveSel.limit")
    frame = page.evaluate("() => window.__state.moveSel.bbox")
    page.fill("#scale-h", "1000")
    page.fill("#scale-w", "1000")
    page.keyboard.press("Enter")
    caps = (
        (300 - frame["x"]) / (limit["x"] + limit["w"] - frame["x"]),
        (200 - frame["y"]) / (limit["y"] + limit["h"] - frame["y"]),
    )
    pct = round(min(caps) * 100)
    expect(page.locator("#toast")).to_contain_text(
        f"ページに収まる大きさ（幅 {pct}%・高さ {pct}%）"
    )


def test_escape_during_scale_restores_the_view(e2e_page, vector_pdf):
    page = e2e_page
    goto_step3(page, vector_pdf)
    _select_header_with_move_tool(page)
    a = _drawn(page, "Header A")
    _drag_handle(page, "se", 40, 20, release=False)
    assert _drawn(page, "Header A")["width"] > a["width"] + 10
    page.keyboard.press("Escape")
    page.mouse.up()
    expect(page.locator("#trim-stage .move-box")).to_have_count(0)
    assert _drawn(page, "Header A") == pytest.approx(a)


_TOOLS = ("crop", "border", "cover", "move")


@pytest.fixture
def resize(e2e_page):
    """窓の大きさを変える関数。テストの後で元へ戻す (ページはほかのテストと共有している)。"""
    old = e2e_page.viewport_size
    yield lambda w, h: e2e_page.set_viewport_size({"width": w, "height": h})
    e2e_page.set_viewport_size(old)


_OUTSIDE_INPUTS_JS = """() => {
    const scr = document.querySelector('[data-screen="3"]');
    const pane = scr.querySelector('.panel-body'), pr = pane.getBoundingClientRect();
    return Array.from(scr.querySelectorAll('input, select, textarea'))
        .filter((e) => e.getClientRects().length && !e.closest('.page-jump, .pagenav-rail'))
        .map((e) => { const r = e.getBoundingClientRect();
            return [e.id, pane.contains(e) && r.left >= pr.left && r.right <= pr.right]; });
}"""


def test_tool_inputs_live_in_the_right_panel(e2e_page, resize):
    """道具の入力欄は右のパネルだけに出る。帯はどの道具でも同じ高さで、「使い方」は動かない。"""
    page = e2e_page
    resize(1920, 1080)
    goto_step3(page, FIXTURE)
    assert page.evaluate(_OUTSIDE_INPUTS_JS) == []
    bar = page.locator('[data-screen="3"] .float-tools')
    bar_h = bar.bounding_box()["height"]
    howto = page.locator("#howto").bounding_box()
    want = {
        "crop": ["crop-all"],
        "border": ["border-color", "border-width"],
        "cover": ["cover-text", "cover-box"],
        "move": [],
    }
    for tool in _TOOLS:
        page.click(f'[data-tool="{tool}"]')
        seen = page.evaluate(_OUTSIDE_INPUTS_JS)
        assert all(ok for _id, ok in seen), (tool, seen)
        if tool in want:
            assert [i for i, _ok in seen] == want[tool]
        assert bar.bounding_box()["height"] == bar_h, tool
        now = page.locator("#howto").bounding_box()
        assert now["y"] + now["height"] == pytest.approx(
            howto["y"] + howto["height"], abs=1
        ), tool


@pytest.mark.parametrize("tool", _TOOLS)
def test_right_panel_scrolls_to_the_end_at_1280(e2e_page, tool):
    page = e2e_page
    goto_step3(page, FIXTURE)
    page.click(f'[data-tool="{tool}"]')
    page.click("#howto summary")
    body = page.locator('[data-screen="3"] .panel-body')
    body.evaluate("(e) => { e.scrollTop = e.scrollHeight; }")
    end = page.locator("#howto li").last.bounding_box()
    pane = body.bounding_box()
    assert end["y"] + end["height"] <= pane["y"] + pane["height"]


# いちばん上・いちばん下までスクロールしたときに、帯の下へ隠れているページの高さ (px)
_HIDDEN_JS = """() => {
    const scr = document.querySelector('.screen.on'), R = (e) => e.getBoundingClientRect();
    const cs = scr.querySelector('.canvas-scroll'), svg = cs.querySelector('svg');
    const top = scr.querySelector('.float-tools');
    const low = [...scr.querySelectorAll('.page-nav, .fig-hint')].filter((e) => R(e).height);
    cs.scrollTop = 0;
    const a = top ? Math.max(0, R(top).bottom - R(svg).top) : 0;
    const y = R(svg).top;
    cs.scrollTop = 1e6;
    const b = Math.max(0, R(svg).bottom - Math.min(...low.map((e) => R(e).top)));
    cs.scrollTop = 0;
    return { a: a, b: b, y: y };
}"""


def _assert_edges_visible(page, screen, tools=(None,)):
    zoom_in = f'[data-screen="{screen}"] [data-zoomact="in"]'
    for zoomed in (False, True):
        for _ in range(6 if zoomed else 0):
            page.click(zoom_in)
        tops = set()
        for tool in tools:
            if tool:
                page.click(f'[data-tool="{tool}"]')
            page.wait_for_timeout(100)
            m = page.evaluate(_HIDDEN_JS)
            assert (m["a"], m["b"]) == (0, 0), (screen, tool, zoomed, m)
            tops.add(round(m["y"]))
        assert len(tops) == 1, (screen, zoomed, tops)  # 道具を替えてもページは動かない


@pytest.mark.parametrize("w,h", [(1280, 720), (1920, 1080), (1050, 720)])
def test_bars_never_cover_the_page_edges(e2e_page, resize, stewardship_pdf, w, h):
    """上下の帯は、100% でも拡大しても、ページの端を隠さない (1050px では帯が 2 段になる)。"""
    page = e2e_page
    resize(w, h)
    goto_step2(page, FIXTURE)
    expect(page.locator("#doc-master svg")).to_be_visible()
    _assert_edges_visible(page, 2)
    page.click("#btn-next")
    expect(page.locator("#trim-stage svg")).to_be_visible()
    # 1050px では、ボタンの多い「移動」だけ帯の段数が違うのでページの位置は変わってよい
    tools = (None, *_TOOLS)
    if w >= 1280:
        _assert_edges_visible(page, 3, tools)
    else:
        for tool in tools:
            _assert_edges_visible(page, 3, (tool,))
            page.click('[data-screen="3"] [data-zoomact="reset"]')
    load(page, stewardship_pdf, gray=True)
    page.click("#btn-next")
    expect(page.locator("#fig-stage svg")).to_be_visible(timeout=30_000)
    _assert_edges_visible(page, 4)


def test_move_box_follows_the_zoom(e2e_page, vector_pdf):
    """選んだまま拡大しても、選択枠は文字に付いていく。"""
    page = e2e_page
    goto_step3(page, vector_pdf)
    _select_header_with_move_tool(page)
    page.click('[data-screen="3"] [data-zoomact="in"]')
    page.click('[data-screen="3"] [data-zoomact="in"]')
    page.wait_for_timeout(200)
    r = _drawn(page, "Header A")
    ob = page.locator("#trim-stage .move-box").bounding_box()
    assert (ob["x"], ob["width"]) == pytest.approx((r["x"], r["width"]), abs=2)


_ALL_BOXES_JS = """() => Object.fromEntries(
    Array.from(document.querySelectorAll('#trim-stage svg [data-el]')).map(function (n) {
        var r = n.getBoundingClientRect();
        return [n.getAttribute('data-el'), [r.x, r.y, r.width, r.height]];
    }))"""


@pytest.mark.parametrize("handle", ["se", "e", "s"])
def test_scale_preview_matches_for_every_kind(e2e_page, tmp_path, handle):
    """線・罫線の塗り矩形・枠・曲線・画像・縦向きの文字を一緒に伸ばしても、見た目のまま確定する。"""
    doc = pymupdf.open()
    pg = doc.new_page(width=300, height=200)
    pg.draw_line((60, 70), (120, 70), width=1)
    pg.draw_rect((60, 80, 120, 80.6), color=None, fill=(0, 0, 0))
    pg.draw_rect((60, 90, 90, 100), color=(1, 0, 0), width=2)
    pg.draw_bezier((100, 90), (105, 85), (115, 105), (120, 100), width=1)
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 8, 4))
    pix.clear_with(120)
    pg.insert_image((60, 104, 80, 114), pixmap=pix)
    pg.insert_text((112, 128), "Side", fontsize=9, rotate=90)
    for i in range(5):  # バーコードのような細い帯の並び
        pg.draw_rect((62 + 2 * i, 118, 63 + 2 * i, 130), color=None, fill=(0, 0, 0))
    pdf = tmp_path / "kinds.pdf"
    doc.save(pdf)
    doc.close()
    page = e2e_page
    goto_step3(page, pdf)
    before = page.evaluate(_ALL_BOXES_JS)
    assert len(before) == 11
    page.click('[data-tool="move"]')
    drag_region(page, 50, 62, 130, 140)
    expect(page.locator("#trim-stage .move-box")).to_have_count(1)
    assert len(page.evaluate("() => window.__state.moveSel.elIds")) == 11
    before = page.evaluate(_ALL_BOXES_JS)
    _drag_handle(page, handle, 60, 20, release=False)
    # 線の太さは箱の大きさに出ないので、曲線は属性で見る (画面の px で元の太さのまま)
    curve = page.evaluate("""() => {
        const svg = document.querySelector('#trim-stage svg');
        const n = svg.querySelector('path[data-el]');
        return [n.getAttribute('vector-effect'), +n.getAttribute('stroke-width')
            * svg.viewBox.baseVal.width / svg.getBoundingClientRect().width];
    }""")
    assert curve == ["non-scaling-stroke", pytest.approx(1)]
    preview = page.evaluate(_ALL_BOXES_JS)
    page.mouse.up()
    page.wait_for_function("() => !document.querySelector('#trim-stage.scaling')")
    done = page.evaluate(_ALL_BOXES_JS)
    assert done != before
    for k, box in preview.items():
        assert done[k] == pytest.approx(box, abs=1.5), k


# ── 左右の辺で行を分け直す ──


def _two_line_pdf(tmp_path, *, rule=False):
    doc = pymupdf.open()
    pg = doc.new_page(width=600, height=400)
    for i, t in enumerate(("Net asset value", "per share ratio")):
        pg.insert_text((100, 100 + 24 * i), t, fontname="helv", fontsize=20)
    if rule:
        pg.draw_rect((100, 135, 240, 135.5), color=None, fill=(0, 0, 0))
    pdf = tmp_path / "lines.pdf"
    doc.save(pdf)
    doc.close()
    return pdf


def _pick_lines(page, count):
    page.click('[data-tool="move"]')
    a, b = _drawn(page, "Net asset value"), _drawn(page, "per share ratio")
    right = max(a["x"] + a["width"], b["x"] + b["width"])
    drag_px(page, a["x"] - 8, a["y"] - 8, right + 30, b["y"] + b["height"] + 20)
    _wait_sel(page, count)
    return a, b


def _wait_line_count(page, text, count):
    page.wait_for_function(
        """([text, count]) => {
            const n = Array.from(document.querySelectorAll('#trim-stage svg [data-el]'))
                .find((t) => t.textContent.indexOf(text) >= 0);
            return n && (n.querySelectorAll('tspan').length || 1) === count
                && !document.querySelector('#trim-stage.scaling');
        }""",
        arg=[text, count],
        timeout=10_000,
    )


def test_side_handle_joins_two_lines_and_splits_them_again(e2e_page, tmp_path):
    page = e2e_page
    goto_step3(page, _two_line_pdf(tmp_path))
    a, b = _pick_lines(page, 2)
    grow = a["width"] * 1.6
    _drag_handle(page, "e", grow, 0, release=False)
    # 引いている間は枠だけが広がり、文字は元のまま
    assert _drawn(page, "Net asset value")["width"] == pytest.approx(a["width"], abs=1)
    frame = page.locator("#trim-stage .move-box").bounding_box()
    assert frame["width"] > a["width"] * 2
    page.mouse.up()
    _wait_line_count(page, "Net asset value per", 1)
    one = _drawn(page, "Net asset value per")
    assert one["height"] == pytest.approx(a["height"], abs=3)
    mid = (a["y"] + b["y"] + b["height"]) / 2
    assert one["y"] + one["height"] / 2 == pytest.approx(mid, abs=3)
    expect(page.locator("#toast")).to_contain_text("2 行を 1 つにつなぎました")
    # 離しても枠は引いた幅のまま
    after = page.locator("#trim-stage .move-box").bounding_box()
    assert after["width"] == pytest.approx(frame["width"], abs=3)
    expect(page.locator("#trim-dyn")).to_contain_text("行をつなぎ直し")
    _drag_handle(page, "e", -grow, 0)
    _wait_line_count(page, "Net asset value", 2)
    page.keyboard.press("Escape")  # 一覧は、選択を解くと出る
    page.locator("#trim-dyn [data-revert]").click()
    _wait_line_count(page, "per share ratio", 1)
    expect(page.locator("#trim-dyn [data-revert]")).to_have_count(0)


def test_side_handle_stretches_when_a_rule_is_also_selected(e2e_page, tmp_path):
    page = e2e_page
    goto_step3(page, _two_line_pdf(tmp_path, rule=True))
    a, _b = _pick_lines(page, 3)
    frame = page.locator("#trim-stage .move-box").bounding_box()
    _drag_handle(page, "e", frame["width"], 0)
    _wait_drawn_width(page, "Net asset value", a["width"], 2)
    assert _drawn(page, "per share ratio")


def test_side_handle_rewraps_a_replaced_word(e2e_page, tmp_path):
    """辞書の連結で置き換えた文字も、字の大きさを変えずに 1 行にも 3 行以上にもなる。"""
    page = e2e_page
    word = "一口当たり純資産価額比率"
    source = "Net asset value per share ratio"
    _replace_and_goto_step3(page, _two_line_pdf(tmp_path), source, word, joined=True)
    _wait_line_count(page, word, 2)
    size = (
        "() => document.querySelector('#trim-stage svg text').getAttribute('font-size')"
    )
    before = page.evaluate(size)
    a = _pick_glyphs(page, word)
    _drag_handle(page, "e", a["width"] * 1.3, 0)
    _wait_line_count(page, word, 1)
    _drag_handle(page, "e", -a["width"] * 1.7, 0)
    _wait_line_count(page, word, 3)
    assert page.evaluate(size) == before


# ── 画面の上の段・手順 1・手順 2 の空の辞書・手順 4 の並び ──

_TOPBAR_JS = """() => {
    const R = (s) => document.querySelector(s).getBoundingClientRect();
    const steps = [...document.querySelectorAll('#stepbar .step')].filter((e) => e.getClientRects().length);
    return { bar: R('.topbar').height, screen: R('.screen.on').top - R('.topbar').bottom,
        stepsRight: steps[steps.length - 1].getBoundingClientRect().right, undo: R('#btn-undo').left,
        redo: R('#btn-redo').right, tall: Math.max(...steps.map((e) => e.getBoundingClientRect().height)) };
}"""


@pytest.mark.parametrize("width", [1280, 1050])
@pytest.mark.parametrize("note", [None, "parse-progress", "scan-skipnote"])
def test_steps_and_undo_share_one_bar(e2e_page, resize, vector_pdf, width, note):
    """幅が足りないときは注記だけを縮め、手順と「元に戻す」は折り返さず、重ならない。"""
    page = e2e_page
    resize(width, 720)
    goto_step3(page, vector_pdf)
    if note:
        page.evaluate(
            """(id) => {
                const n = document.getElementById(id);
                n.hidden = false;
                if (id === "parse-progress") { n.textContent = "ページを解析中 1234 / 2500"; }
                else { document.getElementById("stepbar").classList.add("skip2"); }
            }""",
            note,
        )
    m = page.evaluate(_TOPBAR_JS)
    assert m["bar"] == pytest.approx(57, abs=1) and m["screen"] == pytest.approx(0)
    assert m["tall"] < 45
    assert m["stepsRight"] < m["undo"] and m["redo"] <= width


def test_blank_dictionary_leads_to_import(e2e_page, vector_two_page_pdf):
    """辞書は毎回空から始まる。手順 2 では、次にすることをその場に出す。"""
    page = e2e_page
    goto_step2(page, vector_two_page_pdf)
    note = page.locator("#confirm-dyn")
    expect(note).to_contain_text("辞書がまだありません")
    expect(page.locator("#pagenav .pg-row2")).to_have_count(2)
    expect(page.locator("#pagenav .pl-filter")).to_have_count(0)
    expect(page.locator("#next-match-2")).to_be_hidden()
    note.get_by_role("button", name="用語を 1 件ずつ追加").click()
    expect(page.locator("#dict-src")).to_be_focused()
    page.click('[data-tab="confirm"]')
    word = json.dumps([{"source": "Header A", "target": "見出し"}]).encode()
    pick_files(
        page,
        _file("a.json", word, "application/json"),
        button="#confirm-dyn .btn.primary",
    )
    expect(page.locator("#confirm-dyn .change-row")).to_have_count(1)
    expect(page.locator("#pagenav .pl-filter")).to_have_value("matched")


def test_emptied_dictionary_still_lists_what_was_replaced(e2e_page, vector_pdf):
    page = e2e_page
    goto_step2(page, vector_pdf)
    page.click('[data-tab="dict"]')
    add_word(page, "Header A", "見出し")
    page.click("#btn-reapply-page")
    expect(page.locator("#toast")).to_contain_text("このページに適用しました")
    page.locator("#dict-rows button").first.click()
    expect(page.locator("#dict-count")).to_have_text("（0 件）")
    page.click('[data-tab="confirm"]')
    expect(page.locator("#confirm-dyn .act-revert")).to_be_visible()


def test_picked_file_is_visible_without_scrolling(e2e_page, resize, vector_pdf):
    page = e2e_page
    resize(1366, 650)
    open_home(page)
    expect(page.locator("#dropzone")).to_be_visible()
    tall = page.locator("#dropzone").bounding_box()["height"]
    pick_files(page, vector_pdf)
    card = page.locator("#file-cards .file-card")
    # 解析が進むたびに一覧を描き直すので、済むまで待ってから測る
    page.wait_for_function("() => window.__state.parsed.join() === 'true'")
    page.wait_for_timeout(300)
    expect(card).to_have_count(1)
    b, btn = card.bounding_box(), page.locator("#btn-pick").bounding_box()
    assert b["x"] + b["width"] - btn["x"] - btn["width"] < 30  # 「追加…」は右端に寄せる
    assert b["y"] + b["height"] <= page.locator(".footer").bounding_box()["y"]
    pick_files(
        page, *[_file(f"{i}.pdf", Path(vector_pdf).read_bytes()) for i in range(5)]
    )
    expect(card).to_have_count(6)
    page.locator("#mode-gray-box").scroll_into_view_if_needed()
    expect(page.locator("#mode-gray-box")).to_be_in_viewport()
    for _ in range(6):
        n = card.count()
        page.locator("[data-removefile]").first.click()
        expect(card).to_have_count(n - 1)
    assert page.locator("#dropzone").bounding_box()["height"] == tall


def test_export_asks_format_then_range_then_shows_the_summary(e2e_page, vector_pdf):
    page = e2e_page
    _goto_step4(page, vector_pdf)
    expect(page.locator("#exp-format-box")).to_contain_text("ファイル形式")
    tops = [
        page.locator(s).bounding_box()["y"]
        for s in ("#exp-format-box", "#exp-modes", "#export-summary")
    ]
    assert tops == sorted(tops)
    expect(page.locator("#export-summary")).to_contain_text("ページの編集")


# ── 続けて押す ──


def _double_click(page, selector):
    """描き直しを待たずに、同じボタンを 2 回押す。"""
    page.eval_on_selector(selector, "(b) => { b.click(); b.click(); }")


def test_removing_twice_drops_only_one_file(e2e_page):
    page = e2e_page
    with open(FIXTURE, "rb") as f:
        body = f.read()
    load(page, *(_file(f"{name}.pdf", body) for name in "abc"))
    _double_click(page, "[data-removefile]")
    names = page.locator("#file-cards .fname")
    expect(names).to_have_text(["b.pdf", "c.pdf"])
    page.wait_for_timeout(300)
    expect(names).to_have_text(["b.pdf", "c.pdf"])


def test_undo_without_files_does_nothing(e2e_page):
    page = e2e_page
    open_home(page)
    page.click("#btn-undo")
    page.click("#btn-redo")
    page.wait_for_timeout(300)
    expect(page.locator("#toast")).not_to_have_class(re.compile(r"\bon\b"))


def test_turning_back_twice_stops_upright(e2e_page):
    page = e2e_page
    load(page, FIXTURE)
    next_step(page, 2)
    next_step(page, 3)
    page.click("#turn-right")
    expect(page.locator("[data-turn]")).to_be_visible()
    _double_click(page, "[data-turn]")
    expect(page.locator("[data-turn]")).to_have_count(0)
    page.wait_for_timeout(500)
    assert page.evaluate("() => window.__state.edits3[0].turn") == 0


# ── 再読み込み ──


@pytest.fixture
def live_server(monkeypatch):
    """終了の合図を見られるように、テストと同じプロセスで動かすサーバ。"""
    monkeypatch.setattr(web_server, "_QUIT_GRACE", 4)
    session = WebSession(DictionaryStore(), UndoStack())
    root = str(config.resource_path("web"))
    srv = web_server.create_server(root, session, token=TOKEN)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


def test_reload_keeps_the_app_alive(e2e_page, live_server):
    """メニューから再読み込みしても終わらない。キーは、入力欄にいても効かない。"""
    srv = live_server
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    page = e2e_page.context.browser.new_page(base_url=url)
    load(page, FIXTURE)
    next_step(page, 2)
    page.click('[data-tab="dict"]')
    page.click("#dict-src")
    page.evaluate("() => { window.__before = 1; }")
    for key in ("F5", "Control+r", "Control+Shift+R"):
        page.keyboard.press(key)
    assert page.evaluate("() => window.__before") == 1
    page.reload()
    page.wait_for_function("() => !!window.__state")
    # 終了を待つ長さを過ぎても生きている
    assert srv.quit_event.wait(web_server._QUIT_GRACE + 1) is False
    expect(page.locator("#file-cards .file-card")).to_have_count(1)
    page.close()
