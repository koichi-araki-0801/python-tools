# =============================================================================
# test_pdftosvg_app_flow_e2e.py — 4 ステップ UI の通し E2E
# =============================================================================
# 実 Python バックエンド(test/e2e_server.py)を子プロセスで起動し、Edge channel の
# 実ブラウザから叩く。ポートは OS に選ばせる（`e2e_server.py` の説明を参照）。
# page は module で共有する。全テストが冒頭で goto して画面を作り直し、サーバの状態は
# reset_session が戻すので、前のテストの影響は残らない。
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import zipfile
from pathlib import Path

import pymupdf
import pytest
from PIL import Image
from playwright.sync_api import expect

from .e2e_server import wait_for_port_file, wait_until_serving

pytestmark = [pytest.mark.browser, pytest.mark.e2e]

TOKEN = "e2e-fixed-session-token"
FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "sample.pdf")


@pytest.fixture(scope="module")
def e2e_server():
    # ポート 0 で起動して OS に選ばせ、子が bind した実ポートをファイルで受け取る。固定ポートだと
    # 2 本並走したときに混線する (Windows では SO_REUSEADDR で二重 bind が成功し、接続が
    # どちらへ届くか不定になる) ため、毎回違うポートにして衝突そのものを無くす
    with tempfile.TemporaryDirectory(prefix="pdftosvg-e2e-port-") as tmp:
        port_file = Path(tmp) / "port"
        env = dict(
            os.environ, PDFTOSVG_E2E_PORT="0", PDFTOSVG_E2E_PORT_FILE=str(port_file)
        )
        proc = subprocess.Popen(
            [sys.executable, os.path.join(os.path.dirname(__file__), "e2e_server.py")],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        try:
            port = wait_for_port_file(port_file, proc)
            base = f"http://127.0.0.1:{port}"
            wait_until_serving(proc, base)
            # stderr は起動失敗の診断にだけ読む。起動後も読まずに置くと、サーバのログ
            # (壊れた PDF の原因の traceback など) でパイプが詰まり、書き込みでサーバ全体が止まる
            threading.Thread(target=proc.stderr.read, daemon=True).start()
            yield base
        finally:
            proc.kill()
            proc.wait()


@pytest.fixture(scope="module")
def e2e_page(e2e_server):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(base_url=e2e_server)
        yield page
        browser.close()


# サーバのセッション(開いている文書・辞書・Undo)はテスト間で共有される。各テストは自分が
# 前提とする構成を作れるよう、先に文書と辞書を空にする。辞書をテスト末尾で消す形にすると、
# アサートが落ちたときに実行されず、次のテストへ語が漏れる。
def reset_session(page):
    page.evaluate("""async () => {
        const w = window;
        for (let i = 0; i < 20; i++) {
            const st = await w.rpc("state");
            if (!st.files.length) break;
            await w.rpc("removeFile", { fileIndex: 0 });
        }
        const dict = await w.rpc("dictList");
        for (const e of dict.entries) await w.rpc("dictDelete", { id: e.id });
    }""")


def _adopted_rect(page, index=0):
    """手順 4 で採用している矩形をモデル側から読む (表示の箱ではなく `S.figSel` が正)。"""
    return page.evaluate(
        """(i) => {
            const S = window.__state; const pg = S.PAGES[S.page]; if (!pg) return null;
            const sel = S.figSel[pg.fileIndex + ":" + pg.pageInFile];
            const r = sel && sel[i];
            return r ? { x: r.x, y: r.y, w: r.w, h: r.h } : null;
        }""",
        index,
    )


def test_four_step_flow(e2e_page):
    page = e2e_page
    page.goto(f"/?token={TOKEN}")
    reset_session(page)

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

    # ── 1. PDF を選ぶ(動的 `<input type=file>` は filechooser イベントで受ける) ──
    with page.expect_file_chooser() as fc_info:
        page.click("#btn-pick")
    fc_info.value.set_files(FIXTURE)
    expect(page.locator("#filelist-count")).to_contain_text(
        "1 ファイル", timeout=30_000
    )

    # ── 2. 用語を置換(辞書タブ → 追加 → 再適用。ヘッダ・本文を問わず全文が対象) ──
    page.click("#btn-next")
    expect(page.locator('[data-screen="2"]')).to_have_class(re.compile("on"))
    page.click('[data-tab="dict"]')
    page.fill("#dict-src", "Revenue")
    page.fill("#dict-tgt", "売上高")
    page.click("#dict-add")
    expect(page.locator("#dict-count")).to_have_text("（1 件）")
    # 辞書に語を足しただけで、その語に当たるページは「辞書に一致」に上がる(再適用の前でも)
    expect(page.locator("#nav-hint")).to_contain_text("辞書に一致 1 ページ")
    page.click("#btn-reapply")
    expect(page.locator("#toast")).to_contain_text("再適用しました（1 件置換）")
    expect(page.locator("#nav-hint")).to_contain_text("置換 1 か所")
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
    page.click("#btn-next")  # ページごとの確認は無いので「次へ」でそのまま手順 3 へ
    expect(page.locator('[data-screen="3"]')).to_have_class(re.compile("on"))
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
    page.click("#btn-next")  # 「書き出しへ」
    expect(page.locator("#btn-export")).to_be_visible()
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

    with page.expect_download() as dl_info:
        page.click("#btn-export")
    download = dl_info.value
    assert re.search(r"\.svg$", download.suggested_filename, re.IGNORECASE)
    saved = download.path()
    svg_text = Path(saved).read_text(encoding="utf8")
    assert "売上高" in svg_text  # 置換が成果物へ反映されている
    assert "DeleteMe" not in svg_text  # 削除が成果物へ反映されている


def test_stale_page_fetch_does_not_break_current_page(e2e_page):
    page = e2e_page
    page.goto(f"/?token={TOKEN}")
    reset_session(page)

    # 同じ PDF を 2 つ読み込み、ページ切替のある状態を作る
    for i in range(2):
        with page.expect_file_chooser() as fc_info:
            page.click("#btn-pick")
        fc_info.value.set_files(FIXTURE)
        expect(page.locator("#filelist-count")).to_contain_text(
            f"{i + 1} ファイル", timeout=30_000
        )

    page.click("#btn-next")
    page.click("#btn-next")
    expect(page.locator('[data-screen="3"]')).to_have_class(re.compile("on"))
    expect(page.locator("#trim-stage svg")).to_be_visible(timeout=30_000)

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

    # 遅れて届いた分でクリック配線が二重にならない(1 回のクリックで 1 件だけ選択される)
    page.locator("#trim-stage svg [data-el]", has_text="DeleteMe").click()
    expect(page.locator("#trim-stage .sel-box")).to_have_count(1)


def test_partial_load_failure_keeps_succeeded_files(e2e_page):
    page = e2e_page
    page.goto(f"/?token={TOKEN}")
    reset_session(page)

    # 2 つ目が壊れた PDF。握り潰すと「選んだのに増えない」になるので理由を出す。
    with page.expect_file_chooser() as fc_info:
        page.click("#btn-pick")
    fc_info.value.set_files(
        [
            {
                "name": "sample.pdf",
                "mimeType": "application/pdf",
                "buffer": Path(FIXTURE).read_bytes(),
            },
            {
                "name": "broken.pdf",
                "mimeType": "application/pdf",
                "buffer": b"not a pdf",
            },
        ]
    )
    expect(page.locator("#toast")).to_contain_text("broken.pdf", timeout=30_000)
    # 成功した分は取り込まれている
    expect(page.locator("#filelist-count")).to_contain_text("1 ファイル")


def test_load_failure_in_the_middle_does_not_skip_later_files(e2e_page):
    page = e2e_page
    page.goto(f"/?token={TOKEN}")
    reset_session(page)

    # 真ん中が壊れた PDF。1 件の失敗で後続まで止めると、利用者は「後ろのファイルは
    # 選んだのに増えない」理由を受け取れない。失敗分だけ通知し、残りは取り込む。
    with page.expect_file_chooser() as fc_info:
        page.click("#btn-pick")
    fc_info.value.set_files(
        [
            {
                "name": "first.pdf",
                "mimeType": "application/pdf",
                "buffer": Path(FIXTURE).read_bytes(),
            },
            {
                "name": "broken.pdf",
                "mimeType": "application/pdf",
                "buffer": b"not a pdf",
            },
            {
                "name": "last.pdf",
                "mimeType": "application/pdf",
                "buffer": Path(FIXTURE).read_bytes(),
            },
        ]
    )
    expect(page.locator("#toast")).to_contain_text("broken.pdf", timeout=30_000)
    expect(page.locator("#filelist-count")).to_contain_text("2 ファイル")
    expect(page.locator("#file-cards")).to_contain_text("last.pdf")


def test_list_fetch_failure_clears_rows_and_offers_retry(e2e_page):
    page = e2e_page
    page.goto(f"/?token={TOKEN}")
    reset_session(page)

    with page.expect_file_chooser() as fc_info:
        page.click("#btn-pick")
    fc_info.value.set_files(FIXTURE)
    expect(page.locator("#filelist-count")).to_contain_text(
        "1 ファイル", timeout=30_000
    )

    # 変更の一覧を出すために辞書へ 1 語入れる
    page.click("#btn-next")
    page.click('[data-tab="dict"]')
    page.fill("#dict-src", "Revenue")
    page.fill("#dict-tgt", "売上高")
    page.click("#dict-add")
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
    """実 PDF を模した合成 2 ページ。1 ページ目は図の無い見出し・本文のみ、2 ページ目に
    図 (見出し・本文・帯・曲線・ラベル・QR 枠) を置く。全ページ検出→自動移動を検証するため、
    図が「最初のページではない」構成にする。外部著作物は使わない。"""
    import pymupdf

    doc = pymupdf.open()

    page1 = doc.new_page(width=595, height=842)
    page1.insert_text((43, 150), "（2）運用経過", fontname="japan", fontsize=11)
    page1.insert_text(
        (43, 175),
        "当期のファンドは国内外の株式市場の上昇を背景に、基準価額は堅調に推移しました。",
        fontname="japan",
        fontsize=8,
    )

    page2 = doc.new_page(width=595, height=842)
    page2.insert_text(
        (43, 150), "（3）当社のスチュワードシップ活動", fontname="japan", fontsize=11
    )
    page2.insert_text(
        (43, 175),
        "当社は「責任ある機関投資家」として、エンゲージメント、議決権行使、投資の意思決定におけるESGの考慮を3つの柱として",
        fontname="japan",
        fontsize=8,
    )
    page2.draw_rect(pymupdf.Rect(113, 249, 483, 284), color=None, fill=(0, 0.62, 0.71))
    page2.insert_text(
        (224, 275),
        "投資リターンの最大化",
        fontname="japan",
        fontsize=13,
        color=(1, 1, 1),
    )
    shape = page2.new_shape()
    shape.draw_bezier((220, 330), (300, 300), (330, 480), (400, 490))
    shape.finish(color=(0.8, 0.2, 0.3), width=6)
    shape.commit()
    page2.insert_text(
        (85, 478),
        "エンゲージメント",
        fontname="japan",
        fontsize=9,
        color=(0.85, 0.55, 0.1),
    )
    page2.insert_text(
        (430, 354), "議決権行使", fontname="japan", fontsize=9, color=(0.2, 0.6, 0.3)
    )
    page2.insert_text(
        (104, 366),
        "におけるESGの考慮",
        fontname="japan",
        fontsize=9,
        color=(0.8, 0.2, 0.3),
    )
    page2.draw_rect(pymupdf.Rect(113, 526, 483, 596), color=None, fill=(0, 0.62, 0.71))
    page2.insert_text(
        (162, 574),
        "［フィデューシャリー・デューティーの実践］",
        fontname="japan",
        fontsize=9,
        color=(1, 1, 1),
    )
    page2.draw_rect(pymupdf.Rect(113, 600, 483, 650), color=(0, 0, 0), width=0.8)
    page2.insert_text(
        (190, 640),
        "https://www.smtam.jp/institutional/stewardship_initiatives/",
        fontsize=8,
    )
    page2.insert_text(
        (43, 700), "（4）自社ESGスコアについて", fontname="japan", fontsize=11
    )

    doc.save(FIG_FIXTURE)
    doc.close()
    return FIG_FIXTURE


def test_gray_figure_flow(e2e_page, stewardship_pdf):
    """手順 1 でチェック → 手順 4 直行 → 検出図が採用済み → 切り出しグレー SVG を書き出す。"""
    page = e2e_page
    page.goto(f"/?token={TOKEN}")
    reset_session(page)

    expect(page.locator("#mode-gray-box .d")).to_have_text(
        "「当社のスチュワードシップ活動」の図を自動で見つけます。"
    )
    page.check("#mode-gray")
    expect(page.locator("#gray-skipnote")).to_be_visible()
    with page.expect_file_chooser() as fc_info:
        page.click("#btn-pick")
    fc_info.value.set_files(stewardship_pdf)
    expect(page.locator("#filelist-count")).to_contain_text(
        "1 ファイル", timeout=30_000
    )

    page.click("#btn-next")
    expect(page.locator('[data-screen="4"]')).to_have_class(re.compile("on"))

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
    # 伸縮が実際に効いていることを確かめるため、矩形の寸法が変わったか検証する
    rect_before = _adopted_rect(page)
    handle = page.locator("#fig-stage .fig-cand.sel .h.se")
    box = handle.bounding_box()
    cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    # 表示の大きさに依らず、ページの高さの 4% だけ広げる (px で決めると図の外の文字まで入る)
    grow = page.locator("#fig-stage svg").bounding_box()["height"] * 0.04
    page.mouse.move(cx, cy)
    page.mouse.down()
    page.mouse.move(cx + grow, cy + grow, steps=5)
    page.mouse.up()
    rect_after = _adopted_rect(page)
    # 南東へ広げたので、幅と高さが増えているはず
    assert rect_before is not None and rect_after is not None
    assert rect_after["w"] > rect_before["w"], (
        f"幅が増えていない: {rect_before['w']} → {rect_after['w']}"
    )
    assert rect_after["h"] > rect_before["h"], (
        f"高さが増えていない: {rect_before['h']} → {rect_after['h']}"
    )
    expect(page.locator("#fig-stage .fig-cand:not(.sel)")).to_have_count(0)
    expect(page.locator("#exp-num")).to_have_text("1")

    with page.expect_download() as dl_info:
        page.click("#btn-export")
    download = dl_info.value
    assert download.suggested_filename == "stewardship_sample_p2_fig1_gray.svg"
    svg_text = Path(download.path()).read_text(encoding="utf8")
    # id は clip 矩形ごとの決定的な値 (`clip-export` 固定ではない。複数ページを 1 文書へ
    # inline しても id が衝突しないようにするための変更)
    assert re.search(r'clip-path="url\(#clip-[\w-]+\)"', svg_text)
    assert not re.search(
        r'="#(?!([0-9a-f]{2})\1\1")[0-9a-f]{6}"', svg_text
    )  # 有彩色が残らない
    assert "投資リターンの最大化" in svg_text  # 文字は文字のまま
    assert "自社ESGスコア" not in svg_text  # 図の外は含まない

    # 空白部分からページの外へ大きくドラッグしても、追加される矩形はページ内へ収まる
    # (figure.js の clampToPage。サーバの clip 検証「ページ内・正の寸法」に落ちて
    # 書き出しごと失敗する退行を防ぐ)。
    svg_box = page.locator("#fig-stage svg").bounding_box()
    page.mouse.move(svg_box["x"] + 15, svg_box["y"] + 15)  # ページ左上のブランク余白
    page.mouse.down()
    page.mouse.move(
        svg_box["x"] + svg_box["width"] + 300,
        svg_box["y"] + svg_box["height"] + 300,
        steps=5,
    )
    page.mouse.up()
    expect(page.locator("#exp-num")).to_have_text("2")
    expect(page.locator("#fig-stage .fig-cand.sel")).to_have_count(2)
    expect(page.locator("#fig-selist .serow")).to_have_count(2)

    with page.expect_download() as dl_info2:
        page.click("#btn-export")
    zip_path = dl_info2.value.path()
    with zipfile.ZipFile(zip_path) as z:
        names = sorted(z.namelist())
        assert names == [
            "stewardship_sample_p2_fig1_gray.svg",
            "stewardship_sample_p2_fig2_gray.svg",
        ]
        fig2_svg = z.read("stewardship_sample_p2_fig2_gray.svg").decode("utf8")
    m = re.search(r'viewBox="([\d.]+) ([\d.]+) ([\d.]+) ([\d.]+)"', fig2_svg)
    assert m, "viewBox 属性が見つからない"
    vx, vy, vw, vh = (float(g) for g in m.groups())
    # サーバの clip 検証と同じ許容量 (+0.5pt) で、ページ (595 x 842pt) 内に収まっていることを確かめる
    assert vx >= 0 and vy >= 0
    assert vx + vw <= 595.5 and vy + vh <= 842.5

    # 戻るは手順 1 へ (手順 3 ではない)
    page.click("#btn-back")
    expect(page.locator('[data-screen="1"]')).to_have_class(re.compile("on"))
    page.check("#mode-normal")


def _goto_step3(page, pdf_path):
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
    page.click("#btn-next")  # 辞書が空なので未確認ガードは出ない
    expect(page.locator('[data-screen="3"]')).to_have_class(re.compile("on"))
    expect(page.locator("#trim-stage svg")).to_be_visible()


def test_ocr_layer_upload_notifies(e2e_page, ocr_layer_pdf):
    page = e2e_page
    page.goto(f"/?token={TOKEN}")
    reset_session(page)
    with page.expect_file_chooser() as fc_info:
        page.click("#btn-pick")
    fc_info.value.set_files(str(ocr_layer_pdf))
    expect(page.locator("#toast")).to_contain_text(
        "OCR 文字のページを 1 ページ検出", timeout=30_000
    )


def test_click_transparent_ocr_text_collects_into_dictionary(e2e_page, ocr_layer_pdf):
    """手順 2 の透明 (未置換の不可視 OCR) 文字をクリックすると `dictSuggest` が発火し、
    「元の語」欄へ取り込まれる (`wireConfirmPick`)。当たり判定は `fill-opacity="0"` でも
    `fill` を残しているため効く (`fill="none"` だと SVG 既定の `pointer-events` が外れる)。
    """
    page = e2e_page
    page.goto(f"/?token={TOKEN}")
    reset_session(page)
    with page.expect_file_chooser() as fc_info:
        page.click("#btn-pick")
    fc_info.value.set_files(str(ocr_layer_pdf))
    expect(page.locator("#filelist-count")).to_contain_text(
        "1 ファイル", timeout=30_000
    )
    page.click("#btn-next")
    expect(page.locator('[data-screen="2"]')).to_have_class(re.compile("on"))

    target = page.locator("#doc-master svg [data-el]", has_text="Header Text")
    expect(target).to_have_count(1)
    target.click()
    expect(page.locator("#dict-src")).to_have_value("Header Text")


def test_confirm_marker_is_drawn_over_replaced_invisible_text_group(
    e2e_page, ocr_layer_pdf
):
    """辞書置換後の確認マーカーは、不可視 OCR 文字の置換結果 `<g><rect/><text/></g>` の
    上に描かれる (`drawChangeMarkers` は対象要素の表示上の外接矩形を使い、`<g>` は子要素の
    箱を合併するので `<text>` 単体のときと同じ位置に置ける)。マーカーの中心 (`cx`/`cy`)
    が置換矩形 (`<rect>`) の左上と一致することで、`<g>` へのラップ後も位置がずれて
    いないと確かめる。
    """
    page = e2e_page
    page.goto(f"/?token={TOKEN}")
    reset_session(page)
    with page.expect_file_chooser() as fc_info:
        page.click("#btn-pick")
    fc_info.value.set_files(str(ocr_layer_pdf))
    expect(page.locator("#filelist-count")).to_contain_text(
        "1 ファイル", timeout=30_000
    )
    page.click("#btn-next")
    expect(page.locator('[data-screen="2"]')).to_have_class(re.compile("on"))
    page.click('[data-tab="dict"]')
    page.fill("#dict-src", "Header Text")
    page.fill("#dict-tgt", "見出し")
    page.click("#dict-add")
    page.click("#btn-reapply")
    expect(page.locator("#doc-master")).to_contain_text("見出し", timeout=15_000)

    page.click('[data-tab="confirm"]')
    expect(page.locator("#confirm-dyn .change-row")).to_have_count(1)
    expect(page.locator("#doc-master svg [data-editor-marks] > g")).to_have_count(1)

    pos = page.evaluate("""() => {
        var svgEl = document.querySelector("#doc-master svg");
        var textEl = svgEl.querySelector('g[data-el] text');
        var groupEl = textEl.closest('[data-el]');
        var rectEl = groupEl.querySelector('rect');
        var circleEl = svgEl.querySelector('[data-editor-marks] circle');
        return {
            markCx: +circleEl.getAttribute('cx'), markCy: +circleEl.getAttribute('cy'),
            rectX: +rectEl.getAttribute('x'), rectY: +rectEl.getAttribute('y'),
        };
    }""")
    assert abs(pos["markCx"] - pos["rectX"]) < 1
    assert abs(pos["markCy"] - pos["rectY"]) < 1


def test_manual_cover_tool_places_cover(e2e_page, ocr_layer_pdf):
    page = e2e_page
    _goto_step3(page, ocr_layer_pdf)
    page.click('[data-tool="cover"]')
    expect(page.locator("#cover-opts")).to_be_visible()
    page.fill("#cover-text", "手動語")
    box = page.locator("#trim-stage svg").bounding_box()
    # ページ座標 (20,120)-(120,140) 付近 (白地の不可視文字の上) をドラッグする
    sx, sy = box["width"] / 300, box["height"] / 200
    page.mouse.move(box["x"] + 20 * sx, box["y"] + 110 * sy)
    page.mouse.down()
    page.mouse.move(box["x"] + 120 * sx, box["y"] + 135 * sy, steps=5)
    page.mouse.up()
    expect(
        page.locator("#trim-stage svg g[data-el] text", has_text="手動語")
    ).to_have_count(1)
    covers = page.evaluate(
        """async () => (await window.rpc("coverList", { fileIndex: 0, pageInFile: 0 })).covers"""
    )
    assert len(covers) == 1 and covers[0]["text"] == "手動語"


def test_manual_cover_drag_past_the_page_edge_still_places_a_cover(
    e2e_page, ocr_layer_pdf
):
    """ページの端をまたいでドラッグしても上書きが置かれる (ページ内へ収める)。

    収めずにサーバへ送ると `addCover` がページ外として拒否し、受け止めが無いため利用者には
    成功も失敗も見えないまま何も起きない。
    """
    page = e2e_page
    _goto_step3(page, ocr_layer_pdf)
    page.click('[data-tool="cover"]')
    page.fill("#cover-text", "端")
    box = page.locator("#trim-stage svg").bounding_box()
    sx, sy = box["width"] / 300, box["height"] / 200
    # ページ右下の外までドラッグする
    page.mouse.move(box["x"] + 250 * sx, box["y"] + 150 * sy)
    page.mouse.down()
    page.mouse.move(
        box["x"] + box["width"] + 120, box["y"] + box["height"] + 120, steps=5
    )
    page.mouse.up()
    # オーバーレイの描画を待ってから RPC を読む。addCover → 再描画の連鎖が終わる前に
    # 評価すると、次のテストの遷移がこの連鎖を途中で断ち切ってしまう。
    expect(page.locator("#trim-stage .cover-box")).to_have_count(1)
    covers = page.evaluate(
        """async () => (await window.rpc("coverList", { fileIndex: 0, pageInFile: 0 })).covers"""
    )
    assert len(covers) == 1
    r = covers[0]["rect"]
    assert r["x"] + r["w"] <= 300.5 and r["y"] + r["h"] <= 200.5


def test_manual_cover_jitter_click_does_not_push_noop_undo(e2e_page, ocr_layer_pdf):
    """1px 程度のジッター付きクリックは `updateCover` の no-op を送らない。

    送ると矩形が変わらない 1 段が Undo スタックへ積まれ、次の Ctrl+Z が「何も起きない」
    ように見える (`rect-overlay.js` の `rectsNearlyEqual`)。Undo 1 回で「置いた」こと自体が
    取り消されることを確かめれば、ジッターの `updateCover` が積まれていないと分かる。
    """
    page = e2e_page
    _goto_step3(page, ocr_layer_pdf)
    page.click('[data-tool="cover"]')
    page.fill("#cover-text", "上書き語")
    box = page.locator("#trim-stage svg").bounding_box()
    sx, sy = box["width"] / 300, box["height"] / 200
    page.mouse.move(box["x"] + 20 * sx, box["y"] + 110 * sy)
    page.mouse.down()
    page.mouse.move(box["x"] + 120 * sx, box["y"] + 135 * sy, steps=5)
    page.mouse.up()
    overlay = page.locator("#trim-stage .cover-box")
    expect(overlay).to_have_count(1)

    # 本体をクリック。ページ座標で 0.5pt (しきい値 1pt 未満) だけずらし、実クリックの
    # 手ブレを再現する。
    ob = overlay.bounding_box()
    cx, cy = ob["x"] + ob["width"] / 2, ob["y"] + ob["height"] / 2
    page.mouse.move(cx, cy)
    page.mouse.down()
    page.mouse.move(cx + sx * 0.5, cy, steps=1)
    page.mouse.up()

    # Ctrl+Z の時点で入力欄にフォーカスが残っていないこと (残っていると Ctrl+Z はブラウザ標準の
    # 取り消しへ譲られ、アプリの Undo に届かない)。上書きを置いた時点でアプリが外している前提を
    # ここで明示し、テストの結果が実行順に依存しないようにする。
    expect(page.locator("#cover-text")).not_to_be_focused()
    page.keyboard.press("Control+z")
    expect(page.locator("#trim-stage .cover-box")).to_have_count(0)


def test_undo_after_typing_a_word_then_placing_a_cover_undoes_the_cover(
    e2e_page, ocr_layer_pdf
):
    """入力欄に語を打ってから範囲を引いて上書きを置き、そのまま Ctrl+Z を押すと上書きが戻る。

    範囲を引いた時点でアプリが入力欄のフォーカスを外すので、Ctrl+Z がアプリの Undo に届く。
    外さないと Ctrl+Z はブラウザ標準の取り消しへ譲られ、上書きは戻らず入力欄の語が消える。
    """
    page = e2e_page
    _goto_step3(page, ocr_layer_pdf)
    page.click('[data-tool="cover"]')
    page.fill("#cover-text", "打った語")
    box = page.locator("#trim-stage svg").bounding_box()
    sx, sy = box["width"] / 300, box["height"] / 200
    page.mouse.move(box["x"] + 20 * sx, box["y"] + 110 * sy)
    page.mouse.down()
    page.mouse.move(box["x"] + 120 * sx, box["y"] + 135 * sy, steps=5)
    page.mouse.up()
    expect(page.locator("#trim-stage .cover-box")).to_have_count(1)
    expect(page.locator("#cover-text")).not_to_be_focused()
    page.keyboard.press("Control+z")
    expect(page.locator("#trim-stage .cover-box")).to_have_count(0)
    # 入力欄の語は消えていない (ブラウザ標準の取り消しに取られていない)
    expect(page.locator("#cover-text")).to_have_value("打った語")


def test_undo_after_typing_a_width_then_placing_a_border_undoes_the_border(
    e2e_page, ocr_layer_pdf
):
    """太さを打ってから枠線を引き、そのまま Ctrl+Z を押すと枠線が戻る (枠線ツールでも同じ)。"""
    page = e2e_page
    _goto_step3(page, ocr_layer_pdf)
    _place_border(page, width="3")
    expect(page.locator("#border-width")).not_to_be_focused()
    page.keyboard.press("Control+z")
    expect(page.locator("#trim-stage .border-box")).to_have_count(0)
    expect(page.locator("#border-width")).to_have_value("3")


def test_border_width_outside_the_html_range_is_rejected_and_the_input_is_restored(
    e2e_page, ocr_layer_pdf
):
    """入力欄の max (20) を越える太さを打って確定すると、サーバへ送らず入力欄を直前の妥当な値へ戻す。

    HTML の `min` / `max` はブラウザの number 入力で強制力が弱く、25 と打てば JS はその値を読める。
    JS が HTML の属性を正典として検査しないと、サーバが拒否した値が入力欄に残ったままになる。
    """
    page = e2e_page
    _goto_step3(page, ocr_layer_pdf)
    page.click('[data-tool="border"]')
    page.fill("#border-width", "3")
    page.press("#border-width", "Enter")  # 次に置く太さを 3 に確定
    page.fill("#border-width", "25")
    page.press("#border-width", "Enter")
    expect(page.locator("#border-width")).to_have_value("3")  # 弾かれて 3 に戻る
    assert page.evaluate("() => window.__state.borderWidth") == 3
    page.fill("#border-width", "0.2")
    page.press("#border-width", "Enter")
    expect(page.locator("#border-width")).to_have_value("3")


def test_manual_cover_resize_and_retext(e2e_page, ocr_layer_pdf):
    page = e2e_page
    _goto_step3(page, ocr_layer_pdf)
    page.click('[data-tool="cover"]')
    page.fill("#cover-text", "初期")
    box = page.locator("#trim-stage svg").bounding_box()
    sx, sy = box["width"] / 300, box["height"] / 200
    page.mouse.move(box["x"] + 20 * sx, box["y"] + 110 * sy)
    page.mouse.down()
    page.mouse.move(box["x"] + 120 * sx, box["y"] + 135 * sy, steps=5)
    page.mouse.up()
    overlay = page.locator("#trim-stage .cover-box")
    expect(overlay).to_have_count(1)

    # 右下ハンドルで伸縮 → updateCover(rect)
    h = overlay.locator(".h.se").bounding_box()
    page.mouse.move(h["x"] + h["width"] / 2, h["y"] + h["height"] / 2)
    page.mouse.down()
    page.mouse.move(h["x"] + 40 * sx, h["y"] + 20 * sy, steps=5)
    page.mouse.up()
    rect = page.evaluate(
        """async () => (await window.rpc("coverList", { fileIndex: 0, pageInFile: 0 })).covers[0].rect"""
    )
    assert rect["w"] > 100 and rect["h"] > 25

    # オーバーレイをクリックして選び、入力欄で語を変える → updateCover(text)
    page.locator("#trim-stage .cover-box").click()
    expect(page.locator("#cover-text")).to_have_value("初期")
    page.fill("#cover-text", "変更後")
    page.press("#cover-text", "Control+Enter")
    expect(
        page.locator("#trim-stage svg g[data-el] text", has_text="変更後")
    ).to_have_count(1)
    text = page.evaluate(
        """async () => (await window.rpc("coverList", { fileIndex: 0, pageInFile: 0 })).covers[0].text"""
    )
    assert text == "変更後"

    # Undo で語が戻る
    page.keyboard.press("Control+z")
    expect(
        page.locator("#trim-stage svg g[data-el] text", has_text="初期")
    ).to_have_count(1)


def test_manual_cover_selected_edit_does_not_leak_into_next_word(
    e2e_page, ocr_layer_pdf
):
    page = e2e_page
    _goto_step3(page, ocr_layer_pdf)
    page.click('[data-tool="cover"]')
    page.fill("#cover-text", "次語")
    box = page.locator("#trim-stage svg").bounding_box()
    sx, sy = box["width"] / 300, box["height"] / 200

    # 1 個目の上書きを「次語」で置く
    page.mouse.move(box["x"] + 20 * sx, box["y"] + 110 * sy)
    page.mouse.down()
    page.mouse.move(box["x"] + 120 * sx, box["y"] + 135 * sy, steps=5)
    page.mouse.up()
    expect(page.locator("#trim-stage .cover-box")).to_have_count(1)

    # クリックで選び、選択中の語だけを別の語へ編集して確定する
    page.locator("#trim-stage .cover-box").click()
    expect(page.locator("#cover-text")).to_have_value("次語")
    page.fill("#cover-text", "選択中に編集した語")
    page.press("#cover-text", "Control+Enter")
    expect(
        page.locator("#trim-stage svg g[data-el] text", has_text="選択中に編集した語")
    ).to_have_count(1)

    # 空白をクリックして選択解除 → 入力欄は「次に置く語」(選択中の編集に汚されていない) へ戻る
    page.mouse.click(box["x"] + 250 * sx, box["y"] + 20 * sy)
    expect(page.locator("#cover-text")).to_have_value("次語")

    # 2 個目の上書きをドラッグで置く → 選択中に編集した語ではなく最初の「次語」が使われる
    page.mouse.move(box["x"] + 20 * sx, box["y"] + 150 * sy)
    page.mouse.down()
    page.mouse.move(box["x"] + 120 * sx, box["y"] + 170 * sy, steps=5)
    page.mouse.up()
    expect(page.locator("#trim-stage .cover-box")).to_have_count(2)
    texts = page.evaluate(
        """async () => (await window.rpc("coverList", { fileIndex: 0, pageInFile: 0 })).covers.map(c => c.text)"""
    )
    assert sorted(texts) == sorted(["選択中に編集した語", "次語"])


def _place_cover(page, word):
    """上書きツールでページ座標 (20,110)-(120,135) へ上書きを 1 つ置く。"""
    page.click('[data-tool="cover"]')
    page.fill("#cover-text", word)
    box = page.locator("#trim-stage svg").bounding_box()
    sx, sy = box["width"] / 300, box["height"] / 200
    page.mouse.move(box["x"] + 20 * sx, box["y"] + 110 * sy)
    page.mouse.down()
    page.mouse.move(box["x"] + 120 * sx, box["y"] + 135 * sy, steps=5)
    page.mouse.up()
    expect(page.locator("#trim-stage .cover-box")).to_have_count(1)


def _select_visible_text(page):
    """ツールを選ばないまま可視文字を 1 つクリックで選び、青枠 (`.sel-box`) が付くまで待つ。"""
    page.locator("#trim-stage svg [data-el]", has_text="visible text").first.click()
    expect(page.locator("#trim-stage .sel-box")).to_have_count(1)


def _open_second_page_in_step3(page, pdf_path):
    """手順 3 で 2 ページ目を開く。絞り込みの既定は「すべてのページ」なので、行をクリックするだけ。"""
    _goto_step3(page, pdf_path)
    page.click('#pagenav-3 .pg-row2[data-g="1"]')
    expect(page.locator("#pgnav-3 .pj-num")).to_have_value("2")


def _advance_step3_to_step4(page):
    """手順 3 から 4 へ進む。ページごとの確認は無いので「書き出しへ」でそのまま進む。"""
    page.click("#btn-next")
    expect(page.locator('[data-screen="4"]')).to_have_class(re.compile("on"))


def _place_border(page, width="2"):
    """枠線ツールでページ座標 (20,110)-(120,135) へ枠線を 1 つ置く。"""
    page.click('[data-tool="border"]')
    expect(page.locator("#border-opts")).to_be_visible()
    page.fill("#border-width", width)
    box = page.locator("#trim-stage svg").bounding_box()
    sx, sy = box["width"] / 300, box["height"] / 200
    page.mouse.move(box["x"] + 20 * sx, box["y"] + 110 * sy)
    page.mouse.down()
    page.mouse.move(box["x"] + 120 * sx, box["y"] + 135 * sy, steps=5)
    page.mouse.up()
    expect(page.locator("#trim-stage .border-box")).to_have_count(1)


def _poll_borders(page, predicate_js, timeout_ms=3000):
    """`borderList` の結果が `predicate_js`（JS の関数式。引数は borders 配列）を満たすまで待ち、
    満たした時点の borders を返す。Playwright の `wait_for_function` に任せる（以前は文字列を
    `eval` で関数に戻して自前でポーリングしていた）。

    2 つの制約を踏まえた形にしてある。
    ① `wait_for_function` の predicate は async 関数を渡しても 1 回しか呼ばれない（呼び出し直後の
    戻り値は Promise で、Promise は常に truthy なのでポーリング側はその場で「満たした」とみなし、
    その後 Promise を await した中身をそのまま返す。中身が false でも再ポーリングされない。実測でも
    `polling="raf"` / 数値ポーリングいずれも同じ挙動だった）。そのため `borderList` の RPC 往復
    （本質的に非同期）は predicate の外に出し、裏で定期取得するタイマーの最新値を、predicate 自身は
    同期関数として読むだけにする（同期 predicate なら `wait_for_function` が正しく再ポーリングする）。
    ② このアプリの応答は CSP（`default-src 'self'`。`unsafe-eval` を許可しない）を持ち、
    `wait_for_function` の predicate 内で `eval` を呼ぶとそこで CSP 違反になる（通常の `evaluate` は
    CDP 経由で CSP の対象にならず通るが、`wait_for_function` のポーリング機構は対象になる。実測で
    確認済み）。そのため `predicate_js`（関数式の文字列）の実体化（`eval` 相当）は通常の `evaluate`
    側で 1 回だけ行い、`wait_for_function` へは実体化済みの関数への参照（JSHandle）を渡す。"""
    # `pred_handle`（evaluate_handle が返す JSHandle）はページ側にリソースを持つので、
    # 成功・タイムアウト・例外のどの経路でも dispose() する。evaluate_handle 自体が例外を投げる
    # 経路もあるため None で初期化してから try に入り、setInterval の起動も try の中（先頭）へ
    # 置いて、以降のどの行が例外を投げても finally の clearInterval / dispose に必ず到達させる。
    pred_handle = None
    try:
        page.evaluate(
            """() => {
                if (window.__bordersPollTimer) return;
                window.__bordersSnapshot = null;
                var tick = function () {
                    window.rpc("borderList", { fileIndex: 0, pageInFile: 0 }).then(function (r) {
                        window.__bordersSnapshot = r.borders;
                    });
                };
                tick();
                window.__bordersPollTimer = setInterval(tick, 100);
            }"""
        )
        # 式がそのまま関数として渡ると Playwright は「呼び出す関数」とみなして即実行してしまうため
        # (evaluate 系 API の標準の解釈)、オブジェクトで包んで関数そのものへの参照だけを取り出す。
        pred_handle = page.evaluate_handle("({fn: " + predicate_js + "})")
        handle = page.wait_for_function(
            """(predObj) => {
                var bs = window.__bordersSnapshot;
                return bs && predObj.fn(bs) ? bs : false;
            }""",
            arg=pred_handle,
            timeout=timeout_ms,
            polling=100,
        )
        return handle.json_value()
    finally:
        page.evaluate(
            """() => {
                if (window.__bordersPollTimer) { clearInterval(window.__bordersPollTimer); window.__bordersPollTimer = null; }
            }"""
        )
        if pred_handle is not None:
            pred_handle.dispose()


def test_border_overlay_resize_and_width_change(e2e_page, ocr_layer_pdf):
    """置いた枠線を角ハンドルで伸縮でき、選んでから太さを変えられる (どちらも Undo 可)。"""
    page = e2e_page
    _goto_step3(page, ocr_layer_pdf)
    _place_border(page, width="2")
    box = page.locator("#trim-stage svg").bounding_box()
    sx, sy = box["width"] / 300, box["height"] / 200

    # 右下ハンドルで伸縮 → updateBorder(rect)
    overlay = page.locator("#trim-stage .border-box")
    h = overlay.locator(".h.se").bounding_box()
    page.mouse.move(h["x"] + h["width"] / 2, h["y"] + h["height"] / 2)
    page.mouse.down()
    page.mouse.move(h["x"] + 40 * sx, h["y"] + 20 * sy, steps=5)
    page.mouse.up()
    borders = _poll_borders(
        page,
        "function (bs) { return bs[0] && bs[0].rect.w > 100 && bs[0].rect.h > 25; }",
    )
    rect = borders[0]["rect"]
    assert rect["w"] > 100 and rect["h"] > 25

    # オーバーレイをクリックして選び、太さを変える → updateBorder(width)
    page.locator("#trim-stage .border-box").click()
    expect(page.locator("#border-width")).to_have_value("2")
    page.fill("#border-width", "5")
    page.press("#border-width", "Enter")
    borders = _poll_borders(
        page, "function (bs) { return bs[0] && bs[0].width === 5; }"
    )
    assert borders[0]["width"] == 5

    # Undo で太さが戻る
    page.keyboard.press("Control+z")
    borders = _poll_borders(
        page, "function (bs) { return bs[0] && bs[0].width === 2; }"
    )
    assert borders[0]["width"] == 2

    # 置いた枠線は右パネル「このページの編集」にも行として出る
    expect(page.locator('#trim-dyn [data-kind="border"]')).to_have_count(1)
    expect(page.locator("#trim-dyn")).to_contain_text("枠線")

    # 選択中の枠線を右パネルの行から削除しても、削除ボタン・入力欄が選択中のまま残らない
    page.locator("#trim-stage .border-box").click()
    expect(page.locator("#trim-stage .border-box.sel")).to_have_count(1)
    page.locator('#trim-dyn [data-kind="border"] [data-del]').click()
    expect(page.locator('#trim-dyn [data-kind="border"]')).to_have_count(0)
    expect(page.locator("#btn-deletesel")).to_be_disabled()
    assert page.evaluate("() => window.__state.borderSel") is None


def test_border_selected_edit_does_not_leak_into_the_next_border(
    e2e_page, ocr_layer_pdf
):
    """選択中に変えた太さが、選択を解いたあとに置く枠線へ紛れ込まない。"""
    page = e2e_page
    _goto_step3(page, ocr_layer_pdf)
    _place_border(page, width="2")
    page.locator("#trim-stage .border-box").click()
    page.fill("#border-width", "7")
    page.press("#border-width", "Enter")
    # 太さの確定 (`commitBorderStyle`) は `updateBorder` → `afterEdit` の RPC 往復を挟み、
    # ページ SVG の再取得・再マウントを伴う (枠線の太さそのものが SVG の `stroke-width`
    # なので、変更を反映するには描き直しが要る)。この再マウントが終わる前に 2 本目を
    # 置き始めると、2 本目の追加 (`addBorder` → `afterEdit`) の再描画と競合し、
    # `rect-overlay.js` の `draw` が古い一覧の結果で新しい描画を上書きしてしまう
    # (どちらの HTTP 応答が先に返るかは保証されない)。反映後の SVG (`stroke-width="7"`)
    # を待ってから次へ進み、2 つの再描画が重ならないようにする。
    expect(page.locator("#trim-stage svg rect[data-el]").first).to_have_attribute(
        "stroke-width", "7"
    )

    # 空白をドラッグすると選択が解け、2 本目は「次に置く枠線」の太さ 2 で置かれる
    box = page.locator("#trim-stage svg").bounding_box()
    sx, sy = box["width"] / 300, box["height"] / 200
    page.mouse.move(box["x"] + 150 * sx, box["y"] + 40 * sy)
    page.mouse.down()
    page.mouse.move(box["x"] + 250 * sx, box["y"] + 80 * sy, steps=5)
    page.mouse.up()
    expect(page.locator("#trim-stage .border-box")).to_have_count(2)
    widths = page.evaluate(
        """async () => (await window.rpc("borderList", { fileIndex: 0, pageInFile: 0 })).borders.map(b => b.width)"""
    )
    assert sorted(widths) == [2, 7]


def test_border_delete_button_removes_border_selected_with_border_tool(
    e2e_page, ocr_layer_pdf
):
    """枠線ツールのままクリックで選んだ枠線を、「削除」ボタンで消せる。"""
    page = e2e_page
    _goto_step3(page, ocr_layer_pdf)
    _place_border(page)
    page.locator("#trim-stage .border-box").click()
    expect(page.locator("#trim-stage .border-box.sel")).to_have_count(1)
    page.click("#btn-deletesel")
    expect(page.locator("#trim-stage .border-box")).to_have_count(0)
    borders = page.evaluate(
        """async () => (await window.rpc("borderList", { fileIndex: 0, pageInFile: 0 })).borders"""
    )
    assert borders == []


def test_manual_cover_delete_button_removes_cover_selected_with_cover_tool(
    e2e_page, ocr_layer_pdf
):
    """上書きツールのままクリックで選んだ上書きを、「削除」ボタンで消せる。"""
    page = e2e_page
    _goto_step3(page, ocr_layer_pdf)
    _place_cover(page, "消す語")
    page.locator("#trim-stage .cover-box").click()
    expect(page.locator("#trim-stage .cover-box.sel")).to_have_count(1)
    page.click("#btn-deletesel")
    expect(page.locator("#trim-stage .cover-box")).to_have_count(0)
    covers = page.evaluate(
        """async () => (await window.rpc("coverList", { fileIndex: 0, pageInFile: 0 })).covers"""
    )
    assert covers == []


def test_delete_button_is_disabled_until_something_is_selected(e2e_page, ocr_layer_pdf):
    """何も選んでいない間は「削除」ボタンを押せない (押しても何も起きない状態を見た目で示す)。"""
    page = e2e_page
    _goto_step3(page, ocr_layer_pdf)
    expect(page.locator("#btn-deletesel")).to_be_disabled()
    _select_visible_text(page)
    expect(page.locator("#btn-deletesel")).to_be_enabled()
    page.click("#btn-deletesel")
    expect(page.locator("#trim-stage .sel-box")).to_have_count(0)
    expect(page.locator("#btn-deletesel")).to_be_disabled()


def test_delete_button_is_enabled_by_a_border_selection_and_disabled_right_after_deleting(
    e2e_page, ocr_layer_pdf
):
    """枠線を選んだときに「削除」ボタンが有効になり、削除した直後には (一覧の再取得を待たず) 無効に戻る。

    削除の直後は `S.borderSel` に削除済みの id が残ったまま `render()` が走るため、以前は非同期の
    一覧再取得が届くまで一瞬ボタンが有効のままだった。削除のハンドラで選択を即座に解く。
    """
    page = e2e_page
    _goto_step3(page, ocr_layer_pdf)
    _place_border(page)
    page.locator("#trim-stage .border-box").click()
    expect(page.locator("#btn-deletesel")).to_be_enabled()
    page.click("#btn-deletesel")
    # 削除の RPC 往復を待たずに、クリック直後の同期処理で無効になっていること
    assert page.evaluate("() => window.__state.borderSel") is None
    assert (
        page.evaluate("() => document.getElementById('btn-deletesel').disabled") is True
    )
    expect(page.locator("#btn-deletesel")).to_be_disabled()
    expect(page.locator("#trim-stage .border-box")).to_have_count(0)


def test_deleting_a_selected_border_restores_the_width_input_to_the_next_value(
    e2e_page, ocr_layer_pdf
):
    """選択中の枠線の太さを変えてから削除すると、入力欄は「次に置く太さ」へ戻る。

    削除ボタンのハンドラは選択を `clearBorderSel` 経由で解く（`S.borderSel = null` の直接代入だと
    `clearOverlaySel` の `onSelect(null)` が呼ばれず、入力欄に削除済みの枠線の値が残る。次に置く枠線は
    `S.borderWidth` で置かれるため、表示と実際が食い違っていた）。
    """
    page = e2e_page
    _goto_step3(page, ocr_layer_pdf)
    _place_border(page, width="3")
    page.locator("#trim-stage .border-box").click()
    expect(page.locator("#border-width")).to_have_value("3")
    page.fill("#border-width", "7")
    page.press("#border-width", "Enter")
    _poll_borders(page, "function (bs) { return bs[0] && bs[0].width === 7; }")
    page.click("#btn-deletesel")
    expect(page.locator("#trim-stage .border-box")).to_have_count(0)
    # 入力欄は選択中の値 (7) ではなく「次に置く太さ」(3) へ戻る
    expect(page.locator("#border-width")).to_have_value("3")
    assert page.evaluate("() => window.__state.borderWidth") == 3


def test_switching_tool_clears_element_selection(e2e_page, ocr_layer_pdf):
    """ツールを切り替えると青枠の選択が解け、上書きの緑枠と同時に残らない。"""
    page = e2e_page
    _goto_step3(page, ocr_layer_pdf)
    _select_visible_text(page)
    page.click('[data-tool="cover"]')
    expect(page.locator("#trim-stage .sel-box")).to_have_count(0)
    assert (
        page.evaluate("() => Object.keys(window.__state.elSel['0:0'] || {}).length")
        == 0
    )


def test_element_click_selection_works_while_a_tool_is_active(e2e_page, ocr_layer_pdf):
    """「選択」タブが無くなっても、どのツール中でもクリックで要素を選んで削除できる。"""
    page = e2e_page
    _goto_step3(page, ocr_layer_pdf)
    page.click('[data-tool="crop"]')
    page.locator("#trim-stage svg [data-el]", has_text="visible text").first.click()
    expect(page.locator("#trim-stage .sel-box")).to_have_count(1)
    page.click("#btn-deletesel")
    expect(page.locator("#trim-stage .sel-box")).to_have_count(0)
    expect(
        page.locator("#trim-stage svg [data-el]", has_text="visible text")
    ).to_have_count(0)


def test_pressing_the_active_tool_again_returns_to_no_tool(e2e_page, ocr_layer_pdf):
    """押下中のタブをもう一度押すと無選択へ戻り、ツール固有の入力欄が消える。"""
    page = e2e_page
    _goto_step3(page, ocr_layer_pdf)
    page.click('[data-tool="border"]')
    expect(page.locator("#border-opts")).to_be_visible()
    page.click('[data-tool="border"]')
    expect(page.locator("#border-opts")).to_be_hidden()
    expect(page.locator('.float-tools [data-tool][aria-pressed="true"]')).to_have_count(
        0
    )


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
    """既定の 1280x720 で、どのツールでも浮かぶツールバーが見切れず 1 行に収まる。
    移動ツールの帯が 1280px で 32px はみ出し、右端の「削除」が切れていた不具合の再発防止。"""
    page = e2e_page
    assert page.viewport_size == {"width": 1280, "height": 720}
    _goto_step3(page, FIXTURE)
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
    """ページ外へはみ出すドラッグの直後にツールを無選択へ戻しても、次の要素クリックが
    握り潰されない (`S.dragMoved` がツール切替のたびにリセットされることの回帰確認)。"""
    page = e2e_page
    _goto_step3(page, ocr_layer_pdf)
    page.click('[data-tool="crop"]')
    box = page.locator("#trim-stage svg").bounding_box()
    # ページ内から始めて、ページ (svg) の外まで大きくはみ出した位置で離す。
    # mouseup の target は svg の子孫ではなくなるため、後続の click は svg の
    # click リスナー (S.dragMoved を消費する側) へ届かない。
    page.mouse.move(box["x"] + 10, box["y"] + 10)
    page.mouse.down()
    page.mouse.move(5, 5, steps=5)
    page.mouse.up()
    page.click('[data-tool="crop"]')  # 押下中のタブの再クリックで無選択へ戻す
    page.locator("#trim-stage svg [data-el]", has_text="visible text").first.click()
    expect(page.locator("#trim-stage .sel-box")).to_have_count(1)


def test_click_after_offpage_drag_and_overlay_select_selects_in_one_click(
    e2e_page, ocr_layer_pdf
):
    """ページ外へはみ出すドラッグで枠線を置いた直後に、その箱をクリックして選んでも
    `S.dragMoved` が消費されずに残らない。続けて要素をクリックすれば 1 回で選択される。

    箱の mousedown はキャンバスの mousedown ハンドラへ届かない (箱側が stopPropagation する) ため、
    そこにリセットを置く形では `S.dragMoved` が消費されずに残る。window の capture フェーズで
    「次の mousedown が来たら用済み」と 1 箇所で持つことで、経路を個別に塞がずに済む。

    箱をクリックした直後の値は `window.__state`(E2E 用の読み取り窓)で直接確かめる。箱は
    `background: transparent` でも div 全面が pointer-events を奪うため、箱が覆う位置で
    「続けて要素をクリック」しても実ブラウザではその要素へ届かず (クリックは箱を再選択する
    だけになり)、`.sel-box` の有無では箱の mousedown が漏れをそのまま検出できない。次の
    要素クリックは箱と重ならない位置で行い、1 回で選べることの回帰確認として添える。
    """
    page = e2e_page
    _goto_step3(page, ocr_layer_pdf)
    page.click('[data-tool="border"]')
    box = page.locator("#trim-stage svg").bounding_box()
    sx, sy = box["width"] / 300, box["height"] / 200
    # ページの右下の外までドラッグして枠線を置く (S.dragMoved が true のまま残る操作)。
    # x=200 起点にして、後で使う「visible text」(x=20, y=150) を箱が覆わないようにする
    # (`.border-box` は `background: transparent` でも div 全面が pointer-events を奪うため、
    # 重なると次のクリックが箱に取られてしまい要素を選べない)。
    page.mouse.move(box["x"] + 200 * sx, box["y"] + 20 * sy)
    page.mouse.down()
    page.mouse.move(
        box["x"] + box["width"] + 80, box["y"] + box["height"] + 80, steps=5
    )
    page.mouse.up()
    expect(page.locator("#trim-stage .border-box")).to_have_count(1)
    assert page.evaluate("() => window.__state.dragMoved") is True
    # 置いた箱をクリックして選ぶ (箱側が stopPropagation するのでキャンバスの mousedown は走らない)
    page.locator("#trim-stage .border-box").click()
    expect(page.locator("#trim-stage .border-box.sel")).to_have_count(1)
    # 本題: 箱の mousedown だけでも `S.dragMoved` が用済みになっていること
    # (修正前は true のまま残り、次に svg 側で拾う click を誤って握り潰す)
    assert page.evaluate("() => window.__state.dragMoved") is False
    # 続けて要素をクリック → 1 回で選ばれること (箱と重ならない要素なので実クリックが届く)
    page.locator("#trim-stage svg [data-el]", has_text="visible text").first.click()
    expect(page.locator("#trim-stage .sel-box")).to_have_count(1)


def test_back_from_step4_keeps_page_and_clears_selection(
    e2e_page, ocr_layer_two_page_pdf
):
    """「戻る」で手順 4 から 3 へ戻ると、見ていたページのまま選択が解けている。"""
    page = e2e_page
    _open_second_page_in_step3(page, ocr_layer_two_page_pdf)
    _select_visible_text(page)
    _advance_step3_to_step4(page)
    page.click("#btn-back")
    expect(page.locator('[data-screen="3"]')).to_have_class(re.compile("on"))
    expect(page.locator("#pgnav-3 .pj-num")).to_have_value("2")
    expect(page.locator("#trim-stage svg")).to_be_visible()
    expect(page.locator("#trim-stage .sel-box")).to_have_count(0)


def test_stepbar_back_to_step3_keeps_page_and_resets_tool(
    e2e_page, ocr_layer_two_page_pdf
):
    """ステップバーで手順 4 から 3 へ戻ると、見ていたページのままツールが無選択に戻る。"""
    page = e2e_page
    _open_second_page_in_step3(page, ocr_layer_two_page_pdf)
    page.click('[data-tool="cover"]')
    expect(page.locator("#cover-opts")).to_be_visible()
    _advance_step3_to_step4(page)
    page.click('#stepbar .step[data-step="3"]')
    expect(page.locator('[data-screen="3"]')).to_have_class(re.compile("on"))
    expect(page.locator("#pgnav-3 .pj-num")).to_have_value("2")
    expect(page.locator('.float-tools [data-tool][aria-pressed="true"]')).to_have_count(
        0
    )
    expect(page.locator("#cover-opts")).to_be_hidden()


def test_back_from_step3_to_step2_keeps_page(e2e_page, ocr_layer_two_page_pdf):
    """「戻る」で手順 3 から 2 へ戻っても、見ていたページのまま。"""
    page = e2e_page
    _open_second_page_in_step3(page, ocr_layer_two_page_pdf)
    page.click("#btn-back")
    expect(page.locator('[data-screen="2"]')).to_have_class(re.compile("on"))
    expect(page.locator("#pgnav-2 .pj-num")).to_have_value("2")


def test_all_scanned_pdf_shows_banner_and_skips_step2_without_a_dialog(
    e2e_page, scanned_pdf
):
    """全ページが純スキャン: 手順 1 にバナーとバッジが出て、「次へ」でそのまま手順 3 へ進む。"""
    page = e2e_page
    page.goto(f"/?token={TOKEN}")
    reset_session(page)
    with page.expect_file_chooser() as fc_info:
        page.click("#btn-pick")
    fc_info.value.set_files(str(scanned_pdf))
    expect(page.locator("#filelist-count")).to_contain_text(
        "1 ファイル", timeout=30_000
    )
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
    expect(page.locator("#nav-hint")).to_contain_text("削除・枠線の編集に進みます")

    page.click("#btn-next")
    expect(page.locator('[data-screen="3"]')).to_have_class(re.compile("on"))
    expect(page.locator("#trim-dyn")).to_contain_text("スキャン画像のページの使い方")
    # 「戻る」は手順 1 へ (手順 2 を飛ばしたので)
    page.click("#btn-back")
    expect(page.locator('[data-screen="1"]')).to_have_class(re.compile("on"))
    page.click("#btn-next")
    page.click("#btn-next")  # 「書き出しへ」
    expect(page.locator('[data-screen="4"]')).to_have_class(re.compile("on"))
    expect(page.locator("#export-summary")).to_contain_text(
        "対象外（スキャン画像） 1 ページ"
    )
    expect(page.locator('#stepbar .step[data-step="2"]')).to_be_hidden()
    page.click("#btn-back")
    expect(page.locator('[data-screen="3"]')).to_have_class(re.compile("on"))


def test_mixed_scanned_and_vector_pdfs_hide_scanned_rows_without_a_dialog(
    e2e_page, scanned_pdf, vector_pdf
):
    """スキャン PDF とベクター PDF が混在するときはモーダルを出さず手順 2 へ進む。

    バナーとバッジは混在用の見せ方になり、手順 2 に入った時点の表示ページはベクター側になる
    (スキャンを先に読み込んで通し index 0 がスキャンページになる構成で確かめる)。
    """
    page = e2e_page
    page.goto(f"/?token={TOKEN}")
    reset_session(page)
    with page.expect_file_chooser() as fc_info:
        page.click("#btn-pick")
    fc_info.value.set_files([str(scanned_pdf), str(vector_pdf)])
    expect(page.locator("#filelist-count")).to_contain_text(
        "2 ファイル", timeout=30_000
    )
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

    page.click("#btn-next")
    expect(page.locator('[data-screen="2"]')).to_have_class(re.compile("on"))
    # 表示中のページはスキャンページ (通し 0) ではなくベクター側
    expect(page.locator("#pgnav-2 .pj-file")).to_have_value("1")
    assert page.evaluate("() => window.__state.page") == 1
    assert page.evaluate("() => window.__state.scanned") == [True, False]
    # 手順 2 上部のまとめにも「対象外 1」
    expect(page.locator("#pagenav .pl-title")).to_contain_text("対象外 1")

    # 手順 3 へ進み、戻ると手順 2 のベクターページに戻る (3→2 のまま)
    page.click("#btn-next")
    expect(page.locator('[data-screen="3"]')).to_have_class(re.compile("on"))
    page.click("#btn-back")
    expect(page.locator('[data-screen="2"]')).to_have_class(re.compile("on"))
    assert page.evaluate("() => window.__state.page") == 1


def test_page_jump_moves_by_number_and_arrows_including_pages_hidden_from_the_rail(
    e2e_page, ocr_layer_two_page_pdf
):
    """画面下の「ページへ移動」: 番号 + 移動 / Enter / 前後ボタンで表示ページが変わる。
    手順 2 のレールは辞書に一致したページだけを出すが、移動はどのページへも効く。"""
    page = e2e_page
    page.goto(f"/?token={TOKEN}")
    reset_session(page)
    with page.expect_file_chooser() as fc_info:
        page.click("#btn-pick")
    fc_info.value.set_files(str(ocr_layer_two_page_pdf))
    expect(page.locator("#filelist-count")).to_contain_text(
        "1 ファイル", timeout=30_000
    )
    page.click("#btn-next")
    expect(page.locator('[data-screen="2"]')).to_have_class(re.compile("on"))
    # 辞書が空なのでレールに行は無いが、番号で 2 ページ目へ行ける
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
    page.click("#btn-next")
    expect(page.locator('[data-screen="3"]')).to_have_class(re.compile("on"))
    expect(page.locator("#pgnav-3 .pj-num")).to_have_value("1")
    page.click('#pgnav-3 [data-pj="next"]')
    expect(page.locator("#pgnav-3 .pj-num")).to_have_value("2")


def test_page_jump_file_select_resets_number_and_arrows_cross_files(
    e2e_page, vector_pdf, ocr_layer_two_page_pdf
):
    """ファイル選択を変えても番号を 1 と上限に戻すだけで移動せず、「移動」で確定する。
    前後ボタンは通し番号なのでファイルをまたぐ。"""
    page = e2e_page
    page.goto(f"/?token={TOKEN}")
    reset_session(page)
    with page.expect_file_chooser() as fc_info:
        page.click("#btn-pick")
    fc_info.value.set_files([str(vector_pdf), str(ocr_layer_two_page_pdf)])
    expect(page.locator("#filelist-count")).to_contain_text(
        "2 ファイル", timeout=30_000
    )
    page.click("#btn-next")
    expect(page.locator('[data-screen="2"]')).to_have_class(re.compile("on"))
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


def _open_dict(page):
    """手順 2 の辞書タブを開き、1 語 (Revenue) を足す。"""
    page.goto(f"/?token={TOKEN}")
    reset_session(page)
    with page.expect_file_chooser() as fc_info:
        page.click("#btn-pick")
    fc_info.value.set_files(FIXTURE)
    expect(page.locator("#filelist-count")).to_contain_text("1 ファイル")
    page.click("#btn-next")
    page.click('[data-tab="dict"]')
    page.fill("#dict-src", "Revenue")
    page.fill("#dict-tgt", "売上")
    page.click("#dict-add")
    expect(page.locator("#dict-unsaved")).to_be_visible()


def _import_dict(page, name, *sources):
    words = [{"source": s, "target": "x"} for s in sources]
    body = json.dumps(words).encode()
    with page.expect_file_chooser() as fc_info:
        page.click("#btn-dict-import")
    fc_info.value.set_files(
        [{"name": name, "mimeType": "application/json", "buffer": body}]
    )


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
    page.click(f'#dict-ask [data-mode="{mode}"]')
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
    page.goto(f"/?token={TOKEN}")
    reset_session(page)
    with page.expect_file_chooser() as fc_info:
        page.click("#btn-pick")
    fc_info.value.set_files(FIXTURE)
    expect(page.locator("#filelist-count")).to_contain_text(
        "1 ファイル", timeout=30_000
    )
    page.click("#btn-next")
    page.click('[data-tab="dict"]')
    for i in range(30):
        page.fill("#dict-src", f"word{i:02d}")
        page.fill("#dict-tgt", f"語{i:02d}")
        page.click("#dict-add")
        expect(page.locator("#dict-count")).to_have_text(f"（{i + 1} 件）")

    # scrollIntoView は overflow:hidden の枠でもスクロールしてしまうため、ホイールで確かめる
    box = page.locator("#dict-rows").bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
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
    page.goto(f"/?token={TOKEN}")
    reset_session(page)
    with page.expect_file_chooser() as fc_info:
        page.click("#btn-pick")
    fc_info.value.set_files(
        [
            {
                "name": "broken.pdf",
                "mimeType": "application/pdf",
                "buffer": b"%PDF-1.4 broken",
            }
        ]
    )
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


def test_info_toast_replaces_sticky_error(e2e_page):
    page = e2e_page
    page.goto(f"/?token={TOKEN}")
    toast = page.locator("#toast")
    page.evaluate("() => window.__toast('失敗', 'error')")
    expect(toast).to_have_class(re.compile(r"\bsticky\b"))
    page.evaluate("() => window.__toast('知らせ')")
    expect(toast).to_contain_text("知らせ")
    expect(toast).not_to_have_class(re.compile(r"\bsticky\b"))
    expect(toast).not_to_have_class(re.compile(r"\bon\b"), timeout=10_000)


def test_dict_target_textarea_enter_newline_ctrl_enter_adds(e2e_page):
    page = e2e_page
    page.goto(f"/?token={TOKEN}")
    reset_session(page)
    with page.expect_file_chooser() as fc_info:
        page.click("#btn-pick")
    fc_info.value.set_files(FIXTURE)
    expect(page.locator("#filelist-count")).to_contain_text(
        "1 ファイル", timeout=30_000
    )
    page.click("#btn-next")
    page.click('[data-tab="dict"]')
    page.fill("#dict-src", "X")
    page.click("#dict-tgt")
    page.keyboard.type("売上")
    page.keyboard.press("Enter")
    page.keyboard.type("総利益")
    page.keyboard.press("Control+Enter")
    expect(page.locator("#dict-count")).to_have_text("（1 件）")
    expect(page.locator("#dict-rows .tgt")).to_have_text("売上↵総利益")


def test_dict_target_textarea_height_is_two_to_four_lines(e2e_page):
    page = e2e_page
    page.goto(f"/?token={TOKEN}")
    reset_session(page)
    with page.expect_file_chooser() as fc_info:
        page.click("#btn-pick")
    fc_info.value.set_files(FIXTURE)
    expect(page.locator("#filelist-count")).to_contain_text(
        "1 ファイル", timeout=30_000
    )
    page.click("#btn-next")
    page.click('[data-tab="dict"]')
    measure = """() => { const t = document.getElementById("dict-tgt");
        const cs = getComputedStyle(t); const line = parseFloat(cs.lineHeight);
        const pad = parseFloat(cs.paddingTop) + parseFloat(cs.paddingBottom);
        return {lines: (t.clientHeight - pad) / line, h: t.clientHeight, sh: t.scrollHeight}; }"""
    empty = page.evaluate(measure)
    assert abs(empty["lines"] - 2) < 0.1
    page.fill("#dict-tgt", "\n".join("行%d" % i for i in range(4)))
    four = page.evaluate(measure)
    assert four["sh"] <= four["h"] + 1
    page.fill("#dict-tgt", "\n".join("行%d" % i for i in range(6)))
    six = page.evaluate(measure)
    assert abs(six["h"] - four["h"]) <= 1
    assert six["sh"] > six["h"]


def test_confirm_list_shows_newline_mark_for_multiline_target(e2e_page, ocr_layer_pdf):
    page = e2e_page
    page.goto(f"/?token={TOKEN}")
    reset_session(page)
    with page.expect_file_chooser() as fc_info:
        page.click("#btn-pick")
    fc_info.value.set_files(str(ocr_layer_pdf))
    expect(page.locator("#filelist-count")).to_contain_text(
        "1 ファイル", timeout=30_000
    )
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


# ── 手順 3 の「移動」ツール ──
# `vector_pdf` は 300 x 200pt。"Header A" (基線 y=50・14pt) だけを囲む範囲をページ座標で持つ。
_MOVE_PICK_RECT = (40, 30, 140, 60)


def _page_to_client(page, x, y):
    """ページ座標 (pt) → 画面座標 (px)。手順 3 のページ SVG の実寸から換算する。"""
    box = page.locator("#trim-stage svg").bounding_box()
    return box["x"] + x * box["width"] / 300, box["y"] + y * box["height"] / 200


def _select_header_with_move_tool(page):
    """移動ツールで "Header A" を囲み、選択枠が出るまで待って選んだ要素 id を返す。"""
    page.click('[data-tool="move"]')
    x0, y0, x1, y1 = _MOVE_PICK_RECT
    page.mouse.move(*_page_to_client(page, x0, y0))
    page.mouse.down()
    page.mouse.move(*_page_to_client(page, x1, y1), steps=5)
    page.mouse.up()
    expect(page.locator("#trim-stage .move-box")).to_have_count(1)
    ids = page.evaluate("() => window.__state.moveSel.elIds")
    assert len(ids) == 1
    return ids[0]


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


def _wait_movesel_x(page, old_x):
    """選んだ要素の箱の和 (`S.moveSel.limit.x`) が old_x から変わるまで待つ。"""
    page.wait_for_function(
        "(old) => { var s = window.__state.moveSel; return !!s && Math.abs(s.limit.x - old) > 1e-6; }",
        arg=old_x,
        timeout=10_000,
    )


def _select_region_bbox_x(page):
    """`selectRegion` を広い範囲で呼び直し、"Header A" の外接矩形の x を返す。"""
    return page.evaluate(
        """async () => (await window.rpc("selectRegion", {
            fileIndex: 0, pageInFile: 0, rect: { x: 0, y: 0, w: 300, h: 62 } })).bbox.x"""
    )


def test_move_tool_drag_moves_and_undo_restores(e2e_page, vector_pdf):
    """移動ツールで囲んだ文字を選択枠ごとドラッグすると、離した時点でサーバが動かし、
    Ctrl+Z で元の位置へ戻る。"""
    page = e2e_page
    _goto_step3(page, vector_pdf)
    el_id = _select_header_with_move_tool(page)
    x0 = _el_x(page, el_id)

    ob = page.locator("#trim-stage .move-box").bounding_box()
    cx, cy = ob["x"] + ob["width"] / 2, ob["y"] + ob["height"] / 2
    page.mouse.move(cx, cy)
    page.mouse.down()
    page.mouse.move(cx + 50, cy, steps=5)
    page.mouse.up()
    moved_x = _wait_el_x(page, el_id, x0, changed=True)
    assert moved_x > x0
    # 選択は保たれ、枠も残る
    expect(page.locator("#trim-stage .move-box")).to_have_count(1)

    page.keyboard.press("Control+z")
    _wait_el_x(page, el_id, x0, changed=False)


def _replace_and_goto_step3(page, pdf, source, target, joined=False):
    """`pdf` の `source` を辞書で `target` へ置換してから手順 3 へ進む。`joined` は折返しを
    連結して取り込んだ語 (複数行に一致させる) として登録する。"""
    page.goto(f"/?token={TOKEN}")
    reset_session(page)
    with page.expect_file_chooser() as fc_info:
        page.click("#btn-pick")
    fc_info.value.set_files(str(pdf))
    expect(page.locator("#filelist-count")).to_contain_text(
        "1 ファイル", timeout=30_000
    )
    page.click("#btn-next")
    page.evaluate(
        "(a) => window.rpc('dictAdd', a)",
        {"source": source, "target": target, "joined": joined},
    )
    page.click('[data-tab="dict"]')
    page.click("#btn-reapply")
    expect(page.locator("#doc-master")).to_contain_text(target, timeout=15_000)
    page.click("#btn-next")
    expect(page.locator("#trim-stage")).to_contain_text(target, timeout=15_000)


def _pick_glyphs(page, text, pad=6):
    """移動ツールで、見えている `text` のすぐ外 (pad px) を囲む。文字の画面上の矩形を返す。"""
    page.click('[data-tool="move"]')
    r = page.locator("#trim-stage svg [data-el]", has_text=text).first.bounding_box()
    page.mouse.move(r["x"] - pad, r["y"] - pad)
    page.mouse.down()
    page.mouse.move(r["x"] + r["width"] + pad, r["y"] + r["height"] + pad, steps=5)
    page.mouse.up()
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
    """選択中の矢印キーは 1pt、Shift+矢印は 10pt 動かす (押すたびに 1 回の移動)。"""
    page = e2e_page
    _goto_step3(page, vector_pdf)
    _select_header_with_move_tool(page)
    x0 = _select_region_bbox_x(page)

    page.keyboard.press("ArrowRight")
    _wait_movesel_x(page, x0)
    assert _select_region_bbox_x(page) == pytest.approx(x0 + 1)

    page.keyboard.press("Shift+ArrowRight")
    _wait_movesel_x(page, x0 + 1)
    assert _select_region_bbox_x(page) == pytest.approx(x0 + 11)


def test_ocr_page_selects_only_editable_text(e2e_page, ocr_layer_pdf):
    """見えている字が画像のページでは、置いた文字だけを選んで直せる。動かすことはできない。"""
    page = e2e_page
    _goto_step3(page, ocr_layer_pdf)
    page.click('[data-tool="cover"]')
    page.fill("#cover-text", "注記")
    box = page.locator("#trim-stage svg").bounding_box()
    x, y = box["x"] + box["width"] * 0.3, box["y"] + box["height"] * 0.6
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 90, y + 40, steps=5)
    page.mouse.up()
    expect(page.locator("#trim-stage .cover-box")).to_have_count(1)
    page.click('[data-tool="move"]')
    # 画像の字のクリックは、使う道具を知らせる
    page.mouse.click(box["x"] + box["width"] * 0.3, box["y"] + box["height"] * 0.3)
    expect(page.locator("#toast")).to_contain_text("「文字追加」で直してください")
    expect(page.locator("#trim-stage .move-box")).to_have_count(0)
    page.mouse.click(x + 45, y + 20)
    expect(page.locator("#trim-stage .move-box")).to_have_count(1)
    expect(page.locator("#trim-stage .move-box .h")).to_have_count(0)
    expect(page.locator("#te-text")).to_have_value("注記")
    expect(page.locator("#scale-w")).to_be_disabled()
    expect(page.locator("#btn-cut")).to_be_disabled()
    before = page.locator("#trim-stage .move-box").bounding_box()
    page.keyboard.press("ArrowRight")
    page.wait_for_timeout(200)
    assert page.locator("#trim-stage .move-box").bounding_box() == before
    page.fill("#te-text", "訂正")
    page.click("#te-apply-one")
    expect(page.locator("#trim-stage svg")).to_contain_text("訂正")


