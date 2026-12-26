"""アプリの画面以外から来た要求を断ること (`app.py`) を、外からの要求で確かめる。

断るべき要求では、403 が返ることに加えて、**何も起きていないこと** (終了の合図・最終アクセス
時刻が変わらない) も見る。403 だけを見ると、実行してから 403 を返す誤りに気づけない。`/quit` が
外から通ると、編集中の内容が消える。

ヘッダの検査を試すときは正しいトークンを添え、トークンの検査を試すときはヘッダを全部正しく
する。2 つ同時に誤らせると、片方の検査が壊れても、もう片方が断って通ってしまう。

`pdftosvg/test/test_origin_guard.py` と同じ中身を並べている。片方を変えたら両方を変える。
"""

from __future__ import annotations

import http.client
import http.server
import io
import socket
import threading
import time

import app
import pytest

# 「ヘッダを付けない」(`None`) と区別するための印。正しい値を付けて送る。
_DEFAULT = object()


@pytest.fixture
def server(monkeypatch):
    """`create_server` で組んだ実サーバ を空きポートで動かす。"""
    monkeypatch.setattr(app, "_QUIT_GRACE", 0.2)
    srv = app.create_server()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()


def _request(
    port, method, target, *, host=_DEFAULT, headers=(), body=None, raw_tail=None
):
    """要求の行とヘッダを自分で組み立てて 1 往復し、`(status, body, headers)` を返す。

    `urllib` は Host を URL から決めてしまい、偽の Host を送れないので使わない。
    """
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.putrequest(method, target, skip_host=True, skip_accept_encoding=True)
        if host is _DEFAULT:
            conn.putheader("Host", f"127.0.0.1:{port}")
        elif host is not None:
            conn.putheader("Host", host)
        for name, value in headers:
            conn.putheader(name, value)
        if body is not None and not any(
            n.lower() == "transfer-encoding" for n, _ in headers
        ):
            conn.putheader("Content-Length", str(len(body)))
        conn.endheaders()
        if body is not None:
            conn.send(body)
        if raw_tail is not None:
            conn.send(raw_tail)
        res = conn.getresponse()
        return res.status, res.read(), res.headers
    finally:
        conn.close()


def _post(server, target, *, origin=_DEFAULT, token=_DEFAULT, headers=(), **kw):
    """正しい Origin とトークンを付けて POST する。値を渡すと差し替え、`None` なら付けない。"""
    port = server.server_address[1]
    if origin is _DEFAULT:
        origin = f"http://127.0.0.1:{port}"
    if token is _DEFAULT:
        token = getattr(server, "guard_token", None)
    given = [("Origin", origin), ("X-Session-Token", token)]
    headers = [(name, value) for name, value in given if value is not None] + [*headers]
    return _request(port, "POST", target, headers=headers, **kw)


# ── 正しい要求は通る ──


def test_ui_html_is_served(server):
    port = server.server_address[1]
    status, body, _ = _request(port, "GET", "/")
    assert status == 200 and b"<html" in body.lower()


def test_localhost_host_and_case_and_padding_pass(server):
    """`localhost` 表記・大文字・前後の空白は、同じものとみなして通す。"""
    port = server.server_address[1]
    for host in (f"  127.0.0.1:{port}  ", f"LOCALHOST:{port}"):
        assert _request(port, "GET", "/", host=host)[0] == 200, host


@pytest.mark.parametrize("in_query", [False, True])
def test_quit_beacon_sets_quit_event(server, in_query):
    """窓を閉じたときの合図 (`navigator.sendBeacon`) は通る。

    sendBeacon はヘッダを付けられないので、トークンは URL でも受け取る。
    """
    if in_query:
        status, _, _ = _post(server, f"/quit?token={server.guard_token}", token=None)
    else:
        status, _, _ = _post(server, "/quit")
    assert status == 204
    # 再読み込みでも同じ合図が来るので、すぐには終わらない
    assert server.quit_event.is_set() is False
    assert server.quit_event.wait(5) is True


@pytest.mark.parametrize(
    "method, target, token, quits",
    [
        ("POST", "/ping", _DEFAULT, False),  # 開き直した画面からの知らせ
        ("POST", "/ping", None, True),
        ("GET", "/", None, True),
    ],
    ids=["ping", "ping without token", "get"],
)
def test_reloaded_page_cancels_quit(server, method, target, token, quits):
    """画面を開き直しただけなら終わらない。外から届く要求では、終了を取り消せない。"""
    _post(server, "/quit")
    if method == "GET":
        _request(server.server_address[1], "GET", target)
    else:
        _post(server, target, token=token)
    assert server.quit_event.wait(app._QUIT_GRACE * 4) is quits


