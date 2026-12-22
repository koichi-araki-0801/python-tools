"""テストが共有する fixture。

前半はテスト用の PDF (PyMuPDF で作り、`fixtures/` に置く)、後半は JS の単体テストと E2E が使う
サーバとブラウザ。
"""

import functools
import http.server
import io
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pymupdf
import pytest
from PIL import Image

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="session")
def vector_pdf() -> Path:
    """テキスト・線・塗り矩形を含むベクタ PDF。`load_document` の基本経路を覆う。"""
    FIXTURES.mkdir(exist_ok=True)
    path = FIXTURES / "vector_sample.pdf"
    return _build_vector_pdf(path, 1)


@pytest.fixture(scope="session")
def vector_two_page_pdf() -> Path:
    """`vector_pdf` と同じページを 2 枚並べた PDF。ページを跨ぐ切り取り・貼り付けに使う。"""
    FIXTURES.mkdir(exist_ok=True)
    return _build_vector_pdf(FIXTURES / "vector_two_page_sample.pdf", 2)


def _build_vector_pdf(path: Path, n_pages: int) -> Path:
    doc = pymupdf.open()
    for _ in range(n_pages):
        page = doc.new_page(width=300, height=200)
        page.insert_text((50, 50), "Header A", fontsize=14, color=(0, 0, 0))
        page.insert_text((50, 80), "Value 123", fontsize=11, color=(0.2, 0.2, 0.8))
        page.draw_line((40, 100), (260, 100), color=(0, 0, 0), width=1.5)
        page.draw_rect(
            pymupdf.Rect(40, 120, 260, 170),
            color=(0, 0, 0),
            fill=(0.9, 0.9, 0.9),
            width=1,
        )
    doc.save(str(path))
    doc.close()
    return path


@pytest.fixture(scope="session")
def banner_pdf() -> Path:
    """グレー帯 (塗り矩形) を先に描き、その上へ白文字を載せた報告書風 PDF。"""
    FIXTURES.mkdir(exist_ok=True)
    path = FIXTURES / "banner_sample.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=200)
    page.draw_rect(pymupdf.Rect(50, 40, 250, 70), color=None, fill=(0.6, 0.6, 0.6))
    page.insert_text((90, 60), "WHITE TITLE", fontsize=14, color=(1, 1, 1))
    doc.save(str(path))
    doc.close()
    return path


@pytest.fixture(scope="session")
def qr_cells_pdf() -> Path:
    """QR 風に、同色の小さな正方形を 1 セルずつ別の塗りで描いた PDF。

    実例 (運用報告書の QR) は 1.219pt 角のセルを `re f` で 1 個ずつ描いており、抽出すると
    セルの数だけ `RectElement` になる。7×7 の市松模様で黒セルは 25 個。
    """
    FIXTURES.mkdir(exist_ok=True)
    path = FIXTURES / "qr_cells_sample.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=100, height=100)
    cell = 2.0
    for row in range(7):
        for col in range(7):
            if (row + col) % 2 == 0:
                x, y = 20 + col * cell, 20 + row * cell
                page.draw_rect(
                    pymupdf.Rect(x, y, x + cell, y + cell), color=None, fill=(0, 0, 0)
                )
    doc.save(str(path))
    doc.close()
    return path


@pytest.fixture(scope="session")
def scanned_pdf() -> Path:
    """テキストを持たず、ページ全面を画像が覆う擬似スキャン PDF。"""
    FIXTURES.mkdir(exist_ok=True)
    path = FIXTURES / "scanned_sample.pdf"

    # 背景画像を生成 (別ドキュメントを `get_pixmap` でラスタ化)
    tmp = pymupdf.open()
    tp = tmp.new_page(width=200, height=200)
    tp.insert_text((30, 60), "SCANNED", fontsize=20)
    pix = tp.get_pixmap(matrix=pymupdf.Matrix(2, 2))
    img_bytes = pix.tobytes("png")
    tmp.close()

    doc = pymupdf.open()
    page = doc.new_page(width=200, height=200)
    page.insert_image(pymupdf.Rect(0, 0, 200, 200), stream=img_bytes)
    doc.save(str(path))
    doc.close()
    return path


