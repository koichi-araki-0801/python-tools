"""ローカルサーバ (`web/server.py`) の配信・`/rpc`・`/upload` と、本文・接続の上限を確かめる。

上限のテストは、所要時間ではなく「上限に当たったら断って必ず返ること」と「上限がふつうの
使い方を妨げないこと」を見る。誰からの要求を通すか (Origin・トークン) は `test_origin_guard.py`。

「接続の上限」の節は `graph-editor/test/test_resource_limits.py` と同じ中身を並べている。
片方を変えたら両方を変える。
"""

from __future__ import annotations

import concurrent.futures
import json
import logging
import socket
import socketserver
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import quote

import config
import pytest
from dictionary.store import DictionaryStore
from web import loader, origin_guard, rpc_methods
from web import server as server_mod
from web.rpc_common import WebSession
from web.server import MAX_RPC_BYTES, MAX_UPLOAD_BYTES, create_server
from web.undo_stack import UndoStack

from .builders import call

# テストの間だけの決まった値 (本番は起動ごとに作る)。
_TOKEN = "server-test-token"

_JSON = "application/json"
_PDF = "application/octet-stream"


def _create(**kwargs):
    session = WebSession(DictionaryStore(), UndoStack())
    root = str(config.resource_path("web"))
    return create_server(root, session, token=_TOKEN, **kwargs)


@pytest.fixture
def serve():
    """サーバを起動する関数を渡し、テストの後で全部止める。"""
    servers = []

    def _serve(**kwargs):
        server = _create(**kwargs)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return server

    yield _serve
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.fixture
def server(serve):
    return serve()


def _get(server) -> tuple[int, bytes]:
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    with urllib.request.urlopen(url, timeout=5) as res:
        return res.status, res.read()


