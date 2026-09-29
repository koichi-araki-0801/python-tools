# サーバが先に閉じない（クライアントに先に閉じさせる）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** PDF のアップロード直後に、同じ接続元ポートからの次の接続が Windows に無視されて 1 秒で失敗する不具合（画面が白いまま・操作が失敗する）を、サーバが応答後に自分から閉じず、クライアントが閉じるのを待ってから閉じることで無くす。

**Architecture:** pdf-to-svg（`pdf-to-svg/src/web/server.py`）と graph-editor（`graph-editor/app.py`）の `BoundedThreadingHTTPServer` に `shutdown_request` を定義し、応答を送った後はクライアントの FIN を**接続単位の期限** `CLIENT_CLOSE_WAIT`（2 秒）まで待ってから閉じる。TIME_WAIT はクライアント側に残るので、Windows がそのポートを同じ宛先へ使い直さなくなる。同時接続の上限を超えた接続を切る経路（accept スレッド上）は待たずに即座に閉じたままにする。HTTP/1.0 のままで、通信の中身は変えない。

**Tech Stack:** Python 3.13（`http.server` / `socketserver`）、pytest、Playwright（Edge）。

**Spec:** 本計画の「背景」節（2026-09-29 のセッションで実測により確定した事実）。

## 背景

- 原因（実測で確定）:
  1. `POST /upload`（約 724 KB）でクライアントが大量に送ると、その接続のシーケンス番号が大きく進む。
  2. サーバ（HTTP/1.0）が応答後に先に閉じるので、サーバ側に TIME_WAIT が残る。
  3. Edge は空いているいちばん小さい番号の接続元ポートを使う（止まった接続の接続元ポートは 49668〜49675）ので、解放されたばかりのポートを 1 秒以内に同じサーバへ使い直す。
  4. 新しい SYN のシーケンス番号が TIME_WAIT の接続より小さいと Windows が無視し、Edge は約 1 秒で `ERR_CONNECTION_TIMED_OUT`（os_error 10060）になる（同梱 Chromium は 21 秒）。
- 証拠: TCP 接続表を 50 ms ごとに監視し、止まった接続 7 本すべてで同じ 4 タプルのサーバ側 TIME_WAIT を確認。直前の接続を追えた 2 本は 0.7〜0.9 秒前の `POST /upload`。最小再現（同じポートで明示 bind して再接続）: 前の接続で 20 KB 送ると 10 回中 1〜3 回、200 KB で 4〜9 回失敗。600 B では 0 回。
- 比較（Edge、負荷あり、計 28 回ずつ）: 現状 E2E 失敗 3・止まった接続 7／クライアントに先に閉じさせる 0・0／HTTP/1.1 keep-alive 0・0。所要時間は変わらず。ユーザーは「クライアントに先に閉じさせる」案を承認済み。
- keep-alive を採らない理由: 無通信 10 秒でサーバが閉じる経路が残る（同じ仕組みが頻度を下げて残る）うえ、生存確認 10 秒との衝突、413 の `Connection: close` 欠落、`100 Continue` の順序、本文付き GET のデシンクの手直しが要る（Fable の調査）。
- RST で閉じる案（`SO_LINGER` 0）を採らない理由: 実験で 20 KB の応答が 20 回中 18〜20 回失われた（送信バッファごと捨てられる）。
- 訂正が要る既存の記述: `303dc86`（listen の待ち行列）で設計正典 2 か所と `pdf-to-svg/test/test_resource_limits.py` の docstring に「E2E で実測」と書いたが、E2E の失敗の原因は待ち行列ではなかった（待ち行列の修正そのものは、accept が止まったときに 6 本目が拒否される問題を防ぐので残す）。コミットメッセージは書き換えない（ユーザー決定）。

## Global Constraints

- `CLIENT_CLOSE_WAIT = 2.0`（秒）。期限は**接続単位の絶対期限**で、recv ごとに張り直さない（少しずつ送り続ける相手に延長されない。`_linger_close` / `MAX_REQUEST_SECONDS` と同じ規約）。
- 待っている間に受け取ったデータは読み捨てる。期限が来たら（またはエラーなら）そのまま閉じる。
- 上限超過で切る経路（`process_request` の `acquire` 失敗）は accept スレッドで走るので**待たない**（基底の `shutdown_request` で即座に閉じる）。
- pdf-to-svg と graph-editor は同じ実装にする（`test_parallel_impl_drift.py` で `shutdown_request` のソースと `CLIENT_CLOSE_WAIT` の一致を固定）。
- Python は `py -3.13`。pytest はディレクトリ単位で個別に実行する。E2E は並走させない。
- コミットメッセージに Co-Authored-By / Claude-Session を付けない。`git add` はファイルを明示する。
- この PC はメモリ 8 GB。負荷ありの E2E はスクラッチの `compare_batch.py` で 10 回ずつ流す。