def test_move_tool_empty_region_toasts_and_escape_clears(e2e_page, vector_pdf):
    """何も完全に入らない範囲は案内を出して終わり、選択中の Esc とツールの押し直しは選択を解く。"""
    page = e2e_page
    _goto_step3(page, vector_pdf)
    _select_header_with_move_tool(page)
    page.keyboard.press("Escape")
    expect(page.locator("#trim-stage .move-box")).to_have_count(0)
    assert page.evaluate("() => window.__state.moveSel") is None

    # 何も無い右上の余白を囲む
    page.mouse.move(*_page_to_client(page, 200, 10))
    page.mouse.down()
    page.mouse.move(*_page_to_client(page, 280, 40), steps=5)
    page.mouse.up()
    expect(page.locator("#toast")).to_contain_text("範囲に完全に入る要素がありません")
    expect(page.locator("#trim-stage .move-box")).to_have_count(0)

    # 選び直してからツールを押し直すと、ツールも選択も外れる
    page.click(
        '[data-tool="move"]'
    )  # いったん外す (_select_header_with_move_tool が押し直す)
    _select_header_with_move_tool(page)
    page.click('[data-tool="move"]')
    expect(page.locator('.float-tools [data-tool][aria-pressed="true"]')).to_have_count(
        0
    )
    expect(page.locator("#trim-stage .move-box")).to_have_count(0)