def test_ping_refreshes_last_seen(server):
    server.last_seen = -1.0
    assert _post(server, "/ping")[0] == 204
    assert server.last_seen > 0.0


# ── アプリを終わらせる /quit ──


def _assert_not_quit(server, response):
    status, body, _ = response
    assert status == 403 and body == b"forbidden"
    assert server.quit_event.is_set() is False


@pytest.mark.parametrize(
    "origin",
    [
        None,  # Origin 無し (ブラウザではない)
        "https://evil.example",  # 別のサイト
        "http://127.0.0.1:65535",  # 同じ PC の別のポート
        "null",  # sandbox 付きの iframe・file://
        "http://127.0.0.1:{port}.evil.com",  # 前方一致なら通ってしまう値
    ],
)
def test_quit_rejects_wrong_origin(server, origin):
    origin = origin and origin.format(port=server.server_address[1])
    _assert_not_quit(server, _post(server, "/quit", origin=origin))


def test_quit_rejects_duplicate_origin_headers(server):
    """正しい Origin を 2 本目に潜ませる。先頭だけ・末尾だけを見る実装では気づけない。"""
    good = ("Origin", f"http://127.0.0.1:{server.server_address[1]}")
    bad = "https://evil.example"
    _assert_not_quit(server, _post(server, "/quit", origin=bad, headers=[good]))


@pytest.mark.parametrize(
    "ctype",
    [
        "text/plain;charset=UTF-8",
        "application/x-www-form-urlencoded",
        "multipart/form-data; boundary=x",
        "application/json+evil",  # 前方一致なら通ってしまう値
        "x/application/json",  # 部分一致なら通ってしまう値
    ],
)
def test_quit_rejects_content_types_other_sites_can_send(server, ctype):
    """先頭の 3 つは、別のサイトがブラウザの事前確認なしに送れる形式。"""
    headers = [("Content-Type", ctype)]
    _assert_not_quit(server, _post(server, "/quit", headers=headers, body=b"x"))


@pytest.mark.parametrize("token", [None, "", "wrong-token", "{token:.8}"])
def test_quit_rejects_wrong_token(server, token):
    """別のサイトの枠 (iframe) に埋め込まれたこのアプリ自身や、同じ PC の別のプログラムは、
    ヘッダを全部正しくできる。残る壁はトークンだけ。

    最後の行は正しいトークンの先頭 8 文字。
    """
    token = token and token.format(token=server.guard_token)
    _assert_not_quit(server, _post(server, "/quit", token=token))


@pytest.mark.parametrize(
    "target, kwargs",
    [
        # 正しいトークンを 2 本目に潜ませる
        pytest.param(
            "/quit?token=wrong&token={token}", {"token": None}, id="two_tokens"
        ),
        # 本文があるのに Content-Type が無い
        pytest.param("/quit", {"body": b"{}"}, id="body_without_type"),
        # 要求の行に URL を丸ごと書く。経路は `/quit` と読めるが、Host は攻撃者の値にできる
        pytest.param("http://127.0.0.1:{port}/quit", {}, id="absolute_url"),
        pytest.param(
            "http://127.0.0.1:{port}/quit",
            {"host": "evil.example"},
            id="absolute_url_and_host",
        ),
        # 本文の長さの読み方が食い違うと、残りが次の要求として読まれうる
        pytest.param(
            "/quit",
            {"headers": [("Transfer-Encoding", "chunked")], "raw_tail": b"0\r\n\r\n"},
            id="chunked",
        ),
    ],
)
def test_quit_rejects_malformed_requests(server, target, kwargs):
    target = target.format(port=server.server_address[1], token=server.guard_token)
    _assert_not_quit(server, _post(server, target, **kwargs))