## Review Focus

1. クライアントが応答後も閉じない（非ブラウザ）→ 2 秒で閉じ、枠が返る。`test_server_closes_after_the_wait_limit_when_the_client_stays` で固定（Task 1）。
2. クライアントが少しずつ送り続ける → 期限は延びず 2 秒で閉じる。`test_client_close_wait_is_a_total_deadline_not_per_recv` で固定（Task 1）。
3. 上限超過の接続 → accept スレッドで待たず即座に切る（既存の `test_connection_cap_accepts_exactly_the_cap_and_refuses_the_next` がそのまま通ること）。
4. 403 などの拒否（`_linger_close` 経由）→ 既存の拒否系テストが通ること（`test_origin_guard.py`、`test_resource_limits.py`）。
5. 大きな要求の直後に同じ接続元ポートで接続し直す → 無視されない（同じポートが使えないか、使えてもつながる）。`test_reconnect_from_the_same_port_after_a_large_request_is_not_ignored` で固定（Task 1）。

---

### Task 1: pdf-to-svg のサーバをクライアントに先に閉じさせる

**Files:**
- Modify: `pdf-to-svg/src/web/server.py`（定数 `CLIENT_CLOSE_WAIT`、`BoundedThreadingHTTPServer.process_request` の拒否経路、`shutdown_request` の追加）
- Test: `pdf-to-svg/test/test_resource_limits.py`（末尾に 4 本追加、772 行付近の docstring を訂正）

**Interfaces:**
- Produces: `server.CLIENT_CLOSE_WAIT: float = 2.0`、`BoundedThreadingHTTPServer.shutdown_request(self, request) -> None`（Task 2 がこのソースを graph-editor へ複製し、Task 3 の drift テストが一致を見る）。

- [ ] **Step 1: テストを書く**

`pdf-to-svg/test/test_resource_limits.py` の末尾に追加する（既存の `_serve` / `_wait_until` / `session` を使う）:

```python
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


def test_server_lets_the_client_close_first(session):
    """応答を送った後、サーバは自分から閉じずにクライアントが閉じるのを待つ。

    サーバが先に閉じるとサーバ側に TIME_WAIT が残り、Edge が同じ接続元ポートを直後に
    使い直したとき (大きなアップロードの直後) に Windows が SYN を無視して 1 秒で失敗する。
    """
    server = _serve(session, "close-order-token")
    port = server.server_address[1]
    try:
        sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        assert _get_root(sock, port).startswith(b"HTTP/1.0 200")
        sock.settimeout(0.5)
        with pytest.raises(TimeoutError):
            sock.recv(1)  # サーバはまだ閉じていない
        sock.close()
        _wait_until(lambda: server.available_slots == server_mod.MAX_CONNECTIONS,
                    "クライアントが閉じた後に枠が返っていない")
    finally:
        server.shutdown()
        server.server_close()


def test_server_closes_after_the_wait_limit_when_the_client_stays(monkeypatch, session):
    """クライアントが閉じなければ、`CLIENT_CLOSE_WAIT` で閉じて枠を返す。"""
    monkeypatch.setattr(server_mod, "CLIENT_CLOSE_WAIT", 0.3)
    server = _serve(session, "close-wait-token")
    port = server.server_address[1]
    try:
        sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        _get_root(sock, port)
        sock.settimeout(5)
        started = time.monotonic()
        assert sock.recv(1) == b""
        assert time.monotonic() - started < 3
        sock.close()
        _wait_until(lambda: server.available_slots == server_mod.MAX_CONNECTIONS,
                    "期限で閉じた後に枠が返っていない")
    finally:
        server.shutdown()
        server.server_close()


def test_client_close_wait_is_a_total_deadline_not_per_recv(monkeypatch, session):
    """待つ期限は接続単位。少しずつ送り続けても延びない (recv ごとに張り直すと握られる)。"""
    monkeypatch.setattr(server_mod, "CLIENT_CLOSE_WAIT", 0.5)
    server = _serve(session, "close-drip-token")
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


def test_reconnect_from_the_same_port_after_a_large_request_is_not_ignored(session):
    """大きな要求の直後に同じ接続元ポートで接続し直しても、SYN が無視されない。

    サーバが先に閉じると (P, X) の TIME_WAIT がサーバ側に残り、前の接続でクライアントが大量に
    送っているとシーケンス番号の比較で新しい SYN が無視される (Windows で実測。E2E の
    `ERR_CONNECTION_TIMED_OUT` の原因)。クライアントが先に閉じれば TIME_WAIT はクライアント
    側に残り、同じ 4 タプルは作れない (Windows では bind は通り、connect が WinError 10048 で
    即座に断られる。Linux では bind が EADDRINUSE で断られる)。どちらでも「無視されて待たされる」
    ことは無い。
    """
    server = _serve(session, "reuse-token")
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
            finally:
                again.close()
    finally:
        server.shutdown()
        server.server_close()
```