def test_move_tool_escape_during_drag_cancels_preview(e2e_page, vector_pdf):
    """選択枠をドラッグ中に Esc を押すと、プレビューの transform が外れ、離しても移動しない。"""
    page = e2e_page
    _goto_step3(page, vector_pdf)
    el_id = _select_header_with_move_tool(page)
    x0 = _el_x(page, el_id)
    bbox_x0 = _select_region_bbox_x(page)
    node = page.locator(f'#trim-stage svg [data-el="{el_id}"]')
    orig_transform = node.get_attribute("transform")

    ob = page.locator("#trim-stage .move-box").bounding_box()
    cx, cy = ob["x"] + ob["width"] / 2, ob["y"] + ob["height"] / 2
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
    assert _select_region_bbox_x(page) == pytest.approx(bbox_x0)


def test_move_tool_arrow_down_moves_down_by_1(e2e_page, vector_pdf):
    """ArrowDown は下へ 1pt (dy の符号がサーバの y 軸の向きと合っている)。"""
    page = e2e_page
    _goto_step3(page, vector_pdf)
    _select_header_with_move_tool(page)
    y0 = page.evaluate(
        """async () => (await window.rpc("selectRegion", {
            fileIndex: 0, pageInFile: 0, rect: { x: 0, y: 0, w: 300, h: 62 } })).bbox.y"""
    )

    page.keyboard.press("ArrowDown")
    page.wait_for_function(
        "(old) => { var s = window.__state.moveSel; return !!s && Math.abs(s.limit.y - old) > 1e-6; }",
        arg=y0,
        timeout=10_000,
    )
    y1 = page.evaluate(
        """async () => (await window.rpc("selectRegion", {
            fileIndex: 0, pageInFile: 0, rect: { x: 0, y: 0, w: 300, h: 64 } })).bbox.y"""
    )
    assert y1 == pytest.approx(y0 + 1)


