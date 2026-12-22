"""接続の上限 (`app.py` の `_REQUEST_TIMEOUT`・`_MAX_CONNECTIONS` など) を確かめる。

所要時間ではなく「上限に当たったら断って必ず返ること」と「上限がふつうの使い方を妨げないこと」を
見る。誰からの要求を通すか (Origin・トークン) は `test_app_guard.py`。

`pdftosvg/test/test_server.py` の「接続の上限」の節と同じ中身を並べている。片方を変えたら両方を
変える。
"""

from __future__ import annotations

import concurrent.futures
import socket
import socketserver
import threading
import time
import urllib.request

import app
import pytest


@pytest.fixture
def serve():
    """サーバを起動する関数を渡し、テストの後で全部止める。"""
    servers = []

    def _serve(**kwargs):
        server = app.create_server(**kwargs)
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

    Origin やトークンの検査はヘッダが届いてから走るので、無言の接続を閉じられるのはこの期限だけ。
    """
    monkeypatch.setattr(app._Handler, "timeout", 0.5)
    with _connect(serve()) as sock:
        assert sock.recv(1) == b""


def test_dripping_connection_is_closed_by_the_request_deadline(monkeypatch, serve):
    """改行を送らずに少しずつ送り続ける接続も、要求 1 つあたりの期限で閉じる。

    `timeout` は受信のたびに測り直されるので、これだけでは止まらない。`timeout` を長く (5 秒)、
    要求の期限を短く (1 秒) して、閉じたのが要求の期限だと分かるようにする。
    """
    monkeypatch.setattr(app._Handler, "timeout", 5.0)
    monkeypatch.setattr(app, "_MAX_REQUEST_SECONDS", 1.0)
    with _connect(serve()) as sock:
        assert _drip_until_closed(sock, wait=0.3, limit=4.0)


def test_connection_cap_accepts_exactly_the_cap_and_refuses_the_next(
    monkeypatch, serve
):
    """上限ちょうどまでは受理し、超えた接続は応答せずにすぐ切る。

    受理を 1 本ずつ確かめる。最後の 1 本だけを見ると、上限が小さくなっていても気づけない。
    """
    monkeypatch.setattr(app._Handler, "timeout", 5.0)
    # 断る処理は接続を受け付けるスレッドで動くので、`_CLIENT_CLOSE_WAIT` を待つと次の接続が
    # 詰まる。待ち時間を長くして、待っていないことを時間で見る。
    monkeypatch.setattr(app, "_CLIENT_CLOSE_WAIT", 5.0)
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
    monkeypatch.setattr(app._Handler, "timeout", 5.0)
    server = serve(max_connections=2)
    for _ in range(5):  # 上限より多い回数を 1 本ずつ
        assert _get(server)[0] == 200
    _wait_slots(server, 2)


def test_concurrent_requests_within_the_cap_all_succeed(monkeypatch, serve):
    """枠を取るのと返すのが同時に起きても、上限内の要求は断られない。

    同時に送るのは上限の半分にする。サーバはクライアントが閉じたのを見てから枠を返すので、
    上限ぴったりで張り直すと、まだ返っていない枠と重なって断られることがある。
    """
    monkeypatch.setattr(app._Handler, "timeout", 5.0)
    server = serve(max_connections=4)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: _get(server)[0], range(12)))
    assert results == [200] * 12
    _wait_slots(server, 4)


def test_connection_slot_is_released_when_the_handler_thread_cannot_start(
    monkeypatch, serve
):
    """スレッドを起動できなかったときも、待たずに閉じて枠を返す。"""
    monkeypatch.setattr(app, "_CLIENT_CLOSE_WAIT", 5.0)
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
    server = app.create_server()
    socks = []
    try:
        for _ in range(app._MAX_CONNECTIONS):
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
    _wait_slots(server, app._MAX_CONNECTIONS)


def test_server_closes_after_the_wait_limit_when_the_client_stays(monkeypatch, server):
    """クライアントが閉じなければ、`_CLIENT_CLOSE_WAIT` で閉じて枠を返す。"""
    monkeypatch.setattr(app, "_CLIENT_CLOSE_WAIT", 0.3)
    with _connect(server) as sock:
        _get_root(sock, server)
        sock.settimeout(3)
        assert sock.recv(1) == b""
        _wait_slots(server, app._MAX_CONNECTIONS)


def test_client_close_wait_is_a_total_deadline_not_per_recv(monkeypatch, server):
    """閉じるのを待つ期限は接続ごと。少しずつ送り続けても延びない。"""
    monkeypatch.setattr(app, "_CLIENT_CLOSE_WAIT", 0.5)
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