同じファイルの `test_listen_backlog_holds_a_full_burst_while_accept_is_behind` の docstring の「(画面が白いまま。E2E で実測)」を「(画面が白いまま)」に直す（E2E の失敗の原因は待ち行列ではなかった）。

- [ ] **Step 2: テストが失敗することを確かめる**

Run: `py -3.13 -m pytest pdf-to-svg/test/test_resource_limits.py -q -k "client_close or lets_the_client or wait_limit or same_port"`
Expected: `test_server_lets_the_client_close_first` と `test_server_closes_after_the_wait_limit_when_the_client_stays` が FAIL（`CLIENT_CLOSE_WAIT` が無い／サーバが即座に閉じる）。`test_client_close_wait_is_a_total_deadline_not_per_recv` も `CLIENT_CLOSE_WAIT` が無いので FAIL。`test_reconnect_from_the_same_port_after_a_large_request_is_not_ignored` は Windows では `TimeoutError` で FAIL するはず（確率的。5 回中 1 回でも無視されれば落ちる。通ってしまった場合は台帳に記録して先へ進む）。

- [ ] **Step 3: 実装する**

`pdf-to-svg/src/web/server.py` の `MAX_CONNECTIONS = 32` の定義の直後に追加:

```python

# 応答を送った後、クライアントが接続を閉じるのを待つ上限 (秒、接続単位の絶対期限)。
# サーバが先に閉じるとサーバ側に TIME_WAIT が残り、Edge が同じ接続元ポートを直後に使い直した
# とき (大きなアップロードの直後) に Windows がその SYN を無視して 1 秒で失敗する (2026-09-29
# 実測。画面が白いまま・操作が失敗する)。クライアントに先に閉じさせれば TIME_WAIT は
# クライアント側に残り、そのポートは同じ宛先へ使い直されない。Edge は HTTP/1.0 の応答を
# 読み終えると即座に閉じるので、正常系で待つのは数ミリ秒。
CLIENT_CLOSE_WAIT = 2.0
```

`BoundedThreadingHTTPServer.process_request` の拒否経路:

```python
        if not self._slots.acquire(blocking=False):
            # accept スレッド上なので待たない (`shutdown_request` はクライアントを待つ)。
            super().shutdown_request(request)
            return
```

`process_request_thread` の直後に追加:

```python
    def shutdown_request(self, request):
        """接続の後始末。**クライアントが先に閉じるのを待ってから**閉じる (`CLIENT_CLOSE_WAIT`)。

        期限は接続単位の絶対期限で、recv ごとに張り直さない (少しずつ送り続ける相手に
        延ばされない。`_linger_close` と同じ規約)。待っている間に届いたデータは読み捨てる。
        RST で閉じる (`SO_LINGER` 0) 形は採らない: 送信バッファの応答ごと捨てられる。
        """
        deadline = time.monotonic() + CLIENT_CLOSE_WAIT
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
```

- [ ] **Step 4: テストを通す**

Run: `py -3.13 -m pytest pdf-to-svg/test/test_resource_limits.py -q`
Expected: 全 PASS。続けて `py -3.13 -m pytest pdf-to-svg -q` も全 PASS（無言接続のテストなどは閉じるまでが最大 2 秒延びるが、上限内に収まる）。

- [ ] **Step 5: コミットしない**（Task 2 と合わせて 1 コミットにする。2 つのサーバがずれた状態を push しないため）

---

### Task 2: graph-editor のサーバに同じ変更を入れ、ずれの検査に足す