# ── 移動ツールの切り取り・コピー・貼り付け ──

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
    _goto_step3(page, vector_two_page_pdf)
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
    _goto_step3(page, vector_pdf)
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
    _goto_step3(page, vector_two_page_pdf)
    _select_header_with_move_tool(page)
    page.keyboard.press("Control+x")
    expect(page.locator(_CUT_MARKS)).to_have_count(1)
    expect(page.locator("#btn-paste")).to_be_enabled()

    _goto_page_in_step3(page, 1)
    expect(page.locator(_CUT_MARKS)).to_have_count(0)  # 2 ページ目の要素には付けない
    _goto_page_in_step3(page, 0)
    expect(page.locator(_CUT_MARKS)).to_have_count(1)

    page.keyboard.press("Escape")
    expect(page.locator(_CUT_MARKS)).to_have_count(0)
    expect(page.locator("#btn-paste")).to_be_disabled()
    assert _server_clipboard(page) is None


def test_escape_keeps_copied_clipboard(e2e_page, vector_two_page_pdf):
    """Esc は移動の選択を外すが、コピーの置き場は残す (切り取り待ちだけが Esc で消える)。
    残った置き場は次のページでそのまま貼れる。"""
    page = e2e_page
    _goto_step3(page, vector_two_page_pdf)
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
    _goto_step3(page, vector_pdf)
    _select_header_with_move_tool(page)
    page.evaluate("() => { window.__state.moveSel.bbox = null; }")
    page.keyboard.press("ArrowRight")
    page.wait_for_timeout(500)
    assert errors == []


