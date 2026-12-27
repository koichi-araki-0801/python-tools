"""ローカル HTTP サーバ (127.0.0.1 のみ・標準ライブラリ)。

画面は Edge のアプリモードで開き、このサーバと HTTP でやり取りする (graph-editor と同じ形)。
本ハンドラは以下を担う:

- `GET /` ほか: `resources/web/` の静的配信 (拡張子ホワイトリスト + パストラバーサル防止)
- `GET /fonts/<名前>`: 同梱書体の配信 (画面の表示用。`model/fonts.py` の表と完全に一致する名前だけ)
- `POST /rpc`: `{method, args}` を受け `rpc_methods.py` の `dispatch` へ流し `{ok, data}` を返す
- `POST /upload?name=...`: PDF バイト列を受け `loader.py` の `open_document_bytes` で開く（ページの解析はしない）
- `POST /quit` / `POST /ping`: ウィンドウ閉鎖ビーコン / 生存ハートビート (`app.py` のライフサイクル管理用)

ファイル入出力 (PDF を開く / SVG を保存) は画面が `<input type=file>` と `<a download>` で行い、
本サーバはバイト列の受け渡しと純粋な状態操作だけを行う (graph-editor と同じ思想)。
`ThreadingHTTPServer` のため、セッション状態の変更は `server.lock` で直列化する。
"""

from __future__ import annotations

import http.server
import json
import logging
import os
import threading
import time
from urllib.parse import parse_qs, urlsplit

import config
from engine.pdf_engine import PdfOpenError
from model import fonts

from web import loader, origin_guard, rpc_methods
from web.rpc_common import WebSession

_log = logging.getLogger("pdftosvg")

# 受け付けるリクエスト本文の上限。同時接続数 (`_MAX_CONNECTIONS`) と無通信上限
# (`_REQUEST_TIMEOUT`) を入れてもなお、巨大な Content-Length を申告してゆっくり送れば
# 1 接続でメモリを積み上げられる (時間ではなく量の上限が要る)。
# 申告値がこれを超えたら**本文を読まずに** 413 を返す (読んでから捨てるのは DoS を防がない)。
MAX_UPLOAD_BYTES = 64 * 1024 * 1024
MAX_RPC_BYTES = 8 * 1024 * 1024

# 1 接続あたりのソケット無通信上限 (秒)。これが無いと `handle_one_request` の
# `rfile.readline()` が**永久にブロック**し、`parse_request()` のガードにすら到達しない
# (ガードはリクエスト行とヘッダが届いて初めて走る)。何も送らない接続を並べるだけで
# ハンドラスレッドを恒久的に占有できてしまうので、期限を切って閉じる。
# ローカル UI との往復は数ミリ秒なので、10 秒は正常系に十分な余裕がある。
_REQUEST_TIMEOUT = 10.0

# 同時に処理する接続数の上限。`ThreadingHTTPServer` は接続ごとに無制限にスレッドを
# 起こすため、上限が無いとスレッドとスタックメモリを食い潰せる。超過分は**受け付けずに
# 即切断**する (キューに積むと結局その接続を抱えることになる)。UI は 1 つで、
# 同時接続は静的資産の並列取得ぶん程度しか要らない。応答後にクライアントの FIN を待つ間
# (`_CLIENT_CLOSE_WAIT`) も枠を持つので、閉じてすぐ張り直すクライアントは一時的に 2 枠を使う。
_MAX_CONNECTIONS = 32

# 終了の合図 (`/quit`) を受けてから、本当に終わるまで待つ秒数。画面の再読み込みでも同じ合図が
# 来るので、待つ間に開き直した画面から知らせが届けば終わらない。画面が知らせを送る間隔
# (`ping-worker.js`) より長くする。
# ⚠ graph-editor (`app.py` の同名定数と関数) との並行実装。値ごと揃えること。
_QUIT_GRACE = 5


def _request_quit(server):
    """終了の合図を受けた。`_QUIT_GRACE` 秒のあいだ画面から何も届かなければ終わる。"""
    seen = server.last_seen

    def quit_if_silent():
        if server.last_seen == seen:
            server.quit_event.set()

    timer = threading.Timer(_QUIT_GRACE, quit_if_silent)
    timer.daemon = True
    timer.start()