**Files:**
- Modify: `graph-editor/app.py`（`MAX_CONNECTIONS = 32` の直後に `CLIENT_CLOSE_WAIT`、`BoundedThreadingHTTPServer.process_request` の拒否経路、`shutdown_request`）
- Test: `graph-editor/test/test_resource_limits.py`（Task 1 の 4 本を graph-editor 流に移植）、`pdf-to-svg/test/test_parallel_impl_drift.py` と `graph-editor/test/test_parallel_impl_drift.py`（`test_connection_resource_limits_match` に 2 行）

**Interfaces:**
- Consumes: Task 1 の `CLIENT_CLOSE_WAIT` と `shutdown_request` のソース（同一にする）。

- [ ] **Step 1: テストを書く**

`graph-editor/test/test_resource_limits.py` の末尾に、Task 1 の `_read_response` / `_get_root` と 4 本のテストを追加する。違いは次だけ:
- サーバの起動は `server = _serve()`（graph-editor の `_serve(**kwargs)`）。
- モジュールは `app`（`monkeypatch.setattr(app, "CLIENT_CLOSE_WAIT", 0.3)`、`app.MAX_CONNECTIONS`）。
- `session` フィクスチャと token 引数は無い。
- `GET /` が 200 を返すか確かめ、返らなければ graph-editor で認証なしに 200 を返す静的パスへ差し替える（`app.py` の `do_GET` を読んで決める）。

2 つの `test_parallel_impl_drift.py` の `test_connection_resource_limits_match` の末尾に追加する（pdf-to-svg 側の変数名は `server` / `other`、graph-editor 側は各ファイルの命名に合わせる）:

```python
    # 応答後にクライアントの FIN を待つ期限と実装。片側だけ先に閉じる形へ戻ると、その側だけ
    # 大きな要求の直後に SYN が無視される (2026-09-29 実測) 退行が黙って成立する。
    assert server.CLIENT_CLOSE_WAIT == other.CLIENT_CLOSE_WAIT
    assert inspect.getsource(server.BoundedThreadingHTTPServer.shutdown_request) == inspect.getsource(
        other.BoundedThreadingHTTPServer.shutdown_request
    )
```

- [ ] **Step 2: 失敗を確かめる**

Run: `py -3.13 -m pytest graph-editor/test/test_resource_limits.py -q` と `py -3.13 -m pytest pdf-to-svg/test/test_parallel_impl_drift.py -q`
Expected: graph-editor の新規テストが FAIL、drift が `AttributeError`（graph-editor に `CLIENT_CLOSE_WAIT` が無い）で FAIL。

- [ ] **Step 3: 実装する**

`graph-editor/app.py` に Task 1 Step 3 と同じ定数・拒否経路・`shutdown_request` を入れる（docstring とコメントも一字一句同じにする。drift テストがソースを比べる）。

- [ ] **Step 4: 通す**

Run: `py -3.13 -m pytest graph-editor -q` と `py -3.13 -m pytest pdf-to-svg -q`
Expected: 全 PASS。

- [ ] **Step 5: 負荷ありの E2E で確かめる（コミット前）**

Run: スクラッチの `compare_batch.py baseline 10` を 2 回（`TMP_MODE` は使わない。本体に入った実装を測る）。
Expected: 20 回で E2E の失敗 0・止まった接続 0。1 本でも出たら原因を調べてから進む。

- [ ] **Step 6: コミット**

```bash
git add pdf-to-svg/src/web/server.py pdf-to-svg/test/test_resource_limits.py pdf-to-svg/test/test_parallel_impl_drift.py graph-editor/app.py graph-editor/test/test_resource_limits.py graph-editor/test/test_parallel_impl_drift.py
git commit -m "fix(pdf-to-svg,graph-editor): 応答後にサーバから閉じずクライアントが閉じるのを待ち、大きなアップロード直後に同じ接続元ポートの SYN が無視されて 1 秒で失敗する不具合を直す"
```

コミットメッセージの本文に、原因（実測の要点）と、`303dc86` で E2E の原因としたのは誤りだったことを 1 行で書く。

---

### Task 3: 設計正典・要約・仕様一覧を更新し、HTML を作り直す