def test_ctrl_c_in_text_input_is_not_taken(e2e_page, vector_pdf):
    """入力欄にフォーカスがある間の Ctrl+X / Ctrl+C / Ctrl+V は入力欄のもので、要素を
    置き場へ入れも貼りもしない。手順 3 の入力欄として「ページへ移動」の番号欄を使う。"""
    page = e2e_page
    _goto_step3(page, vector_pdf)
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


def test_paste_button_disabled_without_clipboard(e2e_page, vector_pdf):
    """置き場が空の間は「貼り付け」を押せず、移動の選択が無い間は「切り取り」「コピー」を押せない。"""
    page = e2e_page
    _goto_step3(page, vector_pdf)
    page.click('[data-tool="move"]')
    expect(page.locator("#btn-paste")).to_be_visible()
    expect(page.locator("#btn-paste")).to_be_disabled()
    expect(page.locator("#btn-cut")).to_be_disabled()
    expect(page.locator("#btn-copy")).to_be_disabled()

    page.click(
        '[data-tool="move"]'
    )  # いったん外す (_select_header_with_move_tool が押し直す)
    _select_header_with_move_tool(page)
    expect(page.locator("#btn-cut")).to_be_enabled()
    expect(page.locator("#btn-copy")).to_be_enabled()
    expect(page.locator("#btn-paste")).to_be_disabled()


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
    _goto_step3(page, vector_pdf)
    host, svg = _zoom_in_and_measure(page, 3, "#trim-stage")
    assert host[0] >= svg[0] - 1 and host[1] >= svg[1] - 1

    page.click("#btn-back")
    expect(page.locator('[data-screen="2"]')).to_have_class(re.compile("on"))
    host, svg = _zoom_in_and_measure(page, 2, "#doc-master")
    assert host[0] >= svg[0] - 1 and host[1] >= svg[1] - 1