# 応答を送った後、クライアントが接続を閉じるのを待つ上限 (秒、接続単位の絶対期限)。
# サーバが先に閉じるとサーバ側に TIME_WAIT が残り、Edge が同じ接続元ポートを直後に使い直した
# とき (大きなアップロードの直後) に Windows がその SYN を無視して 1 秒で失敗する (2026-09-29
# 実測。画面が白いまま・操作が失敗する)。クライアントに先に閉じさせれば TIME_WAIT は
# クライアント側に残り、そのポートは同じ宛先へ使い直されない。Edge は HTTP/1.0 の応答を
# 読み終えると即座に閉じるので、正常系で待つのは数ミリ秒。
_CLIENT_CLOSE_WAIT = 2.0

# 静的配信を許す拡張子と MIME。
# 同梱書体を返す GET の頭 (`_Handler._serve_font`)
_FONTS_PREFIX = "/fonts/"

_MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".ico": "image/x-icon",
}


class _Handler(origin_guard.GuardedHTTPRequestHandler):
    """静的配信 + RPC + アップロード + ライフサイクルビーコンの最小ハンドラ。

    同一オリジン検査とセッショントークン認可は基底の `parse_request()` が一手に引き受ける
    ので、以下の `do_*` / `_handle_*` に検査は書かない (`web/origin_guard.py` 参照)。
    `/rpc` `/upload` `/quit` `/ping` はすべて非安全メソッドなので、この 1 箇所でまとめて
    トークンを要求できている。ここへ `do_GET` の副作用や機微データの読み出しを足すと、
    Origin もトークンも要求しない安全メソッドの経路が穴になる点にだけ注意する。
    """

    # ソケットの無通信上限 (`socketserver.StreamRequestHandler.setup` が `settimeout` する)。
    # 基底の `handle_one_request` は `socket.timeout` を捕まえて接続を閉じるので、
    # ここに値を置くだけで「何も送らない接続」がスレッドを抱え続ける形が閉じる。
    timeout = _REQUEST_TIMEOUT

    # ローカル単一ユーザ用途。アクセスログは出さない。
    def log_message(self, *args):
        pass

    # ── 送信ヘルパ ──
    def _send(self, code, body=b"", ctype="text/plain; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        # frame 化などを断つ防御ヘッダは、基底の `end_headers` がすべての応答に載せる
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _send_json(self, obj, code=200):
        self._send(
            code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8"
        )

    # `last_seen` の更新は基底 `GuardedHTTPRequestHandler._touch_if_same_origin` が
    # Origin 完全一致時にだけ行う。ここへ書き戻すと Origin 無し GET で watchdog を
    # 無期限に延命できるようになる (`origin_guard.py` の同名メソッドの doc を見よ)。

    # ── GET (静的配信) ──
    def do_GET(self):
        path = urlsplit(self.path).path
        if path in ("/", "/index.html"):
            self._serve_file("index.html")
        elif path == "/favicon.ico":
            self._send(204)
        elif path.startswith(_FONTS_PREFIX):
            self._serve_font(path[len(_FONTS_PREFIX) :])
        else:
            self._serve_file(path.lstrip("/"))

    def _serve_font(self, name: str):
        """同梱書体を返す (画面の表示で `pageSvg` の `@font-face` が読む)。

        `resources/web` の配信とは分け、名前は `fonts.bundled_font_name` の表と完全に一致する
        ものだけを通す (パスを組み立てないので、`..` などはそもそも表に当たらず 404)。書体は
        秘密ではない。`Cache-Control: no-store` のままでも、同じ画面の中では Edge が読み込んだ
        書体を使い回すので、ページを描き直すたびに読み直すことはない。
        """
        filename = fonts.bundled_font_name(name)
        if filename is None:
            self._send(404, b"not found")
            return
        try:
            body = config.font_path(filename).read_bytes()
        except OSError:
            self._send(404, b"not found")
            return
        self._send(200, body, "font/ttf")

    def _serve_file(self, rel: str):
        """`resources/web` 配下のファイルを配信する。拡張子ホワイトリスト一致かつ
        解決後パスがルート配下のものだけを返す (パストラバーサル防止)。それ以外は 404。"""
        root = self.server.web_root
        ctype = _MIME.get(os.path.splitext(rel)[1].lower())
        if not rel or ctype is None:
            self._send(404, b"not found")
            return
        full = os.path.normpath(os.path.join(root, rel))
        if full != root and not full.startswith(root + os.sep):
            self._send(404, b"not found")
            return
        try:
            with open(full, "rb") as f:
                body = f.read()
        except OSError:
            self._send(404, b"not found")
            return
        self._send(200, body, ctype)

    # ── POST ──
    def do_POST(self):
        path = urlsplit(self.path).path
        if path == "/rpc":
            self._handle_rpc()
        elif path == "/upload":
            self._handle_upload()
        elif path == "/quit":
            self._send(204)
            _request_quit(self.server)
        elif path == "/ping":
            self._send(204)
        else:
            self._send(404, b"not found")

    def _read_body(self, limit: int) -> "bytes | None":
        """Content-Length 分を確実に読み切る (大きな PDF での短絡読み防止)。

        申告値が `limit` を超えていたら**本文を読まずに** None を返す。読んでから捨てる
        のは DoS を防がない (受け取らないのが最も安い)。呼び出し側は 413 を返して
        `close_connection` を立てること — 読み切らずに応答すると keep-alive が壊れる。
        """
        raw = self.headers.get("Content-Length")
        if raw is None:
            return b""
        try:
            n = int(raw)
        except ValueError:
            return None
        if n < 0 or n > limit:
            return None
        buf = bytearray()
        while len(buf) < n:
            chunk = self.rfile.read(n - len(buf))
            if not chunk:
                break
            buf.extend(chunk)
        return bytes(buf)

    def _too_large(self, limit: int, what: str) -> None:
        self.close_connection = True
        self._send_json(
            {
                "ok": False,
                "error": f"{what}が大きすぎます（上限 {limit // (1024 * 1024)} MB）。",
            },
            413,
        )

    def _handle_rpc(self):
        body = self._read_body(MAX_RPC_BYTES)
        if body is None:
            self._too_large(MAX_RPC_BYTES, "送信するデータ")
            return
        try:
            req = json.loads(body or b"{}")
            method = req.get("method")
            args = req.get("args") or {}
        except (json.JSONDecodeError, AttributeError):
            self._send_json(
                {"ok": False, "error": "要求の形式が正しくありません。"}, 400
            )
            return
        try:
            with self.server.lock:
                data = rpc_methods.dispatch(self.server.session, method, args)
        except ValueError as exc:
            self._send_json({"ok": False, "error": str(exc)})
        except Exception:  # noqa: BLE001
            _log.exception("RPC で想定外のエラー: %s", method)
            self._send_json(
                {"ok": False, "error": "操作を完了できませんでした（想定外のエラー）。"}
            )
        else:
            self._send_json({"ok": True, "data": data})

    def _handle_upload(self):
        qs = parse_qs(urlsplit(self.path).query)
        name = (qs.get("name") or ["document.pdf"])[0]
        data = self._read_body(MAX_UPLOAD_BYTES)
        if data is None:
            self._too_large(MAX_UPLOAD_BYTES, "ファイル")
            return
        try:
            session = self.server.session
            # PDF を開く処理も `server.lock` の中で行う。裏の解析 (`parsePages`) がこのロックの
            # 中で PyMuPDF を呼び続けるので、外で開くと PyMuPDF が 2 つのスレッドから同時に
            # 呼ばれうる (PyMuPDF は別々の文書でも同時の使用を保証しない)。開くのはページ数を
            # 数えるだけで短い (実測 82 ms)。本文の受信はロックの外で済んでいる。ページの解析は
            # ここではせず、画面が `parsePages` で少しずつ頼む。
            with self.server.lock:
                doc = loader.open_document_bytes(name, data)
                # 履歴のリセットは解析が成功してから。解析の**前**にクリアすると、
                # 読み込みに失敗したとき「読めなかったのに Undo 履歴だけ消えている」
                # 状態になる。
                session.undo.clear()
                session.add_document(doc)
        except (PdfOpenError, ValueError) as exc:
            if isinstance(exc, PdfOpenError):
                # 画面へ返すのは要約だけ。PyMuPDF の元の例外 (__cause__) はここでしか残らない。
                _log.warning("PDF を開けませんでした: %s", name, exc_info=exc)
            self._send_json({"ok": False, "error": str(exc)})
        except Exception:  # noqa: BLE001
            _log.exception("PDF の読み込みで想定外のエラー")
            self._send_json(
                {"ok": False, "error": "PDF を読み込めませんでした（想定外のエラー）。"}
            )
        else:
            self._send_json({"ok": True, "data": {"total": len(session.docs)}})


class _BoundedThreadingHTTPServer(http.server.ThreadingHTTPServer):
    """同時処理数に上限を持つ `ThreadingHTTPServer`。

    標準の `ThreadingMixIn` は接続ごとに無条件でスレッドを起こす。ローカル待受とはいえ
    同一マシンの別プロセスは自由に繋げるので、上限が無いとスレッド数で押し潰せる。
    空きが無ければ**キューへ積まず即切断**する: 積んでも接続とメモリは抱えたままで、
    上限の意味が消えるためである。
    """

    def __init__(self, *args, max_connections: "int | None" = None, **kwargs):
        # 既定値は呼び出し時に読む (定義時に束縛するとテストから上限を差し替えられない)。
        limit = max_connections or _MAX_CONNECTIONS
        self._slots = threading.BoundedSemaphore(limit)
        # listen の待ち行列を同時接続の上限と同じ深さにする (`listen` は `super().__init__` の
        # 中の `server_activate` が呼ぶので、その前に設定する)。既定の 5 のままだと、Edge が
        # 静的資産を同時に 6 本取りに来たとき、負荷で accept が遅れると 6 本目が即座に拒否され、
        # モジュールの読み込みが落ちて画面が白いまま起動しない。待ち行列は受理前の接続を積む
        # だけで、同時に処理する数の上限 (`_slots`) はこれまでどおり効く。
        self.request_queue_size = limit
        super().__init__(*args, **kwargs)

    @property
    def available_slots(self) -> int:
        """残っている同時接続の枠数。**観測専用**で、受理の判定には使わない
        (判定は `process_request` の `acquire(blocking=False)` が原子的に行う)。

        テストが「accept 済みの本数」を待ち合わせるための唯一の窓である。接続は張った
        だけでは枠を取らない (listen キューに積まれるだけで、accept して初めて
        `process_request` が走る) ため、これが無いと固定 sleep でしか枠の充填を判定できず、
        遅い端末で上限の主張が黙って崩れる。`BoundedSemaphore` の内部カウンタを読むのは、
        別のカウンタを並べて二重管理にすると本体と食い違いうるためである。"""
        return self._slots._value

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            # accept スレッド上なので待たない (`shutdown_request` はクライアントを待つ)。
            super().shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            # スレッド生成に失敗した場合。取った枠は必ず返す (漏らすと上限が
            # 片道で減り続け、やがて全接続を拒否する)。接続もここで待たずに閉じる:
            # 呼び出し元 (`_handle_request_noblock`) は accept スレッド上で `shutdown_request` を
            # 呼ぶので、閉じておかないと `_CLIENT_CLOSE_WAIT` の間 accept ループが止まる
            # (閉じ済みのソケットへの `shutdown_request` は即座に OSError で抜ける)。
            self._slots.release()
            super().shutdown_request(request)
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def shutdown_request(self, request):
        """接続の後始末。**クライアントが先に閉じるのを待ってから**閉じる (`_CLIENT_CLOSE_WAIT`)。

        期限は接続単位の絶対期限で、recv ごとに張り直さない (少しずつ送り続ける相手に
        延ばされない。`_linger_close` と同じ規約)。待っている間に届いたデータは読み捨てる。
        RST で閉じる (`SO_LINGER` 0) 形は採らない: 送信バッファの応答ごと捨てられる。
        """
        deadline = time.monotonic() + _CLIENT_CLOSE_WAIT
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                request.settimeout(remaining)
                if not request.recv(65536):
                    break
        except OSError:
            pass
        self.close_request(request)


def create_server(
    web_root: str,
    session: WebSession,
    port: int = 0,
    token: str | None = None,
    max_connections: int | None = None,
) -> http.server.ThreadingHTTPServer:
    """127.0.0.1 で待ち受けるサーバを構築する (まだ serve はしない)。既定の `port=0` は
    空きポート。固定ポートが要る E2E も**この関数を通す**こと: `ThreadingHTTPServer` を
    手組みすると `configure_guard` を忘れて `unconfigured` の全拒否になり、同時接続の上限
    (`_BoundedThreadingHTTPServer`) も落ちる。許可リストは bind 後の実ポートから作る。

    `token` はセッショントークン。既定 (`None`) では起動ごとに新しい値を作る。固定値を
    渡してよいのはテスト・E2E の使い捨てサーバだけで、本番経路 (`app.py`) は既定に任せる。
    発行後の値は `server.guard_token` から読める (`--app=` の URL へ載せる用)。
    `max_connections` の既定 (`None`) は `_MAX_CONNECTIONS`。差し替えるのは上限が効くことを
    見るテストだけで、本番経路は既定に任せる。"""
    server = _BoundedThreadingHTTPServer(
        ("127.0.0.1", port), _Handler, max_connections=max_connections
    )
    server.web_root = os.path.abspath(web_root)
    server.session = session
    server.lock = threading.Lock()
    server.quit_event = threading.Event()
    server.last_seen = time.monotonic()
    origin_guard.configure_guard(
        server, server.server_address[1], token or origin_guard.new_session_token()
    )
    return server