def _post(server, path: str, body: bytes, ctype: str, length: int | None = None):
    """画面と同じヘッダを付けて送り、`(ステータス, 応答の JSON)` を返す。

    `length` を渡すと、本文の長さをその値だと偽って申告する。
    """
    base = f"http://127.0.0.1:{server.server_address[1]}"
    headers = {"Origin": base, "X-Session-Token": _TOKEN, "Content-Type": ctype}
    if length is not None:
        headers["Content-Length"] = str(length)
    req = urllib.request.Request(base + path, body, headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as res:
            return res.status, json.loads(res.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def _rpc(server, method: str, **args) -> dict:
    body = json.dumps({"method": method, "args": args}).encode()
    return _post(server, "/rpc", body, _JSON)[1]


def _upload(server, data: bytes, name: str = "sample.pdf") -> dict:
    return _post(server, f"/upload?name={name}", data, _PDF)[1]


# ── 配信・/rpc・/upload ──


def test_page_upload_state_and_export_over_http(server, vector_pdf):
    status, html = _get(server)
    assert status == 200 and b"<html" in html.lower()
    assert _rpc(server, "state")["data"]["total"] == 0

    assert _upload(server, vector_pdf.read_bytes())["ok"] is True
    assert _rpc(server, "state")["data"]["total"] >= 1

    data = _rpc(server, "exportSvg", fileIndex=0, pageInFile=0)["data"]
    assert "<svg" in data["svg"] and data["name"] == "sample_p1.svg"


def test_upload_does_not_auto_apply(server, vector_pdf):
    """読み込んだだけでは辞書を適用しない。置換するのは、取り消せる「適用」だけ。"""
    s = server.session
    call(s, "dictAdd", source="Header A", target="見出し")
    assert _upload(server, vector_pdf.read_bytes())["ok"] is True

    # アップロードはページを解析しないので、画面と同じく解析を頼んでから件数を見る。
    call(s, "parsePages", fileId=s.docs[0].file_id)
    assert call(s, "state")["matches2"] == [[0, 1]]
    svg = call(s, "exportSvg")["svg"]
    assert "Header A" in svg and "見出し" not in svg

    assert call(s, "reapplyDict")["count"] >= 1
    assert "見出し" in call(s, "exportSvg")["svg"]


@pytest.mark.parametrize("name", ["report%20final.pdf", "a%2Fb.pdf", "月 報.pdf"])
def test_uploaded_name_is_kept(server, vector_pdf, name):
    """名前に % が入っていても、もう一度ほどかない (別の名前や、フォルダの区切りになる)。"""
    assert _upload(server, vector_pdf.read_bytes(), quote(name, safe=""))["ok"] is True
    assert _rpc(server, "state")["data"]["files"][0]["name"] == name


@pytest.mark.parametrize(
    "method, args, error",
    [
        ("noSuchMethod", {}, "不明な操作です: noSuchMethod"),
        ("pageSvg", {}, "ページの指定が正しくありません。"),
        (
            "pageSvg",
            {"fileIndex": 0, "pageInFile": 0},
            "ページの指定が正しくありません。",
        ),
    ],
    ids=["unknown", "no page", "no such page"],
)
def test_rpc_error_tells_the_reason(server, method, args, error):
    assert _rpc(server, method, **args)["error"] == error


def test_key_error_inside_a_method_is_logged(server, monkeypatch, caplog):
    """処理の中の誤りを「不明な操作」にすると、原因がどこにも残らない。"""

    def broken(_session, _args):
        raise KeyError("x")

    monkeypatch.setitem(rpc_methods._HANDLERS, "state", broken)
    monkeypatch.setattr(logging.getLogger("pdftosvg"), "propagate", True)
    assert "想定外のエラー" in _rpc(server, "state")["error"]
    assert "KeyError" in caplog.text


def test_upload_opens_pdf_under_session_lock(server, vector_pdf, monkeypatch):
    """PDF は `server.lock` の中で開く。

    裏の解析 (`parsePages`) がこのロックの中で PyMuPDF を呼び続けるので、外で開くと PyMuPDF が
    2 つのスレッドから同時に呼ばれうる。
    """
    held = []
    real = loader.open_document_bytes

    def spy(name, data):
        held.append(server.lock.locked())
        return real(name, data)

    monkeypatch.setattr(loader, "open_document_bytes", spy)
    assert _upload(server, vector_pdf.read_bytes())["ok"] is True
    assert held == [True]


def test_rpc_unexpected_error_is_japanese_and_logged(server, monkeypatch, caplog):
    def boom(session, args):
        raise RuntimeError("boom")

    monkeypatch.setitem(rpc_methods._HANDLERS, "state", boom)
    with caplog.at_level("ERROR", logger="pdftosvg"):
        payload = _rpc(server, "state")
    assert payload == {
        "ok": False,
        "error": "操作を完了できませんでした（想定外のエラー）。",
    }
    assert "boom" in caplog.text


def test_broken_pdf_upload_logs_original_cause(server, caplog):
    with caplog.at_level("WARNING", logger="pdftosvg"):
        payload = _upload(server, b"not a pdf at all", "broken.pdf")
    assert payload["ok"] is False
    rec = next(r for r in caplog.records if "PDF を開けませんでした" in r.getMessage())
    assert "broken.pdf" in rec.getMessage()
    assert rec.exc_info is not None and rec.exc_info[1].__cause__ is not None


# ── 本文の上限 ──


@pytest.mark.parametrize(
    "path, ctype, length, message",
    [
        (
            "/upload?name=x.pdf",
            _PDF,
            MAX_UPLOAD_BYTES + 1,
            "ファイルが大きすぎます（上限 64 MB）。",
        ),
        (
            "/rpc",
            _JSON,
            MAX_RPC_BYTES + 1,
            "送信するデータが大きすぎます（上限 8 MB）。",
        ),
        ("/rpc", _JSON, -1, "送信するデータが大きすぎます（上限 8 MB）。"),
    ],
    ids=["upload", "rpc", "negative_length"],
)
def test_oversized_body_is_refused_without_reading_it(
    server, path, ctype, length, message
):
    """申告された長さだけで断る。実体は送っていないので、読もうとすれば応答が返らない。"""
    assert _post(server, path, b"", ctype, length) == (
        413,
        {"ok": False, "error": message},
    )


# ── 接続の上限 ──


def _connect(server) -> socket.socket:
    return socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=10)


def _wait_until(pred, msg: str, timeout: float = 10.0):
    """`pred()` が真になるまで待つ。

    接続を張っただけでは枠は取られず、サーバが受理して初めて減る。決まった秒数だけ待つ形だと、
    遅い端末で枠が埋まる前に次へ進んでしまう。
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return
        time.sleep(0.02)
    raise AssertionError(msg)


def _wait_slots(server, free: int, msg: str = "枠が返っていない"):
    _wait_until(lambda: server.available_slots == free, msg)


def _drip_until_closed(sock, wait: float, limit: float) -> bool:
    """`wait` 秒ごとに 1 バイトずつ送り続け、`limit` 秒以内にサーバが閉じたら True。"""
    sock.settimeout(wait)
    end = time.monotonic() + limit
    while time.monotonic() < end:
        try:
            sock.sendall(b"a")
            if sock.recv(1) == b"":
                return True
        except TimeoutError:
            continue  # まだ開いている
        except OSError:
            return (
                True  # Windows は、閉じられた接続の読み書きを例外で知らせることがある
            )
    return False


def test_silent_connection_is_closed_by_the_handler_timeout(monkeypatch, serve):
    """何も送らない接続は、期限で閉じる。

    Origin などの検査はヘッダが届いてから走るので、無言の接続を閉じられるのはこの期限だけ。
    """
    monkeypatch.setattr(server_mod._Handler, "timeout", 0.5)
    with _connect(serve()) as sock:
        assert sock.recv(1) == b""


def test_dripping_connection_is_closed_by_the_request_deadline(monkeypatch, serve):
    """改行を送らずに少しずつ送り続ける接続も、要求 1 つあたりの期限で閉じる。

    `timeout` は受信のたびに測り直されるので、これだけでは止まらない。`timeout` を長く (5 秒)、
    要求の期限を短く (1 秒) して、閉じたのが要求の期限だと分かるようにする。
    """
    monkeypatch.setattr(server_mod._Handler, "timeout", 5.0)
    monkeypatch.setattr(origin_guard, "_MAX_REQUEST_SECONDS", 1.0)
    with _connect(serve()) as sock:
        assert _drip_until_closed(sock, wait=0.3, limit=4.0)


def test_connection_cap_accepts_exactly_the_cap_and_refuses_the_next(
    monkeypatch, serve
):
    """上限ちょうどまでは受理し、超えた接続は応答せずにすぐ切る。

    受理を 1 本ずつ確かめる。最後の 1 本だけを見ると、上限が小さくなっていても気づけない。
    """
    monkeypatch.setattr(server_mod._Handler, "timeout", 5.0)
    # 断る処理は接続を受け付けるスレッドで動くので、`_CLIENT_CLOSE_WAIT` を待つと次の接続が
    # 詰まる。待ち時間を長くして、待っていないことを時間で見る。
    monkeypatch.setattr(server_mod, "_CLIENT_CLOSE_WAIT", 5.0)
    server = serve(max_connections=2)
    assert server.available_slots == 2
    hogs = []
    try:
        for left in (1, 0):  # 無言の接続で枠を 1 つずつ埋める
            hogs.append(_connect(server))
            _wait_slots(server, left, "接続が受理されていない (上限が小さい)")

        with _connect(server) as extra:
            started = time.monotonic()
            assert extra.recv(1) == b""
            assert time.monotonic() - started < 1.0
        assert server.available_slots == 0  # 断った接続は枠を使わない
    finally:
        for sock in hogs:
            sock.close()
    _wait_slots(server, 2)
    assert _get(server)[0] == 200


def test_connection_slots_are_released_after_each_request(monkeypatch, serve):
    """処理し終えた接続は枠を返す。返し忘れると枠が減り続け、やがて全部の接続を断る。"""
    monkeypatch.setattr(server_mod._Handler, "timeout", 5.0)
    server = serve(max_connections=2)
    for _ in range(5):  # 上限より多い回数を 1 本ずつ
        assert _get(server)[0] == 200
    _wait_slots(server, 2)


def test_concurrent_requests_within_the_cap_all_succeed(monkeypatch, serve):
    """枠を取るのと返すのが同時に起きても、上限内の要求は断られない。

    同時に送るのは上限の半分にする。サーバはクライアントが閉じたのを見てから枠を返すので、
    上限ぴったりで張り直すと、まだ返っていない枠と重なって断られることがある。
    """
    monkeypatch.setattr(server_mod._Handler, "timeout", 5.0)
    server = serve(max_connections=4)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: _get(server)[0], range(12)))
    assert results == [200] * 12
    _wait_slots(server, 4)


def test_connection_slot_is_released_when_the_handler_thread_cannot_start(
    monkeypatch, serve
):
    """スレッドを起動できなかったときも、待たずに閉じて枠を返す。"""
    monkeypatch.setattr(server_mod, "_CLIENT_CLOSE_WAIT", 5.0)
    server = serve(max_connections=2)

    def boom(self, request, client_address):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(socketserver.ThreadingMixIn, "process_request", boom)
    with _connect(server) as sock:
        started = time.monotonic()
        assert sock.recv(1) == b""
        assert time.monotonic() - started < 1.0
    _wait_slots(server, 2)


def test_listen_backlog_holds_a_full_burst_while_accept_is_behind():
    """受理が遅れている間の同時接続を取りこぼさない。

    Edge は画面のファイルを同時に最大 6 本取りに来る。待ち行列が標準の 5 のままだと 6 本目が
    断られ、画面が白いままになる。サーバを動かさない (受理しない) 状態で張って確かめる。
    """
    server = _create()
    socks = []
    try:
        for _ in range(server_mod._MAX_CONNECTIONS):
            socks.append(_connect(server))
    finally:
        for sock in socks:
            sock.close()
        server.server_close()


def _get_root(sock, server, padding: int = 0) -> bytes:
    """`GET /` を送り、応答を本文の終わりまで読んで先頭部分を返す (接続は閉じない)。"""
    host = f"127.0.0.1:{server.server_address[1]}"
    pad = f"X-Pad: {'a' * padding}\r\n" if padding else ""
    sock.sendall(f"GET / HTTP/1.0\r\nHost: {host}\r\n{pad}\r\n".encode())
    with sock.makefile("rb") as reader:
        head = b"".join(iter(reader.readline, b"\r\n"))
        length = next(
            int(line.split(b":")[1])
            for line in head.splitlines()
            if line.lower().startswith(b"content-length:")
        )
        assert len(reader.read(length)) == length
    return head


def _get_raw(server, path: str) -> tuple[int, bytes, bytes]:
    """`path` を生のまま送る (`urllib` は `..` や `%2e` を書き換えうるので使わない)。"""
    with _connect(server) as sock:
        host = f"127.0.0.1:{server.server_address[1]}"
        sock.sendall(f"GET {path} HTTP/1.0\r\nHost: {host}\r\n\r\n".encode())
        data = b""
        while chunk := sock.recv(65536):
            data += chunk
    head, _, body = data.partition(b"\r\n\r\n")
    return int(head.split()[1]), head, body


def test_fonts_route_serves_only_bundled(server):
    status, head, body = _get_raw(server, "/fonts/BIZUDPGothic-Regular.ttf")
    assert status == 200 and b"Content-Type: font/ttf" in head
    assert body == config.font_path("BIZUDPGothic-Regular.ttf").read_bytes()
    for path in (
        "/fonts/../config.py",
        "/fonts/%2e%2e%2fconfig.py",
        "/fonts/bizudpgothic-regular.ttf",
        "/fonts/OFL-BIZUDPGothic.txt",
        "/fonts/nothing.ttf",
    ):
        assert _get_raw(server, path)[0] == 404, path


def test_server_lets_the_client_close_first(server):
    """応答を送った後、サーバは自分から閉じずにクライアントが閉じるのを待つ。

    サーバが先に閉じると、Edge が同じ接続元ポートを使い直したときに接続が無視される
    (`test_reconnect_from_the_same_port_…` を参照)。
    """
    with _connect(server) as sock:
        assert _get_root(sock, server).startswith(b"HTTP/1.0 200")
        sock.settimeout(0.5)
        with pytest.raises(TimeoutError):
            sock.recv(1)
    _wait_slots(server, server_mod._MAX_CONNECTIONS)


def test_server_closes_after_the_wait_limit_when_the_client_stays(monkeypatch, server):
    """クライアントが閉じなければ、`_CLIENT_CLOSE_WAIT` で閉じて枠を返す。"""
    monkeypatch.setattr(server_mod, "_CLIENT_CLOSE_WAIT", 0.3)
    with _connect(server) as sock:
        _get_root(sock, server)
        sock.settimeout(3)
        assert sock.recv(1) == b""
        _wait_slots(server, server_mod._MAX_CONNECTIONS)


def test_client_close_wait_is_a_total_deadline_not_per_recv(monkeypatch, server):
    """閉じるのを待つ期限は接続ごと。少しずつ送り続けても延びない。"""
    monkeypatch.setattr(server_mod, "_CLIENT_CLOSE_WAIT", 0.5)
    with _connect(server) as sock:
        _get_root(sock, server)
        assert _drip_until_closed(sock, wait=0.1, limit=3.0)


def test_reconnect_from_the_same_port_after_a_large_request_is_not_ignored(server):
    """大きな要求の直後に同じ接続元ポートからつなぎ直しても、無視されない。

    サーバが先に閉じると、サーバ側に接続の後始末 (TIME_WAIT) が残り、Windows は同じポートからの
    新しい接続を黙って捨てる。クライアントが先に閉じれば後始末はクライアント側に残り、つなぎ直しは
    通るか、その場で断られる (Windows では connect が、Linux では bind が失敗する)。
    """
    address = ("127.0.0.1", server.server_address[1])
    for _ in range(5):
        with socket.socket() as first:
            first.settimeout(10)
            first.bind(("127.0.0.1", 0))
            source = first.getsockname()
            first.connect(address)
            _get_root(first, server, padding=60000)
        with socket.socket() as again:
            again.settimeout(3)
            try:
                again.bind(source)
                again.connect(address)
            except TimeoutError:
                pytest.fail(f"{source} からの再接続が無視された")
            except OSError:
                pass  # その場で断られるのはよい