**Files:**
- Modify: `docs/pdf-to-svg/src/設計正典.md`（「接続の資源上限」の段落 248〜260 行付近、「却下済み設計」節）
- Modify: `docs/graph-editor/src/設計正典.md`（「接続の資源上限」の段落 141〜150 行付近、「却下済み / してはならないこと」節）
- Modify: `.claude/rules/design-canon-summary.md`（両プロジェクトの却下済み設計の列挙に 1 項目ずつ）
- Modify: `docs/pdf-to-svg/src/PdfToSvg_仕様一覧.md`（テスト仕様に 1 行）、`docs/graph-editor/src/LabelEditor_仕様一覧.md`（テスト仕様に 1 行）
- 再生成: `docs/pdf-to-svg/pdf-to-svg_設計.html`、`docs/graph-editor/graph-editor_設計.html`

- [ ] **Step 1: 正典の段落を直す**

両方の正典で、`303dc86` で足した待ち行列の文の「（2026-09-29 に E2E で実測）」を削り、その直後に次を足す:

```markdown
  **応答後はサーバから閉じず、クライアントが閉じるのを待つ**（`CLIENT_CLOSE_WAIT` = 2 秒、接続単位の
  絶対期限。`BoundedThreadingHTTPServer.shutdown_request`）。サーバが先に閉じるとサーバ側に TIME_WAIT が
  残り、Edge が空いているいちばん小さい接続元ポートを同じ宛先へ直後に使い直したとき、前の接続で大量に
  送っていた（PDF のアップロード）と Windows が新しい SYN を無視し、1 秒で `ERR_CONNECTION_TIMED_OUT` に
  なる（2026-09-29 に TCP 接続表の監視で確定。画面が白いまま・操作が失敗する）。上限超過で切る経路は
  accept スレッド上なので待たない。HTTP/1.1 keep-alive にしない理由: 無通信で閉じる経路が残るうえ、
  生存確認の周期との衝突や 413・`100 Continue` の扱いに手直しが要る。
```

- [ ] **Step 2: 却下済み設計に 1 項目足す**

pdf-to-svg の「却下済み設計（再提案しないこと）」の末尾と、graph-editor の「却下済み / してはならないこと」の末尾に:

```markdown
- **RST で閉じる（`SO_LINGER` 0）で TIME_WAIT を避ける**: 送信バッファに残った応答ごと捨てられ、
  20 KB の応答が 20 回中 18〜20 回失われた（2026-09-29 実測）。TIME_WAIT はクライアントに先に
  閉じさせて向こう側へ移す（`CLIENT_CLOSE_WAIT`）。
```

- [ ] **Step 3: 要約を同期する**

`.claude/rules/design-canon-summary.md` の graph-editor の列挙に `5. RST で閉じる（SO_LINGER 0）で TIME_WAIT を避けない`、pdf-to-svg の列挙に `7. RST で閉じる（SO_LINGER 0）で TIME_WAIT を避けない` を足す。

Run: `py -3.13 scripts/check_canon_summary.py --update` の後に `py -3.13 scripts/check_canon_summary.py`
Expected: 後者が OK 4 件で exit 0。

- [ ] **Step 4: 仕様一覧にテストの行を足す**

pdf-to-svg（No 47）と graph-editor（No 8）に 1 行ずつ。内容:「応答後にサーバから閉じずクライアントの FIN を待つ（期限は接続単位で 2 秒、少しずつ送っても延びない）、閉じない相手は期限で閉じて枠を返す、大きな要求の直後に同じ接続元ポートで接続し直しても無視されない（`test_resource_limits.py`）｜アップロード直後の要求が 1 秒で失敗しない｜未」。

- [ ] **Step 5: HTML を作り直して検査する**

Run: `py -3.13 docs/_build/build_all.py`。日付だけ変わった HTML（手引き 2 枚）は `git checkout --` で戻す。続けて `py -3.13 scripts/check_comments.py`、`py -3.13 -m pytest docs/_build -q`。
Expected: エラーなし、全 PASS。

- [ ] **Step 6: コミット**

```bash
git add docs/pdf-to-svg/src/設計正典.md docs/graph-editor/src/設計正典.md docs/pdf-to-svg/src/PdfToSvg_仕様一覧.md docs/graph-editor/src/LabelEditor_仕様一覧.md docs/pdf-to-svg/pdf-to-svg_設計.html docs/graph-editor/graph-editor_設計.html
git commit -m "docs(pdf-to-svg,graph-editor): クライアントに先に閉じさせる理由と RST 閉鎖の却下を正典へ記録し、待ち行列を E2E の原因とした誤りを直す"
```
