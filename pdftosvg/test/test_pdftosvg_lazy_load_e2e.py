"""大きな PDF を開いたときの、裏での解析の流れを確かめる。

開くときはページ数だけを数え、画面が `parsePages` を繰り返し呼んで少しずつ解析する。解析中は上部に
「ページを解析中 n / N」を出し、全ページを使う操作は解析が終わるまで待つ。
"""

import zipfile

import pymupdf
import pytest
from playwright.sync_api import expect

from .e2e_server import TOKEN
from .test_pdftosvg_app_flow_e2e import next_step, open_home, pick_files

pytestmark = [pytest.mark.browser, pytest.mark.e2e]

_PAGES = 300


def _make_pdf(path, pages, word="Alpha"):
    doc = pymupdf.open()
    for i in range(pages):
        page = doc.new_page(width=300, height=200)
        page.insert_text((40, 60), word, fontsize=12)
        for k in range(8):
            page.insert_text((40, 80 + k * 12), f"Row {k} of page {i + 1}", fontsize=8)
    doc.save(str(path))
    doc.close()
    return str(path)


@pytest.fixture(scope="module")
def big_pdf(tmp_path_factory):
    return _make_pdf(tmp_path_factory.mktemp("lazy") / "big.pdf", _PAGES)


@pytest.fixture(scope="module")
def small_pdf(tmp_path_factory):
    return _make_pdf(tmp_path_factory.mktemp("lazy") / "small.pdf", 40, word="Beta")


# `window.rpc` を包み、`parsePages` を最初の `passThrough` 回だけ通して、残りは
# `window.__releaseParse()` を呼ぶまで止める (`holdAnswer` なら、サーバの解析は済ませて応答だけを止める)（app.js は呼ぶたびに `window.rpc` を引く）。
# 解析の速さに頼らず「解析中」を保つため。
_HOLD_PARSE_JS = """([passThrough, holdAnswer]) => {
  const orig = window.rpc;
  let calls = 0;
  let release;
  const gate = new Promise((r) => { release = r; });
  window.__releaseParse = release;
  window.rpc = async (method, args) => {
    const hold = method === "parsePages" && calls++ >= passThrough;
    if (hold && !holdAnswer) { await gate; }
    const res = await orig(method, args);
    if (hold && holdAnswer) { await gate; }
    return res;
  };
}"""


def _fresh(page):
    """文書を空にして開き直す。前のテストの大きな PDF の解析が続いていても止まる。"""
    open_home(page)
    page.goto(f"/?token={TOKEN}")


def test_large_pdf_opens_immediately_and_parses_in_background(e2e_page, big_pdf):
    page = e2e_page
    _fresh(page)
    pick_files(page, big_pdf)
    expect(page.locator("#file-cards")).to_contain_text(
        f"{_PAGES} ページ", timeout=3_000
    )
    progress = page.locator("#parse-progress")
    expect(progress).to_be_visible(timeout=3_000)
    expect(progress).to_contain_text("ページを解析中")
    expect(progress).to_be_hidden(timeout=120_000)
    parsed = page.evaluate("async () => (await window.rpc('state')).parsed")
    assert len(parsed) == _PAGES and all(parsed)


def test_export_all_waits_for_parsing(e2e_page, big_pdf):
    """解析が終わっていないうちに全ページを書き出すと、解析待ちを出して終わるまで待つ。

    裏の解析が書き出しを押す前に終わると待ちが出ない（画面の操作が遅い端末で実際に起きた）。
    最初の `parsePages` だけを通して手順 2 へ進めるようにし、残りは待ちを確かめるまで止めておく。
    """
    page = e2e_page
    _fresh(page)
    page.evaluate(_HOLD_PARSE_JS, [1, False])
    pick_files(page, big_pdf)
    expect(page.locator("#file-cards")).to_contain_text(
        f"{_PAGES} ページ", timeout=3_000
    )
    next_step(page, 2)
    next_step(page, 3)
    next_step(page, 4)
    with page.expect_download(timeout=300_000) as dl_info:
        page.click("#btn-export")
        expect(page.locator("#parse-wait")).to_be_visible(timeout=5_000)
        page.evaluate("() => window.__releaseParse()")
    with zipfile.ZipFile(dl_info.value.path()) as z:
        assert len([n for n in z.namelist() if n.endswith(".svg")]) == _PAGES


def test_remove_file_during_parsing(e2e_page, big_pdf, small_pdf):
    page = e2e_page
    _fresh(page)
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    pick_files(page, big_pdf, small_pdf)
    expect(page.locator("#filelist-count")).to_contain_text(
        "2 ファイル", timeout=10_000
    )
    page.locator("[data-removefile]").first.click()
    expect(page.locator("#filelist-count")).to_contain_text(
        "1 ファイル", timeout=10_000
    )
    expect(page.locator("#parse-progress")).to_be_hidden(timeout=120_000)
    parsed = page.evaluate("async () => (await window.rpc('state')).parsed")
    assert len(parsed) == 40 and all(parsed)
    assert errors == []


