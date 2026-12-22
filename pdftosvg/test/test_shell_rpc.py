"""ローカルサーバを起動し、画面の配信・`/rpc`・`/upload` を `urllib` で呼んで確かめる。"""

from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

import config
from dictionary.store import DictionaryStore
from web import rpc_methods
from web.rpc_common import WebSession
from web.server import create_server
from web.undo_stack import UndoStack


def _session(tmp_path) -> WebSession:
    return WebSession(DictionaryStore(tmp_path / "dict.json"), UndoStack())


# 使い捨てサーバの固定セッショントークン。本番は起動ごとの CSPRNG 値 (`create_server` の
# 既定) で、ここは「正規 UI と同じ形で叩く」ためだけの既知値。認可そのものの主張は
# `test/test_origin_guard.py` が持つ。
_TOKEN = "shell-rpc-test-token"


def _post(url: str, data: bytes, ctype: str, origin: str | None = None):
    """`origin` 既定は URL から組んだ正規オリジン。同一オリジン検査 (`web/origin_guard.py`)
    が非安全メソッドに Origin とセッショントークンを要求するため、ブラウザと同じ形で付ける。"""
    parts = urlsplit(url)
    headers = {
        "Content-Type": ctype,
        "X-Session-Token": _TOKEN,
        "Origin": origin if origin is not None else f"{parts.scheme}://{parts.netloc}",
    }
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req) as r:
        return r.status, r.read()


def test_http_shell_smoke(tmp_path, vector_pdf):
    s = _session(tmp_path)
    server = create_server(str(config.resource_path("web")), s, token=_TOKEN)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    try:
        # GET / → HTML
        with urllib.request.urlopen(base + "/") as r:
            assert r.status == 200
            assert b"<html" in r.read().lower()
        # POST /rpc {state} → ok, total 0
        _, body = _post(
            base + "/rpc",
            json.dumps({"method": "state", "args": {}}).encode(),
            "application/json",
        )
        assert json.loads(body)["data"]["total"] == 0
        # POST /upload (実 PDF バイト) → 取り込み
        pdf = Path(vector_pdf).read_bytes()
        _, body = _post(
            base + "/upload?name=sample.pdf", pdf, "application/octet-stream"
        )
        assert json.loads(body)["ok"] is True
        # state が total>0 に
        _, body = _post(
            base + "/rpc",
            json.dumps({"method": "state", "args": {}}).encode(),
            "application/json",
        )
        assert json.loads(body)["data"]["total"] >= 1
        # exportSvg → SVG 文字列 + 推奨名
        _, body = _post(
            base + "/rpc",
            json.dumps(
                {"method": "exportSvg", "args": {"fileIndex": 0, "pageInFile": 0}}
            ).encode(),
            "application/json",
        )
        data = json.loads(body)["data"]
        assert "<svg" in data["svg"] and data["name"] == "sample_p1.svg"
    finally:
        server.shutdown()
        server.server_close()


def test_upload_does_not_auto_apply(tmp_path, vector_pdf):
    """アップロードでは辞書を適用しない。適用は再適用 RPC (Undo 可能経路) のみ。"""
    s = _session(tmp_path)
    server = create_server(str(config.resource_path("web")), s, token=_TOKEN)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    try:
        # アップロード前に一致するはずの語を登録しておく
        rpc_methods.dispatch(s, "dictAdd", {"source": "Header A", "target": "見出し"})
        pdf = Path(vector_pdf).read_bytes()
        _, body = _post(
            base + "/upload?name=sample.pdf", pdf, "application/octet-stream"
        )
        assert json.loads(body)["ok"] is True
        # アップロードはページを解析しない。画面と同じく解析を頼んでから件数を見る。
        rpc_methods.dispatch(s, "parsePages", {"fileId": s.docs[0].file_id})
        # 自動適用はされない (SVG には原文が残る) が、未適用の候補として件数に上がる
        # (箇所単位で戻した後もページが一覧から消えないのと同じ理由)。
        st = rpc_methods.dispatch(s, "state", {})
        assert st["matches2"] == [[0, 1]]
        svg = rpc_methods.dispatch(s, "exportSvg", {"fileIndex": 0, "pageInFile": 0})[
            "svg"
        ]
        assert "Header A" in svg and "見出し" not in svg
        # 明示の再適用では置換される
        r = rpc_methods.dispatch(s, "reapplyDict", {})
        assert r["count"] >= 1
        svg = rpc_methods.dispatch(s, "exportSvg", {"fileIndex": 0, "pageInFile": 0})[
            "svg"
        ]
        assert "見出し" in svg
    finally:
        server.shutdown()
        server.server_close()


def test_upload_opens_pdf_under_session_lock(tmp_path, vector_pdf, monkeypatch):
    """`/upload` は PDF を `server.lock` の中で開く。

    裏の解析 (`parsePages`) が `server.lock` の中で PyMuPDF を呼び続けるので、ロックの外で
    PDF を開くと PyMuPDF が 2 つのスレッドから同時に呼ばれうる。
    """
    from web import loader as web_loader

    s = _session(tmp_path)
    server = create_server(str(config.resource_path("web")), s, token=_TOKEN)
    held = []
    real = web_loader.open_document_bytes

    def spy(name, data):
        held.append(server.lock.locked())
        return real(name, data)

    monkeypatch.setattr(web_loader, "open_document_bytes", spy)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        _, body = _post(
            f"http://127.0.0.1:{port}/upload?name=sample.pdf",
            Path(vector_pdf).read_bytes(),
            "application/octet-stream",
        )
        assert json.loads(body)["ok"] is True
        assert held == [True]
    finally:
        server.shutdown()