def _drag_region(page, x0, y0, x1, y1):
    page.mouse.move(*_page_to_client(page, x0, y0))
    page.mouse.down()
    page.mouse.move(*_page_to_client(page, x1, y1), steps=5)
    page.mouse.up()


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


def test_delete_region_keeps_rules_by_default(e2e_page, vector_pdf):
    """範囲削除は既定で文字だけを消し、範囲内の罫線や矩形は残す。"""
    page = e2e_page
    _goto_step3(page, vector_pdf)
    page.click('[data-tool="crop"]')
    expect(page.locator("#crop-opts")).to_be_visible()
    assert "text" in _page_element_tags(page)
    before = [t for t in _page_element_tags(page) if t != "text"]
    assert before  # 罫線・矩形がある
    _drag_region(page, 30, 30, 280, 175)
    expect(page.locator("#trim-stage svg text")).to_have_count(0)
    _wait_page_remounted(page)
    assert [t for t in _page_element_tags(page) if t != "text"] == before


def test_delete_region_with_all_checked_removes_rules_too(e2e_page, vector_pdf):
    """「線や図形も消す」にチェックを入れると、範囲内の線や矩形も消える。"""
    page = e2e_page
    _goto_step3(page, vector_pdf)
    page.click('[data-tool="crop"]')
    page.check("#crop-all")
    _drag_region(page, 30, 30, 280, 175)
    expect(page.locator("#trim-stage svg [data-el]")).to_have_count(0)