@pytest.fixture(scope="session")
def clipped_image_pdf() -> Path:
    """三角形のクリップパスで切り抜いた画像を 1 枚だけ持つ PDF。

    PyMuPDF には「クリップ付きで画像を貼る」API が無いため、画像を貼った後で
    ページのコンテンツストリームを `q ... W n ... Q` で包み直して作る
    (実 PDF がシェーディングを螺旋形へ切り抜いている構造の最小再現)。
    """
    FIXTURES.mkdir(exist_ok=True)
    path = FIXTURES / "clipped_image_sample.pdf"

    im_bytes = io.BytesIO()
    im = Image.new("RGB", (60, 60))
    for y in range(60):
        for x in range(60):
            im.putpixel((x, y), (255 - 4 * x, 30, 4 * x))
    im.save(im_bytes, format="PNG")

    doc = pymupdf.open()
    page = doc.new_page(width=200, height=200)
    page.insert_image(pymupdf.Rect(50, 50, 150, 150), stream=im_bytes.getvalue())
    page.clean_contents()
    xref = page.get_contents()[0]
    src = doc.xref_stream(xref)
    # 三角形 (50,50)-(150,50)-(150,150) でクリップする。bbox は画像と同一の矩形になる。
    # コンテンツストリームへ直書きする座標は PDF ネイティブ空間 (左下原点・y 上向き)
    # であり、`get_drawings`/`get_text` が返すページ空間 (左上原点・y 下向き) とは
    # y が反転している (`page.insert_image` 等の高レベル API は内部でこの反転を
    # 吸収するが、生バイトを直接書くここでは自分で吸収する必要がある)。
    # そのため raw y = 200 - page_y で書く: (50,150)→(150,150)→(150,50)。
    doc.update_stream(xref, b"q 50 150 m 150 150 l 150 50 l h W n\n" + src + b"\nQ\n")
    doc.save(str(path))
    doc.close()
    return path


def _build_ocr_layer_pdf(path: Path, page_count: int) -> Path:
    """`ocr_layer_pdf` と同じ内容のページを `page_count` 枚並べた PDF を書き出す。"""
    FIXTURES.mkdir(exist_ok=True)
    img = Image.new("RGB", (600, 400), (255, 255, 255))
    for y in range(0, 80):
        for x in range(600):
            img.putpixel((x, y), (200, 220, 240))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    doc = pymupdf.open()
    for _ in range(page_count):
        page = doc.new_page(width=300, height=200)
        page.insert_image(page.rect, stream=buf.getvalue())
        page.insert_text((20, 30), "Header Text", fontsize=12, render_mode=3)
        page.insert_text((20, 120), "Body line one", fontsize=12, render_mode=3)
        page.insert_text((20, 150), "visible text", fontsize=12, render_mode=0)
    doc.save(str(path))
    doc.close()
    return path


@pytest.fixture(scope="session")
def ocr_layer_pdf() -> Path:
    """全面画像 + 不可視 (render_mode=3) の OCR 文字層を持つ「検索可能 PDF」風の PDF。

    画像は上 40pt が帯色 (200, 220, 240)・下が白。不可視文字は帯の上と白地の上に 1 行ずつ、
    可視文字を 1 行置く (不可視判定が可視文字を巻き込まないことの対照)。
    """
    return _build_ocr_layer_pdf(FIXTURES / "ocr_layer_sample.pdf", 1)


@pytest.fixture(scope="session")
def ocr_layer_two_page_pdf() -> Path:
    """`ocr_layer_pdf` と同じページを 2 枚並べた PDF。

    手順を行き来したあとも表示中のページが保たれることを確かめるには、先頭以外のページが要る。
    """
    return _build_ocr_layer_pdf(FIXTURES / "ocr_layer_two_page_sample.pdf", 2)


# ── 実ブラウザ (Edge) を使うテスト ──

_WEB_ROOT = Path(__file__).parent.parent / "resources" / "web"


class _QuietStaticHandler(http.server.SimpleHTTPRequestHandler):
    """アクセスログを出さない、ファイルを配るだけのサーバ。"""

    def log_message(self, *args):
        pass


@pytest.fixture(scope="session")
def web_root_url():
    """`resources/web` を配る静的サーバ (JS の単体テスト用)。"""
    handler = functools.partial(_QuietStaticHandler, directory=str(_WEB_ROOT))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.fixture(scope="session")
def edge_page(web_root_url):
    """JS の単体テストが共有する、空のページ。

    無いファイル (404) を開く。`index.html` を開くと画面が動き出し、`state.js` の状態を書き換えて
    しまう。`state.js` の状態は全部のテストで 1 つなので、書き換えるテストは先に戻す
    (`test_js_state.py`)。
    """
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page()
        page.goto(web_root_url + "/__pytest_blank__")
        yield page
        browser.close()


@pytest.fixture(scope="module")
def e2e_server():
    """本物のサーバ (`e2e_server.py`) を別のプロセスで動かし、その URL を返す。"""
    from .e2e_server import wait_for_port_file

    with tempfile.TemporaryDirectory(prefix="pdftosvg-e2e-port-") as tmp:
        port_file = Path(tmp) / "port"
        proc = subprocess.Popen(
            [sys.executable, str(Path(__file__).with_name("e2e_server.py"))],
            env={
                **os.environ,
                "PDFTOSVG_E2E_PORT": "0",
                "PDFTOSVG_E2E_PORT_FILE": str(port_file),
            },
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        try:
            port = wait_for_port_file(port_file, proc)
            # サーバのログを読み捨てる。溜めたままにすると、書き込みでサーバが止まる
            threading.Thread(target=proc.stderr.read, daemon=True).start()
            yield f"http://127.0.0.1:{port}"
        finally:
            proc.kill()
            proc.wait()


@pytest.fixture(scope="module")
def e2e_page(e2e_server):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        yield browser.new_page(base_url=e2e_server)
        browser.close()