def test_unread_body_does_not_reset_the_connection(monkeypatch, server):
    """本文を読み残したまま閉じても、403 がクライアントに届く。

    読み残しがあるまま閉じると、OS が接続を切り捨て、送信済みの 403 まで消える。上の chunked の
    行は続きが届く時機しだいで見逃すので、403 を送り終えた頃に続きを送って確かめる。
    """
    # ふつうの応答の後にクライアントを待つ仕組みを切り、断るときの読み捨てだけで守れることを見る
    monkeypatch.setattr(app, "_CLIENT_CLOSE_WAIT", 0)
    port = server.server_address[1]
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.putrequest("POST", "/quit", skip_host=True, skip_accept_encoding=True)
        conn.putheader("Host", f"127.0.0.1:{port}")
        conn.putheader("Origin", f"http://127.0.0.1:{port}")
        conn.putheader("X-Session-Token", server.guard_token)
        conn.putheader("Transfer-Encoding", "chunked")
        conn.endheaders()
        time.sleep(0.1)  # サーバが 403 を送り終えるのを待つ
        conn.send(b"0\r\n\r\n")
        res = conn.getresponse()
        assert res.status == 403
        assert res.read() == b"forbidden"
    finally:
        conn.close()
    assert server.quit_event.is_set() is False


# ── 無操作で終わるまでの時計を進める /ping と GET ──


@pytest.mark.parametrize(
    "kwargs",
    [
        {"token": None},
        {"origin": "https://evil.example"},
        {"headers": [("Content-Length", "0"), ("Content-Length", "0")]},
    ],
    ids=["no_token", "foreign_origin", "two_lengths"],
)
def test_rejected_ping_does_not_refresh_last_seen(server, kwargs):
    """外から `/ping` を送り続けて、アプリを終わらせないようにできてはいけない。"""
    server.last_seen = -1.0
    assert _post(server, "/ping", **kwargs)[0] == 403
    assert server.last_seen == -1.0


@pytest.mark.parametrize(
    "target", ["/", "/favicon.ico", "/styles.css", "/does-not-exist"]
)
def test_get_without_origin_does_not_refresh_last_seen(server, target):
    """別のサイトの `<img src>` でも GET は届く (Origin は付かない)。応答はするが時計は進めない。"""
    port = server.server_address[1]
    server.last_seen = -1.0
    assert _request(port, "GET", target)[0] in (200, 204, 404)
    assert server.last_seen == -1.0


# ── 画面のファイルの配信 (GET) ──


def test_get_does_not_require_a_token(server):
    """画面が読む `.js` や `.css` の要求にはトークンが載らないので、GET では求めない。"""
    port = server.server_address[1]
    for target in ("/", "/js/main.js", f"/?token={server.guard_token}"):
        assert _request(port, "GET", target)[0] == 200, target


def test_token_is_never_served(server):
    """トークンを配信物に埋めない。`GET /` は誰でも送れるので、埋めると読み出される。"""
    port = server.server_address[1]
    token = server.guard_token.encode()
    for target in (
        "/",
        "/ui.html",
        "/js/main.js",
        "/styles.css",
        "/lib/leader_geom.cjs",
    ):
        status, body, headers = _request(port, "GET", target)
        assert status == 200, target
        assert token not in body, target
        assert token not in str(headers).encode(), target


@pytest.mark.parametrize(
    "target, host",
    [
        ("/", "evil.example"),  # 攻撃者の名前を 127.0.0.1 に向けたときに届く値
        ("/js/main.js", "evil.example"),
        ("/", "127.0.0.1.evil.com:{port}"),  # 前方一致なら通ってしまう値
        ("/", "evil.com:{port}"),  # 部分一致なら通ってしまう値
        ("/", "127.0.0.1.:{port}"),  # 末尾のドット
        ("/", "[::1]:{port}"),  # IPv6 の表記
        ("/", None),  # Host 無し
    ],
)
def test_get_rejected_on_host_mismatch(server, target, host):
    port = server.server_address[1]
    host = host and host.format(port=port)
    assert _request(port, "GET", target, host=host)[0] == 403


def test_rejects_duplicate_host_headers(server):
    port = server.server_address[1]
    good = ("Host", f"127.0.0.1:{port}")
    assert _request(port, "GET", "/", host="evil.example", headers=[good])[0] == 403


# ── 設定忘れと応答のヘッダ ──


def test_unconfigured_server_rejects_everything():
    """検査の設定を忘れてサーバを組んだときは、素通しではなく全部断る。"""
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), app._Handler)
    srv.quit_event = threading.Event()
    srv.last_seen = 0.0
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    try:
        assert _request(port, "GET", "/")[0] == 403
        assert _post(srv, "/quit")[0] == 403
        assert srv.quit_event.is_set() is False
    finally:
        srv.shutdown()
        srv.server_close()