def test_delete_region_without_text_shows_hint(e2e_page, vector_pdf):
    """文字の無い範囲を既定で囲むと、何も消えず、チェックを促す案内が出る。"""
    page = e2e_page
    _goto_step3(page, vector_pdf)
    page.click('[data-tool="crop"]')
    n = len(_page_element_tags(page))
    _drag_region(page, 30, 95, 280, 110)
    expect(page.locator("#nav-hint")).to_contain_text("文字がありません")
    _wait_page_remounted(page)
    assert len(_page_element_tags(page)) == n


# ── 書き出しの形式 (SVG / PDF) ──

_MANY_PAGES = 22  # PDF 書き出しの 1 回の送信 (20 ページ) を超え、2 回に分かれるページ数


@pytest.fixture(scope="module")
def many_page_pdf(tmp_path_factory):
    """各ページに「Page n」を置いた 22 ページの PDF。ページ指定と送信の分割を確かめる。"""
    import pymupdf

    path = tmp_path_factory.mktemp("many-pages") / "many_pages.pdf"
    doc = pymupdf.open()
    for n in range(1, _MANY_PAGES + 1):
        pg = doc.new_page(width=300, height=200)
        pg.insert_text((50, 50), f"Page {n}", fontsize=14)
    doc.save(str(path))
    doc.close()
    return path


def _goto_step4(page, *pdf_paths):
    """PDF を読み込み、手順 2・3 をそのまま進めて手順 4 を開く。"""
    page.goto(f"/?token={TOKEN}")
    reset_session(page)
    with page.expect_file_chooser() as fc_info:
        page.click("#btn-pick")
    fc_info.value.set_files([str(p) for p in pdf_paths])
    expect(page.locator("#filelist-count")).to_contain_text(
        f"{len(pdf_paths)} ファイル", timeout=30_000
    )
    page.click("#btn-next")
    expect(page.locator('[data-screen="2"]')).to_have_class(re.compile("on"))
    page.click("#btn-next")
    expect(page.locator('[data-screen="3"]')).to_have_class(re.compile("on"))
    _advance_step3_to_step4(page)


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
    import pymupdf

    with pymupdf.open(str(path)) as doc:
        return [pg.get_text().strip() for pg in doc]


def _download_pdf(page):
    with page.expect_download(timeout=60_000) as dl_info:
        page.click("#btn-export")
    download = dl_info.value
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


def test_pdf_export_uses_the_name_typed_in_the_input(e2e_page, many_page_pdf):
    """ファイル名の入力欄で名前を変えると、その名前で保存する。形式を切り替えると既定に戻る。"""
    page = e2e_page
    _goto_step4(page, many_page_pdf)
    page.click('#exp-format [data-format="pdf"]')
    page.fill("#exp-name", "月報まとめ")
    name, _path = _download_pdf(page)
    assert name == "月報まとめ.pdf"

    page.click('#exp-format [data-format="svg"]')
    page.click('#exp-format [data-format="pdf"]')
    expect(page.locator("#exp-name")).to_have_value("many_pages_抽出")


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
    expect(page.locator('[data-screen="1"]')).to_have_class(re.compile("on"))
    page.click('[data-removefile="0"]')
    expect(page.locator("#filelist-count")).to_contain_text("1 ファイル")
    page.click("#btn-next")
    expect(page.locator('[data-screen="2"]')).to_have_class(re.compile("on"))
    page.click("#btn-next")
    expect(page.locator('[data-screen="3"]')).to_have_class(re.compile("on"))
    _advance_step3_to_step4(page)
    page.click("#exp-page")
    expect(page.locator("#exp-name")).to_have_value("many_pages_抽出")


def test_pdf_export_of_specified_pages(e2e_page, many_page_pdf):
    """ページ指定「1, 3-5」で、その 4 ページだけの PDF を作る。"""
    page = e2e_page
    _goto_step4(page, many_page_pdf)
    page.click('#exp-format [data-format="pdf"]')
    page.click("#exp-spec-btn")
    page.fill("#exp-spec", "1, 3-5")
    expect(page.locator("#nav-hint")).to_contain_text(
        "4 ページを 1 個の PDF に保存します"
    )
    _name, path = _download_pdf(page)
    assert _pdf_page_texts(path) == ["Page 1", "Page 3", "Page 4", "Page 5"]


def test_pdf_export_of_the_shown_page_only(e2e_page, many_page_pdf):
    """「表示中のページのみ」も同じ経路で 1 ページの PDF をダウンロードする。"""
    page = e2e_page
    _goto_step4(page, many_page_pdf)
    page.click('#exp-format [data-format="pdf"]')
    page.click("#exp-page")
    name, path = _download_pdf(page)
    assert name == "many_pages_抽出.pdf"
    assert _pdf_page_texts(path) == ["Page 1"]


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
    with page.expect_download(timeout=60_000) as dl_info:
        page.click("#btn-export")
    download = dl_info.value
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
    with page.expect_download(timeout=60_000) as dl_info:
        page.click("#btn-export")
    download = dl_info.value
    assert download.suggested_filename == "many_pages_svg.zip"
    with zipfile.ZipFile(download.path()) as z:
        assert sorted(z.namelist()) == ["many_pages_p1.svg", "many_pages_p2.svg"]


def _export_name(page):
    with page.expect_download(timeout=60_000) as dl_info:
        page.click("#btn-export")
    return dl_info.value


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
    dl = _export_name(page)
    assert dl.suggested_filename == "月報_svg.zip"
    with zipfile.ZipFile(dl.path()) as z:
        assert z.namelist() == ["月報_p1.svg", "月報_p2.svg", "月報_p3.svg"]

    # 1 個に替わると欄の意味が変わるので、既定に戻る
    page.click("#exp-page")
    expect(name).to_have_value("many_pages_p1")
    expect(suffix).to_have_text(".svg")
    assert _export_name(page).suggested_filename == "many_pages_p1.svg"
    name.fill("表紙/案.svg")
    assert _export_name(page).suggested_filename == "表紙_案.svg"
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
    assert _export_name(page).suggested_filename == "svg_export.zip"


def test_gray_export_uses_the_typed_name(e2e_page, stewardship_pdf):
    """図だけの書き出しでも名前を決められ、「採用した図」の一覧もその名前になる。"""
    page = e2e_page
    page.goto(f"/?token={TOKEN}")
    reset_session(page)
    page.check("#mode-gray")
    with page.expect_file_chooser() as fc_info:
        page.click("#btn-pick")
    fc_info.value.set_files(stewardship_pdf)
    expect(page.locator("#filelist-count")).to_contain_text(
        "1 ファイル", timeout=30_000
    )
    page.click("#btn-next")
    expect(page.locator("#exp-num")).to_have_text("1", timeout=15_000)
    page.fill("#exp-name", "図A")
    row = page.locator("#fig-selist .serow .fn")
    expect(row).to_have_text("図A.svg")
    assert _export_name(page).suggested_filename == "図A.svg"
    # 図を 1 つ足すと 2 個になり、前半だけを決める欄に替わる
    page.evaluate("""() => {
        const S = window.__state, k = Object.keys(S.figSel).find((k) => S.figSel[k].length);
        S.figSel[k].push({ x: 10, y: 10, w: 40, h: 40 });
    }""")
    page.click('#exp-modes-gray [data-mode="all"]')  # 書き出しの欄を描き直す
    expect(page.locator("#exp-name")).to_have_value("stewardship_sample")
    page.fill("#exp-name", "図B")
    expect(row).to_have_text(["図B_p2_fig1_gray.svg", "図B_p2_fig2_gray.svg"])
    dl = _export_name(page)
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

    for screen in ("3", "2", "1"):
        page.click("#btn-back")
        expect(page.locator(f'[data-screen="{screen}"]')).to_have_class(
            re.compile("on")
        )
    page.check("#mode-gray")
    page.click("#btn-next")
    expect(page.locator("#exp-num")).to_have_text("1", timeout=15_000)
    expect(page.locator("#step4-label")).to_have_text("図をグレーで書き出す")
    expect(page.locator("#export-title")).to_have_text("図をグレーで書き出す")
    expect(page.locator("#exp-format")).to_be_hidden()
    expect(page.locator("#btn-export")).to_have_text("SVGに書き出す")
    expect(page.locator("#exp-name")).to_have_value("stewardship_sample_p2_fig1_gray")
    expect(page.locator("#fig-selist .serow")).to_contain_text(
        "stewardship_sample_p2_fig1_gray.svg"
    )
    with page.expect_download(timeout=60_000) as dl_info:
        page.click("#btn-export")
    assert dl_info.value.suggested_filename == "stewardship_sample_p2_fig1_gray.svg"

    page.click("#btn-back")
    expect(page.locator('[data-screen="1"]')).to_have_class(re.compile("on"))
    page.check("#mode-normal")
    page.click("#btn-next")
    expect(page.locator('[data-screen="2"]')).to_have_class(re.compile("on"))
    page.click("#btn-next")
    expect(page.locator('[data-screen="3"]')).to_have_class(re.compile("on"))
    _advance_step3_to_step4(page)
    expect(page.locator("#exp-format")).to_be_visible()
    expect(page.locator('#exp-format [data-format="pdf"]')).to_have_attribute(
        "aria-pressed", "true"
    )
    expect(page.locator("#btn-export")).to_have_text("PDFに書き出す")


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
    page.goto(f"/?token={TOKEN}")
    reset_session(page)
    with page.expect_file_chooser() as fc_info:
        page.click("#btn-pick")
    fc_info.value.set_files(FIXTURE)
    expect(page.locator("#filelist-count")).to_contain_text(
        "1 ファイル", timeout=30_000
    )
    page.click("#btn-next")
    page.click('[data-tab="dict"]')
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
    _goto_step3(page, FIXTURE)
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
    lines = badges.evaluate_all("(bs) => bs.map((b) => b.getClientRects().length)")
    assert lines == [1] * len(words)
    # 次の行へ送られた印は、語の左端に揃う
    off = page.evaluate(
        """() => Array.from(document.querySelectorAll('#dict-rows .join-badge')).map((b) => {
            const s = b.parentElement.getBoundingClientRect(), r = b.getBoundingClientRect();
            return r.top > s.top + 8 ? Math.abs(r.left - s.left) : 0; })"""
    )
    assert max(off) <= 1, off