def test_page_parsed_by_display_does_not_stall_progress(e2e_page, big_pdf):
    """表示のついでに解析されたページがあっても、解析の進み具合は最後まで進んで消える。"""
    page = e2e_page
    _fresh(page)
    pick_files(page, big_pdf)
    expect(page.locator("#parse-progress")).to_be_visible(timeout=3_000)
    page.evaluate(
        f"async () => {{ await window.rpc('pageSvg', {{fileIndex: 0, pageInFile: {_PAGES - 1}}}); }}"
    )
    expect(page.locator("#parse-progress")).to_be_hidden(timeout=120_000)


@pytest.mark.parametrize("hold_answer", [False, True], ids=["request", "answer"])
def test_confirm_list_appears_once_the_shown_page_is_counted(
    e2e_page, big_pdf, hold_answer
):
    """未解析のページを見ている間に解析が追いついたら、ページは作り直さずに一覧だけを出す。"""
    page = e2e_page
    _fresh(page)
    page.evaluate("() => window.rpc('dictAdd', { source: 'Alpha', target: 'あ' })")
    page.evaluate(_HOLD_PARSE_JS, [1, hold_answer])
    pick_files(page, big_pdf)
    next_step(page, 2)
    number = page.evaluate("() => window.__state.parsed.indexOf(false) + 1")
    jump = page.locator("#pgnav-2 .pj-num")
    jump.fill(str(number))
    jump.press("Enter")
    expect(page.locator("#doc-master svg")).to_contain_text(f"of page {number}")
    expect(page.locator("#confirm-dyn")).to_contain_text("一致する語はありません")
    page.evaluate("() => { window.__svg = document.querySelector('#doc-master svg'); }")
    page.evaluate("() => window.__releaseParse()")
    expect(page.locator("#confirm-dyn")).to_contain_text("Alpha", timeout=60_000)
    assert page.evaluate("() => window.__svg.isConnected")


# 解析の応答を遅らせる時間。画面の描き直しの間隔 (app.js の PARSE_RENDER_INTERVAL_MS = 1000)
# より長くし、1 回の応答ごとに解析中の描き直しが起きるようにする。
_PARSE_DELAY_MS = 1_500

# `window.rpc` を包み、`parsePages` の応答だけを遅らせる (app.js は呼ぶたびに `window.rpc` を引く)。
_SLOW_PARSE_JS = """(delay) => {
  const orig = window.rpc;
  window.rpc = async (method, args) => {
    const res = await orig(method, args);
    if (method === "parsePages") { await new Promise((r) => setTimeout(r, delay)); }
    return res;
  };
}"""


def test_parsing_does_not_remount_page_being_edited(e2e_page, big_pdf):
    """解析中の描き直しでも、解析が終わったときの描き直しでも、編集中のページを作り直さない。"""
    page = e2e_page
    _fresh(page)
    page.evaluate(_SLOW_PARSE_JS, _PARSE_DELAY_MS)
    pick_files(page, big_pdf)
    progress = page.locator("#parse-progress")
    expect(progress).to_be_visible(timeout=3_000)
    next_step(page, 2)
    next_step(page, 3)
    expect(page.locator("#trim-stage svg")).to_have_count(1, timeout=15_000)
    page.evaluate(
        "() => { window.__stageSvg = document.querySelector('#trim-stage svg'); }"
    )
    page.wait_for_timeout(2_500)
    connected = page.evaluate("() => window.__stageSvg.isConnected")
    assert progress.is_visible(), "解析中の描き直しを待つ間に、解析が終わっている"
    assert connected is True
    expect(progress).to_be_hidden(timeout=120_000)
    page.wait_for_timeout(500)
    assert page.evaluate("() => window.__stageSvg.isConnected") is True


def test_overlapping_waits_keep_wait_screen_until_last(e2e_page, big_pdf):
    """解析待ちを 2 つ重ねると、先に済んだ方で待ち画面を消さない。「やめる」は残りの待ちを取り消す。"""
    page = e2e_page
    _fresh(page)
    page.evaluate(_SLOW_PARSE_JS, _PARSE_DELAY_MS)
    pick_files(page, big_pdf)
    expect(page.locator("#parse-progress")).to_be_visible(timeout=3_000)
    page.evaluate("""() => {
      const S = window.__state;
      window.__w1 = window.__waitParsed(() => S.parsed.filter(Boolean).length >= 100);
      window.__w2 = window.__waitParsed(() => S.parsed.every(Boolean));
    }""")
    wait_box = page.locator("#parse-wait")
    expect(wait_box).to_be_visible()
    assert (
        page.evaluate("() => window.__w1") is True
    )  # 100 ページ解析された時点で先の待ちが済む
    expect(page.locator("#parse-progress")).to_be_visible()
    expect(wait_box).to_be_visible()
    page.click("#parse-wait-cancel")
    assert page.evaluate("() => window.__w2") is False
    expect(wait_box).to_be_hidden()