def test_no_cors_headers_are_ever_emitted(server):
    """別のサイトに読ませる許可 (`Access-Control-Allow-…`) を、どの応答にも付けない。"""
    port = server.server_address[1]
    preflight = [("Origin", f"http://127.0.0.1:{port}")]
    responses = [
        _request(port, "GET", "/"),
        _request(port, "GET", "/", host="evil.example"),
        _post(server, "/ping"),
        _post(server, "/ping", origin="https://evil.example"),
        _request(port, "OPTIONS", "/quit", headers=preflight),
    ]
    for _, _, headers in responses:
        assert "access-control-" not in str(headers).lower()


def _raw_head(port, request: bytes) -> bytes:
    """要求をそのまま送り、応答のヘッダ部を返す (`http.client` は長すぎる行を送れない)。"""
    with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
        sock.sendall(request)
        with sock.makefile("rb") as reader:
            return b"".join(iter(reader.readline, b"\r\n"))


def test_security_headers_are_sent_on_every_response(server):
    """防御のヘッダが、失敗の応答も含めて全部に 1 回ずつ付く。

    1 つでも欠けた応答があると、別のサイトがその URL を枠に埋め込んだり、応答の有無からこの
    アプリのポートを探したりできる。標準ライブラリが自分で返す応答 (HEAD の 501 と、
    長すぎる URL の 414) も含める。
    """
    port = server.server_address[1]
    host = f"Host: 127.0.0.1:{port}\r\n"
    origin = f"Origin: http://127.0.0.1:{port}\r\n"
    token = f"X-Session-Token: {server.guard_token}\r\n"
    requests = [
        (200, f"GET / HTTP/1.1\r\n{host}"),
        (404, f"GET /does-not-exist HTTP/1.1\r\n{host}"),
        (403, "GET / HTTP/1.1\r\nHost: evil.example\r\n"),
        (204, f"POST /ping HTTP/1.1\r\n{host}{origin}{token}"),
        (501, f"HEAD / HTTP/1.1\r\n{host}"),
        (414, f"GET /{'a' * 70000} HTTP/1.1\r\n{host}"),
    ]
    for status, request in requests:
        head = _raw_head(port, f"{request}\r\n".encode())
        assert head.split()[1] == str(status).encode()
        headers = http.client.parse_headers(io.BytesIO(head.split(b"\r\n", 1)[1]))
        assert headers.get_all("X-Frame-Options") == ["DENY"], status
        assert headers.get_all("X-Content-Type-Options") == ["nosniff"], status
        corp = headers.get_all("Cross-Origin-Resource-Policy")
        assert corp == ["same-origin"], status
        [csp] = headers.get_all("Content-Security-Policy")
        assert "frame-ancestors 'none'" in csp, status
        assert "default-src 'self'" in csp, status


def test_csp_opens_only_the_exceptions_the_ui_actually_needs(server):
    """例外は、画面と SVG の `<style>`、SVG に埋め込む画像とフォントだけ。スクリプトには開けない。"""
    port = server.server_address[1]
    csp = _request(port, "GET", "/")[2]["Content-Security-Policy"]
    directives = {name: rest for name, *rest in map(str.split, csp.split(";"))}
    assert directives == {
        "default-src": [
            "'self'"
        ],  # script-src を書かなければ、この値がスクリプトにも効く
        "style-src": ["'self'", "'unsafe-inline'"],
        "img-src": ["'self'", "data:"],
        "font-src": ["'self'", "data:"],
        "object-src": ["'none'"],
        "base-uri": ["'none'"],
        "frame-ancestors": ["'none'"],
    }


def test_reject_logging_is_capped_per_reason(server, caplog):
    """断った記録は、理由ごとに先頭の数件だけログに残す (送り続けてログを膨らませられない)。"""
    port = server.server_address[1]
    with caplog.at_level("WARNING", logger="labeleditor"):
        for _ in range(app._REJECT_LOG_LIMIT + 3):
            _request(port, "GET", "/", host="evil.example")
    lines = [r for r in caplog.records if "host-mismatch" in r.getMessage()]
    assert len(lines) == app._REJECT_LOG_LIMIT
    # 相手が送った値の改行で、ログの行を偽れない
    assert all("\n" not in r.getMessage() for r in lines)