def test_dict_source_input_matches_target_height(e2e_page):
    """「元の語」は、置換後が 2 行でも 4 行でも同じ高さになる。"""
    page = e2e_page
    page.goto(f"/?token={TOKEN}")
    reset_session(page)
    with page.expect_file_chooser() as fc_info:
        page.click("#btn-pick")
    fc_info.value.set_files(FIXTURE)
    expect(page.locator("#filelist-count")).to_contain_text(
        "1 ファイル", timeout=30_000
    )
    page.click("#btn-next")
    page.click('[data-tab="dict"]')
    _assert_same_height(page, "#dict-src", "#dict-tgt")
    page.fill("#dict-tgt", "a\nb\nc\nd")
    _assert_same_height(page, "#dict-src", "#dict-tgt")


def test_number_inputs_match_neighbour_height(e2e_page, vector_pdf):
    """数値の欄は、余白と枠の分だけ隣より高くならない。"""
    page = e2e_page
    _goto_step3(page, vector_pdf)
    _assert_same_height(page, "#pgnav-3 .pj-file", "#pgnav-3 .pj-num")
    _assert_same_ink(page, "#pgnav-3 .pj-file", "#pgnav-3 .pj-num", "#pgnav-3 .pj-go")
    page.click('[data-tool="border"]')
    _assert_same_height(page, "#border-color", "#border-width")
    page.click('[data-tool="move"]')
    _assert_same_ink(page, "#scale-w", "#scale-h")
    page.locator("#trim-stage svg [data-el]", has_text="Header A").first.click()
    expect(page.locator("#te-size")).to_be_visible()  # 選択の応答を待つ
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


# ── 「移動・編集」のクリックでの選択 ──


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


def test_click_selects_one_and_drag_moves_it(e2e_page, vector_pdf):
    page = e2e_page
    _goto_step3(page, vector_pdf)
    page.click('[data-tool="move"]')
    _by_text(page, "Header A").click()
    _wait_sel(page, 1)
    [el_id] = _sel_ids(page)
    x0 = _el_x(page, el_id)
    expect(page.locator("#btn-deletesel")).to_be_enabled()
    ob = page.locator("#trim-stage .move-box").bounding_box()
    cx, cy = ob["x"] + ob["width"] / 2, ob["y"] + ob["height"] / 2
    page.mouse.move(cx, cy)
    page.mouse.down()
    page.mouse.move(cx + 40, cy, steps=5)
    page.mouse.up()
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
    page.mouse.click(*_page_to_client(page, 280, 10))
    _wait_sel(page, 0)


def test_modifier_click_adds_and_removes(e2e_page, vector_pdf):
    page = e2e_page
    _goto_step3(page, vector_pdf)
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
    _goto_step3(page, vector_pdf)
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
    _goto_step3(page, pdf)
    page.click('[data-tool="move"]')
    page.mouse.click(*_page_to_client(page, 220, 160))
    page.wait_for_timeout(200)
    assert _sel_ids(page) == []
    _by_text(page, "Alpha").click()
    _wait_sel(page, 1)
    page.mouse.click(*_page_to_client(page, 220, 160))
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
    _goto_step3(page, vector_two_page_pdf)
    page.click('[data-tool="move"]')
    _by_text(page, "Header A").click()
    _wait_sel(page, 1)
    expect(page.locator("#btn-deletesel")).to_be_enabled()
    page.click("#next-page-3")
    expect(page.locator("#btn-deletesel")).to_be_disabled()


def test_additive_drag_keeps_the_selection(e2e_page, vector_pdf):
    page = e2e_page
    _goto_step3(page, vector_pdf)
    page.click('[data-tool="move"]')
    _by_text(page, "Header A").click()
    _wait_sel(page, 1)
    r = _by_text(page, "Value 123").bounding_box()
    page.keyboard.down("Shift")
    page.mouse.move(r["x"] - 6, r["y"] - 3)
    page.mouse.down()
    page.mouse.move(r["x"] + r["width"] + 6, r["y"] + r["height"] + 3, steps=5)
    page.mouse.up()
    page.keyboard.up("Shift")
    _wait_sel(page, 2)


def test_click_without_a_tool_is_only_for_delete(e2e_page, vector_pdf):
    """道具を選んでいない間のクリックは、今までどおり青枠 (削除の対象) だけ。"""
    page = e2e_page
    _goto_step3(page, vector_pdf)
    _by_text(page, "Header A").click()
    expect(page.locator("#trim-stage .sel-box")).to_have_count(1)
    expect(page.locator("#trim-stage .move-box")).to_have_count(0)


# ── 移動ツールの拡大縮小 ──


def _drawn(page, text):
    return page.locator("#trim-stage svg [data-el]", has_text=text).first.bounding_box()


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
    _goto_step3(page, vector_pdf)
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
    _goto_step3(page, vector_pdf)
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
        Array.from(document.querySelectorAll('#trim-stage .move-box .h')).map((h) => {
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
    """枠がつまみより小さくても 8 つのつまみは重ならず、横だけ伸ばせる。"""
    doc = pymupdf.open()
    pg = doc.new_page(width=600, height=800)
    pg.draw_rect((100, 100, 110, 110), color=None, fill=(1, 0, 0))
    pdf = tmp_path / "small.pdf"
    doc.save(pdf)
    doc.close()
    page = e2e_page
    _goto_step3(page, pdf)
    page.click('[data-tool="move"]')
    shape = page.locator("#trim-stage svg rect[data-el]")
    a = shape.bounding_box()
    page.mouse.click(a["x"] + a["width"] / 2, a["y"] + a["height"] / 2)
    expect(page.locator("#trim-stage .move-box")).to_have_count(1)
    boxes = _handles(page)
    assert sorted(boxes) == ["e", "n", "ne", "nw", "s", "se", "sw", "w"]
    assert _overlapping(boxes) == []
    _drag_handle(page, "e", 40, 0, release=False)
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
    pdf = tmp_path / "rules.pdf"
    doc.save(pdf)
    doc.close()
    page = e2e_page
    _goto_step3(page, pdf)
    page.click('[data-tool="move"]')
    for rect, handles, on, off in (
        ((30, 40, 150, 60), ["e", "w"], "#scale-w", "#scale-h"),
        ((190, 30, 210, 130), ["n", "s"], "#scale-h", "#scale-w"),
    ):
        page.mouse.move(*_page_to_client(page, *rect[:2]))
        page.mouse.down()
        page.mouse.move(*_page_to_client(page, *rect[2:]), steps=5)
        page.mouse.up()
        page.wait_for_function(
            "(want) => Array.from(document.querySelectorAll('#trim-stage .move-box .h'))"
            ".map((h) => h.dataset.corner).sort().join() === want",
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
    _goto_step3(page, vector_pdf)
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
    _goto_step3(page, vector_pdf)
    el_id = _select_header_with_move_tool(page)
    x0, size = _el_x(page, el_id), _font_size(page, "Header A")
    page.fill("#scale-w", "150")
    ob = page.locator("#trim-stage .move-box").bounding_box()
    cx, cy = ob["x"] + ob["width"] / 2, ob["y"] + ob["height"] / 2
    page.mouse.move(cx, cy)
    page.mouse.down()
    page.mouse.move(cx + 50, cy, steps=5)
    page.mouse.up()
    _wait_el_x(page, el_id, x0, changed=True)
    page.wait_for_timeout(500)
    assert _font_size(page, "Header A") == size
    expect(page.locator("#scale-w")).to_have_value("100")


def test_percent_waits_until_leaving_both_fields(e2e_page, vector_pdf):
    """矢印キーの増減と、幅から高さへの移りでは確定しない。2 つの欄を離れたら確定する。"""
    page = e2e_page
    _goto_step3(page, vector_pdf)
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
    _goto_step3(page, vector_pdf)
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
    _goto_step3(page, vector_pdf)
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
    _goto_step3(page, FIXTURE)
    assert page.evaluate(_OUTSIDE_INPUTS_JS) == []
    bar = page.locator('[data-screen="3"] .float-tools')
    bar_h = bar.bounding_box()["height"]
    howto = page.locator("#trim-dyn .howto").bounding_box()
    want = {
        "crop": ["crop-all"],
        "border": ["border-color", "border-width"],
        "cover": ["cover-text", "cover-box"],
        "move": ["scale-w", "scale-h"],
    }
    for tool in _TOOLS:
        page.click(f'[data-tool="{tool}"]')
        seen = page.evaluate(_OUTSIDE_INPUTS_JS)
        assert seen and all(ok for _id, ok in seen), (tool, seen)
        if tool in want:
            assert [i for i, _ok in seen] == want[tool]
        assert bar.bounding_box()["height"] == bar_h, tool
        now = page.locator("#trim-dyn .howto").bounding_box()
        assert now["y"] + now["height"] == pytest.approx(
            howto["y"] + howto["height"], abs=1
        ), tool


@pytest.mark.parametrize("tool", _TOOLS)
def test_right_panel_scrolls_to_the_end_at_1280(e2e_page, tool):
    page = e2e_page
    _goto_step3(page, FIXTURE)
    page.click(f'[data-tool="{tool}"]')
    body = page.locator('[data-screen="3"] .panel-body')
    body.evaluate("(e) => { e.scrollTop = e.scrollHeight; }")
    end = page.locator("#trim-dyn .howto li").last.bounding_box()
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
    page.goto(f"/?token={TOKEN}")
    reset_session(page)
    with page.expect_file_chooser() as fc_info:
        page.click("#btn-pick")
    fc_info.value.set_files(FIXTURE)
    expect(page.locator("#filelist-count")).to_contain_text(
        "1 ファイル", timeout=30_000
    )
    page.click("#btn-next")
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
    page.goto(f"/?token={TOKEN}")
    reset_session(page)
    page.check("#mode-gray")
    with page.expect_file_chooser() as fc_info:
        page.click("#btn-pick")
    fc_info.value.set_files(stewardship_pdf)
    expect(page.locator("#filelist-count")).to_contain_text(
        "1 ファイル", timeout=30_000
    )
    page.click("#btn-next")
    expect(page.locator("#fig-stage svg")).to_be_visible(timeout=30_000)
    _assert_edges_visible(page, 4)


def test_move_box_follows_the_zoom(e2e_page, vector_pdf):
    """選んだまま拡大しても、選択枠は文字に付いていく。"""
    page = e2e_page
    _goto_step3(page, vector_pdf)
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
    _goto_step3(page, pdf)
    before = page.evaluate(_ALL_BOXES_JS)
    assert len(before) == 11
    page.click('[data-tool="move"]')
    page.mouse.move(*_page_to_client(page, 50, 62))
    page.mouse.down()
    page.mouse.move(*_page_to_client(page, 130, 140), steps=5)
    page.mouse.up()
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
    _drag_region_px(page, a["x"] - 8, a["y"] - 8, right + 30, b["y"] + b["height"] + 20)
    _wait_sel(page, count)
    return a, b


def _drag_region_px(page, x0, y0, x1, y1):
    page.mouse.move(x0, y0)
    page.mouse.down()
    page.mouse.move(x1, y1, steps=5)
    page.mouse.up()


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
    _goto_step3(page, _two_line_pdf(tmp_path))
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
    page.locator("#trim-dyn [data-revert]").click()
    _wait_line_count(page, "per share ratio", 1)
    expect(page.locator("#trim-dyn [data-revert]")).to_have_count(0)


def test_side_handle_stretches_when_a_rule_is_also_selected(e2e_page, tmp_path):
    page = e2e_page
    _goto_step3(page, _two_line_pdf(tmp_path, rule=True))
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
