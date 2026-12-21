"""接続の資源上限 (`app.py` の `_REQUEST_TIMEOUT` / `_MAX_CONNECTIONS`) の退行ガード。

「正しい入力を正しく処理する」ではなく**「迂回入力で破綻しない」**を主張する形で書く。
所要時間ではなく**上限が効くこと**を見る (実時間はマシン依存で脆い): 上限に当たったら
拒否して**必ず返る**こと、そして上限が正常系を壊していないこと。

同一オリジン検査 (`parse_request`) はリクエスト行とヘッダが届いて初めて走るので、
**何も送らない接続はガードの手前でブロックし続ける**。ここを閉じられるのはハンドラ側の
期限と受け入れ枠だけで、認可のテスト (`test_app_guard.py`) では捕まえられない。

pdftosvg の `test/test_resource_limits.py`「接続の資源上限」節と**同一仕様の複製**
である (並行実装)。2 実装の値が揃っていることは `test_parallel_impl_drift.py` が検証する。
"""

from __future__ import annotations

import concurrent.futures
import socket
import socketserver
import threading
import time
import urllib.error
import urllib.request

import app
import pytest


def _serve(**kwargs):
    """`create_server` でサーバを起動して返す (呼び出し側で shutdown)。"""
    server = app.create_server(**kwargs)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _wait_until(pred, msg: str, timeout: float = 10.0, interval: float = 0.02):
    """`pred()` が真になるまで待つ (固定 sleep の置き換え)。

    接続を張っただけでは枠は取られていない (listen キューに積まれるだけで、accept して
    初めて `process_request` が走る)。固定 sleep で待つと遅い端末では枠が埋まる前に次の
    接続を張ってしまい、上限の主張が黙って崩れる。条件で待てば、速い端末では即座に進む。
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return
        time.sleep(interval)
    raise AssertionError(msg)


def _get_ok(port: int) -> int:
    """`GET /` を 1 回投げてステータスを返す (正常系が壊れていないことの確認用)。"""
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as res:
        res.read()
        return res.status


def test_silent_connection_is_closed_by_the_handler_timeout(monkeypatch):
    """何も送らない接続はスレッドを恒久占有できない (`parse_request` は届かない)。"""
    monkeypatch.setattr(app._Handler, "timeout", 0.5)
    server = _serve()
    try:
        sock = socket.create_connection(
            ("127.0.0.1", server.server_address[1]), timeout=10
        )
        sock.settimeout(10)
        # 1 バイトも送らない。期限が効いていれば向こうから閉じる (recv が EOF を返す)。
        assert sock.recv(1) == b""
        sock.close()
    finally:
        server.shutdown()
        server.server_close()


def test_dripping_connection_is_closed_by_the_request_deadline(monkeypatch):
    """改行を送らずに少しずつ送り続ける接続も、**要求単位の絶対期限**で閉じられる。

    per-recv の `timeout` は recv ごとに再武装されるので、per-recv より短い間隔で 1 バイトずつ
    送り続ければ `readline` を無限に引き延ばして 1 スレッドを恒久占有できた。`_MAX_REQUEST_SECONDS`
    はこれを閉じる。per-recv を十分長く (5s)、期限を短く (1s) して、閉じているのが期限であること
    を主張する (pdftosvg 側と同一挙動)。
    """
    monkeypatch.setattr(app._Handler, "timeout", 5.0)
    monkeypatch.setattr(app, "_MAX_REQUEST_SECONDS", 1.0)
    server = _serve()
    try:
        sock = socket.create_connection(
            ("127.0.0.1", server.server_address[1]), timeout=10
        )
        sock.settimeout(0.3)
        start = time.monotonic()
        closed_by_server = False
        wall = (
            start + 6.0
        )  # 安全弁 (期限が効かなければここまで回り続けて False で落ちる)
        while time.monotonic() < wall:
            try:
                sock.sendall(b"a")  # 改行なし = リクエスト行は完成しない
            except OSError:
                closed_by_server = True
                break
            try:
                if sock.recv(1) == b"":  # 向こう (サーバ) が閉じた
                    closed_by_server = True
                    break
            except socket.timeout:
                pass  # まだ開いている。次のドリップへ。
            except OSError:
                # Windows は閉じた接続の recv で b"" を返さず、ConnectionAbortedError
                # (WinError 10053) を投げることがある。どちらもサーバが閉じたことを表す。
                closed_by_server = True
                break
            time.sleep(0.15)  # per-recv (5s) には遠く及ばない間隔
        sock.close()
        assert closed_by_server, "ドリップ接続が期限で閉じられていない"
        # 期限 (1s) + 余裕。per-recv (5s) にはまだ達していないので、閉じたのは期限である。
        assert time.monotonic() - start < 4.0
    finally:
        server.shutdown()
        server.server_close()


def test_connection_cap_accepts_exactly_the_cap_and_refuses_the_next(monkeypatch):
    """上限ちょうどまでは受理し、超えた接続は受け付けず即切断する (スレッドを積み上げない)。

    受理を 1 本ずつ `available_slots` で主張するのが要点。まとめて張って最後の 1 本だけを
    見る形だと、上限が過小へ退行して (例: 2 → 1) 2 本目が即切断されていても、3 本目の
    切断は同じように観測できてしまい、テストは通り抜ける。
    """
    monkeypatch.setattr(app._Handler, "timeout", 5.0)
    # 拒否は accept スレッド上なので `_CLIENT_CLOSE_WAIT` を待ってはならない (待つと拒否 1 本ごとに
    # accept ループが止まり、その間の正規の接続が待ち行列から溢れる)。期限を長くして時間で見る。
    monkeypatch.setattr(app, "_CLIENT_CLOSE_WAIT", 5.0)
    cap = 2
    server = _serve(max_connections=cap)
    port = server.server_address[1]
    assert server.available_slots == cap
    hogs = []
    try:
        for taken in range(1, cap + 1):  # 無言接続で枠を 1 つずつ埋める
            hogs.append(socket.create_connection(("127.0.0.1", port), timeout=10))
            _wait_until(
                lambda taken=taken: server.available_slots == cap - taken,
                f"{taken} 本目の接続が受理されていない (上限が過小)",
            )

        extra = socket.create_connection(("127.0.0.1", port), timeout=10)
        extra.settimeout(10)
        started = time.monotonic()
        assert extra.recv(1) == b""  # 枠が無いので応答せず切断される
        assert time.monotonic() - started < 1.0, (
            "拒否で _CLIENT_CLOSE_WAIT を待っている"
        )
        extra.close()
        # 拒否は枠を消費しない (`process_request` が acquire に失敗した側で return する)。
        assert server.available_slots == 0

        for sock in hogs:  # 枠を返せば通常のリクエストがまた通る
            sock.close()
        hogs = []
        _wait_until(lambda: server.available_slots == cap, "枠が返っていない")
        assert _get_ok(port) == 200
    finally:
        for sock in hogs:
            sock.close()
        server.shutdown()
        server.server_close()


def test_connection_slots_are_released_after_each_request(monkeypatch):
    """処理し終えた接続は枠を返す (上限を超える回数を捌いても詰まらない)。

    枠の解放を落とすと上限が**片道で減り続け**、やがて全接続を拒否する。上限そのものを
    見るテストは 1 巡しか回さないのでこの形を捕まえられない。上限より多い回数を逐次に
    投げて、最後まで通り切ることと枠が満杯へ戻ることの両方を見る。
    """
    monkeypatch.setattr(app._Handler, "timeout", 5.0)
    cap = 2
    server = _serve(max_connections=cap)
    port = server.server_address[1]
    try:
        for i in range(
            cap + 3
        ):  # 上限より多い回数を逐次に (枠が片道で減れば途中で詰まる)
            assert _get_ok(port) == 200, f"{i + 1} 回目のリクエストが通らない"
        _wait_until(lambda: server.available_slots == cap, "処理後に枠が返っていない")
    finally:
        server.shutdown()
        server.server_close()


def test_concurrent_requests_within_the_cap_all_succeed(monkeypatch):
    """上限内の同時リクエストは全部成功する (上限が正常系を壊していない)。

    逐次のテストは枠の取得と解放が 1 本ずつ交代する形しか通らない。ここは複数本の同時要求で
    上限の数倍を捌かせ、**取得と解放が競合する下でも**拒否が混ざらないことを見る。

    多重度は上限の半分にする。枠は接続が閉じ終わるまで (クライアントの FIN をサーバが受け取る
    まで、`_CLIENT_CLOSE_WAIT`) 保持されるので、閉じた直後に張り直すと、直前の接続の枠がまだ
    返っていない瞬間がある。上限ぴったりの多重度で即座に張り直す形は、その瞬間に上限を超えて
    拒否されうる (実運用の Edge は 1 つのサーバへ最大 6 本で、上限 32 に対して十分な余裕がある)。
    """
    monkeypatch.setattr(app._Handler, "timeout", 5.0)
    cap = 4
    rounds = 3
    server = _serve(max_connections=cap)
    port = server.server_address[1]
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=cap // 2) as pool:
            results = list(pool.map(lambda _: _get_ok(port), range(cap * rounds)))
        assert results == [200] * (cap * rounds)
        _wait_until(lambda: server.available_slots == cap, "処理後に枠が返っていない")
    finally:
        server.shutdown()
        server.server_close()


def test_connection_slot_is_released_when_the_handler_thread_cannot_start(monkeypatch):
    """ハンドラスレッドの起動に失敗しても枠は返る。

    取った枠を例外経路で漏らすと、上限が片道で減って最後には全接続を拒否する
    (`process_request` の `except BaseException: release`)。
    """
    monkeypatch.setattr(app._Handler, "timeout", 5.0)
    # この経路も accept スレッド上 (`_handle_request_noblock` が例外の後に `shutdown_request` を
    # 呼ぶ)。`_CLIENT_CLOSE_WAIT` を待つと accept ループが止まる。期限を長くして時間で見る。
    monkeypatch.setattr(app, "_CLIENT_CLOSE_WAIT", 5.0)
    cap = 2
    server = _serve(max_connections=cap)
    port = server.server_address[1]

    def _boom(self, request, client_address):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(socketserver.ThreadingMixIn, "process_request", _boom)
    try:
        sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        sock.settimeout(10)
        started = time.monotonic()
        assert sock.recv(1) == b""  # 起動できないので応答せず閉じられる
        assert time.monotonic() - started < 1.0, (
            "スレッド起動失敗で _CLIENT_CLOSE_WAIT を待っている"
        )
        sock.close()
        _wait_until(lambda: server.available_slots == cap, "例外経路で枠が漏れている")
    finally:
        server.shutdown()
        server.server_close()


def test_listen_backlog_holds_a_full_burst_while_accept_is_behind():
    """accept が遅れている間の同時接続を、listen の待ち行列で取りこぼさない。

    `socketserver` の既定 `request_queue_size` は 5。Edge は静的資産を同時に最大 6 本取りに
    来るので、負荷で accept ループが遅れると 6 本目が即座に拒否され (WinError 10061)、
    モジュールの読み込みが落ちてアプリが起動しない (画面が白いまま)。待ち行列を同時接続の
    上限と同じ深さにしておく。serve_forever を呼ばない = accept しない状態で張って確かめる。
    """
    server = app.create_server()
    port = server.server_address[1]
    socks = []
    try:
        for _ in range(app._MAX_CONNECTIONS):
            socks.append(socket.create_connection(("127.0.0.1", port), timeout=5))
    finally:
        for s in socks:
            s.close()
        server.server_close()


def _read_response(sock) -> bytes:
    """ステータス行・ヘッダ・Content-Length 分の本文を読み切って返す (EOF は待たない)。"""
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(65536)
        assert chunk, "応答の途中で閉じられた"
        buf += chunk
    head, _, body = buf.partition(b"\r\n\r\n")
    length = 0
    for line in head.split(b"\r\n")[1:]:
        name, _, value = line.partition(b":")
        if name.strip().lower() == b"content-length":
            length = int(value.strip())
    while len(body) < length:
        chunk = sock.recv(65536)
        assert chunk, "本文の途中で閉じられた"
        body += chunk
    return head


def _get_root(sock, port: int, padding: int = 0) -> bytes:
    pad = f"X-Pad: {'a' * padding}\r\n" if padding else ""
    sock.sendall(f"GET / HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\n{pad}\r\n".encode())
    return _read_response(sock)


def test_server_lets_the_client_close_first():
    """応答を送った後、サーバは自分から閉じずにクライアントが閉じるのを待つ。

    サーバが先に閉じるとサーバ側に TIME_WAIT が残り、Edge が同じ接続元ポートを直後に
    使い直したとき (大きなアップロードの直後) に Windows が SYN を無視して 1 秒で失敗する。
    """
    server = _serve()
    port = server.server_address[1]
    try:
        sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        assert _get_root(sock, port).startswith(b"HTTP/1.0 200")
        sock.settimeout(0.5)
        with pytest.raises(TimeoutError):
            sock.recv(1)  # サーバはまだ閉じていない
        sock.close()
        _wait_until(
            lambda: server.available_slots == app._MAX_CONNECTIONS,
            "クライアントが閉じた後に枠が返っていない",
        )
    finally:
        server.shutdown()
        server.server_close()


def test_server_closes_after_the_wait_limit_when_the_client_stays(monkeypatch):
    """クライアントが閉じなければ、`_CLIENT_CLOSE_WAIT` で閉じて枠を返す。"""
    monkeypatch.setattr(app, "_CLIENT_CLOSE_WAIT", 0.3)
    server = _serve()
    port = server.server_address[1]
    try:
        sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        _get_root(sock, port)
        sock.settimeout(5)
        started = time.monotonic()
        assert sock.recv(1) == b""
        assert time.monotonic() - started < 3
        sock.close()
        _wait_until(
            lambda: server.available_slots == app._MAX_CONNECTIONS,
            "期限で閉じた後に枠が返っていない",
        )
    finally:
        server.shutdown()
        server.server_close()


def test_client_close_wait_is_a_total_deadline_not_per_recv(monkeypatch):
    """待つ期限は接続単位。少しずつ送り続けても延びない (recv ごとに張り直すと握られる)。"""
    monkeypatch.setattr(app, "_CLIENT_CLOSE_WAIT", 0.5)
    server = _serve()
    port = server.server_address[1]
    try:
        sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        _get_root(sock, port)
        sock.settimeout(0.1)
        started = time.monotonic()
        closed = False
        while time.monotonic() - started < 4:
            try:
                sock.sendall(b"x")
                if sock.recv(1) == b"":
                    closed = True
                    break
            except TimeoutError:
                continue
            except OSError:
                closed = True
                break
        assert closed and time.monotonic() - started < 3
        sock.close()
    finally:
        server.shutdown()
        server.server_close()


def test_reconnect_from_the_same_port_after_a_large_request_is_not_ignored():
    """大きな要求の直後に同じ接続元ポートで接続し直しても、SYN が無視されない。

    サーバが先に閉じると (P, X) の TIME_WAIT がサーバ側に残り、前の接続でクライアントが大量に
    送っているとシーケンス番号の比較で新しい SYN が無視される (Windows で実測。E2E の
    `ERR_CONNECTION_TIMED_OUT` の原因)。クライアントが先に閉じれば TIME_WAIT はクライアント
    側に残り、同じ 4 タプルは作れない (Windows では bind は通り、connect が WinError 10048 で
    即座に断られる。Linux では bind が EADDRINUSE で断られる)。どちらでも「無視されて待たされる」
    ことは無い。
    """
    server = _serve()
    port = server.server_address[1]
    try:
        for _ in range(5):
            first = socket.socket()
            first.bind(("127.0.0.1", 0))
            src = first.getsockname()[1]
            first.settimeout(10)
            first.connect(("127.0.0.1", port))
            _get_root(first, port, padding=60000)
            first.close()
            again = socket.socket()
            try:
                again.bind(("127.0.0.1", src))
            except OSError:
                again.close()
                continue  # Linux: クライアント側の TIME_WAIT が同じポートの bind を断る
            again.settimeout(3)
            try:
                again.connect(("127.0.0.1", port))
            except TimeoutError:
                pytest.fail(
                    f"接続元ポート {src} からの再接続が無視された (サーバ側の TIME_WAIT)"
                )
            except OSError:
                pass  # Windows: 同じ 4 タプルが TIME_WAIT で使用中として 10048 で即座に断られる
            finally:
                again.close()
    finally:
        server.shutdown()
        server.server_close()
