"""並行実装の drift 検出 — pdftosvg `src/web/` + `src/app.py` ⇔ graph-editor `app.py`。

2 つのローカル HTTP サーバは同一仕様の並行実装で、両プロジェクトの設計正典に「片方を変えたら
必ず両方」と書いてある。それでも**片側だけの変更は実際に起きた**: 接続の資源上限
(`_REQUEST_TIMEOUT` / `_MAX_CONNECTIONS` / linger 期限) は pdftosvg にだけ入り、Edge の
verbose ログ既定 OFF は graph-editor にだけ入った。申し送りではなく機械で落とすのが本ファイル
の役目である。

主張の形は**「同じ名前の定数が両方にあり、値が一致する」**。片方を変えれば必ず落ちるので、
「揃え忘れ」ではなく「揃えるか、揃えない理由を書いてこの表を直すか」の二択になる。
**新しい共有の決めごとを足したら、この表にも足すこと。**

この検査は pdftosvg 側にだけ置く。graph-editor の開発用 venv は PyMuPDF を持たないので、
graph-editor 側から pdftosvg の `src` を読み込めない。片側だけの検査でも「変えた側で落ちない」
ことにならないよう、ここで読む graph-editor のファイルを `GRAPH_EDITOR_FILES_READ` に並べ、
pre-push と CI の判定表 (`scripts/lib/dev_projects.py`) が、それらを変えたら pdftosvg も検査する。
読むファイルを増やしたら、この定数と判定表の両方に足すこと。

graph-editor は実行時依存ゼロ (標準ライブラリのみ) なので、相手側の読み込みに追加の依存は
要らない (同梱資産の読み込みは `main()`/初回 GET の遅延読込で、import に副作用は無い)。
"""

from __future__ import annotations

import importlib.util
import inspect
import re
import sys
from pathlib import Path

import pytest
from web import origin_guard, server

_REPO_ROOT = Path(__file__).resolve().parents[2]
GRAPH_EDITOR_DIR = _REPO_ROOT / "graph-editor"
PDF_TO_SVG_DIR = Path(__file__).resolve().parents[1]

# この検査が読む graph-editor のファイル (リポジトリ直下からの相対)。判定表と照合する。
GRAPH_EDITOR_FILES_READ: tuple[str, ...] = (
    "graph-editor/app.py",
    "graph-editor/resources/web/js/utils.js",
    "graph-editor/resources/web/js/ping-worker.js",
)
_GE_APP, _GE_UTILS_JS, _GE_PING_JS = (
    _REPO_ROOT / rel for rel in GRAPH_EDITOR_FILES_READ
)

# graph-editor 側の `app.py` を読み込むときの別名。こちらにも `src/app.py` があり、素の
# `app` で読むと**どちらか一方が他方を上書きする**ため、必ず別名で読む。
_ALIAS = "labeleditor_app"


def _graph_editor_app():
    """graph-editor の `app.py` を別名で読み込む。同居していない配布形態では skip する。

    `sys.path` への追加は読み込みの間だけに限る (居座らせると以降の `import` が相手側を拾う)。
    """
    if _ALIAS in sys.modules:
        return sys.modules[_ALIAS]
    path = _GE_APP
    if not path.exists():
        pytest.skip("graph-editor のソースが同居していない")
    sys.path.insert(0, str(GRAPH_EDITOR_DIR))
    try:
        spec = importlib.util.spec_from_file_location(_ALIAS, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[_ALIAS] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(_ALIAS, None)  # 半端な module を残さない
            raise
        return module
    finally:
        sys.path.remove(str(GRAPH_EDITOR_DIR))


def _js_escape_map(js_path: Path, func_name: str) -> dict:
    """`func_name` 関数の本体から HTML エスケープの置換表 (1 文字 → 置換後文字列) を抽出する。

    JS を実行せずソーステキストを読むだけなので、`function` 宣言と内側のアロー関数呼び出しの
    どちらでも (= 体裁が両側で違っても) 実際に使われる置換ペアだけを比較できる。波括弧の対応を
    数えて関数本体を切り出し、その中の `"x": "y"` 形の対だけを拾う。
    """
    text = js_path.read_text(encoding="utf-8")
    start = text.index(f"function {func_name}(")
    body_start = text.index("{", start)
    depth = 0
    body_end = None
    for i in range(body_start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                body_end = i
                break
    assert body_end is not None, f"{func_name} の閉じ括弧が見つからない"
    body = text[body_start:body_end]
    pairs = re.findall(r"""(["'])(.)\1\s*:\s*(["'])((?:\\.|[^"'\\])*)\3""", body)
    return {key: value for _q1, key, _q2, value in pairs}


# ── HTML エスケープ (JS 並行実装) ──


def test_html_escape_map_matches():
    """pdftosvg `dom.js` の `esc` と graph-editor `utils.js` の `escapeHtml` が
    同じ置換表を持つこと。

    `'` の抜けは (属性が二重引用符で書かれる限り) 表示上の破綻を起こさないが、片方だけ
    抜けたまま気付かれない形こそが並行実装の drift そのものなので、逐語比較で機械的に塞ぐ。
    """
    if not GRAPH_EDITOR_DIR.exists():
        pytest.skip("graph-editor のソースが同居していない")
    pdf_map = _js_escape_map(PDF_TO_SVG_DIR / "resources" / "web" / "dom.js", "esc")
    ge_map = _js_escape_map(_GE_UTILS_JS, "escapeHtml")
    assert pdf_map == ge_map
    assert pdf_map == {
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "'": "&#39;",
    }


# ── 認可・防御ヘッダ ──


def test_security_headers_and_token_transport_match():
    """防御ヘッダとセッショントークンの運び方が**逐語で一致**すること。

    `_SECURITY_HEADERS` は 1 応答でも欠ければ frame 化の足がかりになる性質のもので、
    片側だけ緩めると「片方のアプリだけ守られていない」状態が黙って成立する。"""
    other = _graph_editor_app()
    assert origin_guard._SECURITY_HEADERS == other._SECURITY_HEADERS
    assert origin_guard._TOKEN_HEADER == other._TOKEN_HEADER
    assert origin_guard._TOKEN_QUERY == other._TOKEN_QUERY


def test_security_headers_are_attached_at_end_headers_on_both_sides():
    """付与の**やり方**まで一致すること (値の一致だけでは足りない)。

    値が同じでも「どこで載せるか」が違えば、片側だけ抜ける応答が生まれる。実際、両側とも
    自分で書いた送信経路 (`_send` / `_reject`) からの明示呼び出しだった頃は、基底クラスが
    直接返す応答 (`HEAD` → 501、長すぎるリクエスト行 → 414、その他 `send_error()`) に
    ヘッダが載っていなかった。**両側に同じ穴があったので値の照合では検出できない** —
    このテストはその形の drift を狙う。

    主張は「`end_headers()` を override して 1 応答 1 回だけ載せる」形であること。
    """
    other = _graph_editor_app()
    # クラス名は両側で揃っていない(pdftosvg=`GuardedHTTPRequestHandler` /
    # graph-editor=`_GuardedHandler`)。揃えるべきは名前ではなく**付与のやり方**なので、
    # それぞれの基底ハンドラを名指しで取る。
    for mod, handler in (
        (origin_guard, origin_guard.GuardedHTTPRequestHandler),
        (other, other._GuardedHandler),
    ):
        # 基底のままではない = override している。
        assert "end_headers" in vars(handler), mod.__name__
        # 二重付与ガードのために応答の開始点も押さえている。
        assert "send_response_only" in vars(handler), mod.__name__


def test_session_token_is_minted_and_compared_the_same_way():
    """セッショントークンの**作り方と突き合わせ方**が一致すること。

    値ではなく手段の一致を見る。片側だけ `secrets.token_urlsafe(16)` へ縮めたり、
    `hmac.compare_digest` を素の `==` へ戻したりしても、`_TOKEN_HEADER` / `_TOKEN_QUERY` の
    照合(運び方の検査)は通ってしまう。前者は総当たりの現実味を、後者は一致した接頭辞の
    長さに比例する所要時間のオラクルを、片側にだけ作る。
    """
    other = _graph_editor_app()
    for mint in (origin_guard.new_session_token, other._new_session_token):
        assert "secrets.token_urlsafe(32)" in inspect.getsource(mint)
        # 32 バイトの URL 安全表現は 43 文字。桁数でも実物を押さえる。
        assert len(mint()) >= 43
    for reason in (
        origin_guard.GuardedHTTPRequestHandler._token_reason,
        other._GuardedHandler._token_reason,
    ):
        assert "hmac.compare_digest" in inspect.getsource(reason)


def test_guard_decision_table_matches():
    """判定表 (許可 Content-Type・Origin 不要メソッド) とログ・読み捨ての上限が一致すること。"""
    other = _graph_editor_app()
    assert (
        origin_guard._ALLOWED_REQUEST_CONTENT_TYPES
        == other._ALLOWED_REQUEST_CONTENT_TYPES
    )
    assert origin_guard._SAFE_METHODS == other._SAFE_METHODS
    assert origin_guard._REJECT_LOG_LIMIT == other._REJECT_LOG_LIMIT
    assert origin_guard._DRAIN_LIMIT == other._DRAIN_LIMIT


# ── 接続の資源上限 ──


def test_connection_resource_limits_match():
    """接続の資源上限が一致すること (今回の drift の本体)。

    - `_REQUEST_TIMEOUT`: 無言の接続はガードに届かないので、ハンドラ側の期限だけが閉じられる。
    - `_MAX_CONNECTIONS`: `ThreadingHTTPServer` は接続ごとに無制限にスレッドを起こす。
    - `_LINGER_TIMEOUT`: 拒否後の読み捨ての期限。**接続単位**で持つこと自体が仕様の一部で、
      per-recv に戻すと少しずつ送り続ける相手にスレッドを握られる (値の一致だけでは
      その退行を捕まえられないので、挙動は `test_server.py` が持つ)。
    """
    other = _graph_editor_app()
    assert server._REQUEST_TIMEOUT == other._REQUEST_TIMEOUT
    assert server._MAX_CONNECTIONS == other._MAX_CONNECTIONS
    assert origin_guard._LINGER_TIMEOUT == other._LINGER_TIMEOUT
    # 要求単位の絶対期限。per-recv タイムアウトを接続 (要求) 単位へ引き上げた本体で、
    # 片側だけ緩めると「ドリップに弱いのは片方だけ」の drift が黙って成立する。
    assert origin_guard._MAX_REQUEST_SECONDS == other._MAX_REQUEST_SECONDS
    # 定数を宣言しただけで配線し忘れる形 (`timeout` 未設定) をここで落とす。
    assert server._Handler.timeout == other._Handler.timeout == server._REQUEST_TIMEOUT
    # 枠の残数を読む観測窓 (`available_slots`)。片側だけに足すと、そちらのテストしか
    # 「accept 済みの本数」を待ち合わせられず、もう片方は固定 sleep へ戻るしかなくなる
    # (= 上限が過小へ退行しても片側だけが黙って通る)。実装ごと一致させる。
    ours = server._BoundedThreadingHTTPServer.available_slots
    theirs = other._BoundedThreadingHTTPServer.available_slots
    assert isinstance(ours, property) and isinstance(theirs, property)
    assert inspect.getsource(ours.fget) == inspect.getsource(theirs.fget)
    # 応答後にクライアントの FIN を待つ期限と実装。片側だけ先に閉じる形へ戻ると、その側だけ
    # 大きな要求の直後に SYN が無視される (2026-09-29 実測) 退行が黙って成立する。
    assert server._CLIENT_CLOSE_WAIT == other._CLIENT_CLOSE_WAIT
    assert inspect.getsource(
        server._BoundedThreadingHTTPServer.shutdown_request
    ) == inspect.getsource(other._BoundedThreadingHTTPServer.shutdown_request)
    # 上限超過・スレッド起動失敗で閉じる経路は accept スレッド上なので待たない (待つと accept
    # ループが止まる)。片側だけ `self.shutdown_request` へ戻る退行をここで落とす。
    assert inspect.getsource(
        server._BoundedThreadingHTTPServer.process_request
    ) == inspect.getsource(other._BoundedThreadingHTTPServer.process_request)


# ── 終了 ──


def _ping_interval(path: Path) -> float:
    """生存の知らせの間隔 (秒)。"""
    found = re.search(r"PING_INTERVAL_MS = (\d+);", path.read_text(encoding="utf-8"))
    return int(found.group(1)) / 1000


def test_shutdown_rules_match():
    """終了の合図の待ち方と見張りが一致し、待つ長さが知らせの間隔より長いこと。

    再読み込みでは、終了の合図と新しい画面の知らせの届く順が入れ替わりうる。待つ間に次の
    知らせが必ず届く長さにしておかないと、開いている画面の下でサーバが終わる。
    """
    import app as ours

    other = _graph_editor_app()
    for name, mine in (("_request_quit", server), ("_idle_watchdog", ours)):
        assert inspect.getsource(getattr(mine, name)) == inspect.getsource(
            getattr(other, name)
        )
    assert ours._IDLE_TIMEOUT == other._IDLE_TIMEOUT
    assert server._QUIT_GRACE == other._QUIT_GRACE
    interval = _ping_interval(_REPO_ROOT / "pdftosvg/resources/web/ping-worker.js")
    assert interval == _ping_interval(_GE_PING_JS) < server._QUIT_GRACE


# ── Edge の起動引数 ──


def test_edge_launch_args_match_and_carry_no_logging_flags_by_default():
    """Edge 起動引数が一致し、**既定では logging 系フラグが 1 つも載らない**こと。

    verbose ログは `--app=` の URL (= セッショントークン) を書き込みうるうえ、既定プロファイル
    で開く設計上その記録は利用者の Edge セッション全体に及ぶ。既定 OFF が片側だけになると、
    その片側だけがトークンをディスクへ落とす可能性を抱え続ける。
    `--user-data-dir` / `--disable-gpu` は付けない (両正典の却下集)。どちらのプロジェクトでも
    どの経路でも付かないことを併せて固定する。
    """
    import app as ours

    other = _graph_editor_app()
    url = "http://127.0.0.1:5180/?token=SECRET-TOKEN"

    mine, theirs = (
        ours._edge_launch_args("msedge.exe", url),
        other._edge_launch_args("msedge.exe", url),
    )
    assert mine == theirs
    for flag in (
        "--enable-logging",
        "--log-file",
        "--v=",
        "--user-data-dir",
        "--disable-gpu",
    ):
        assert flag not in " ".join(mine)

    # opt-in 時に足す 3 フラグの並びも揃える (片側だけ `--v=2` 等になると診断の量が食い違う)。
    opted_in = ours._edge_launch_args("msedge.exe", url, "L.log")
    assert opted_in == other._edge_launch_args("msedge.exe", url, "L.log")
    assert opted_in[-3:] == ["--enable-logging", "--log-file=L.log", "--v=1"]

    # ログの保持上限・ファイル名・環境変数の読み方も同一 (環境変数**名**だけがプロジェクト固有)。
    assert ours._EDGE_LOG_MAX_BYTES == other._EDGE_LOG_MAX_BYTES
    assert ours._EDGE_LOG_NAME == other._EDGE_LOG_NAME
    # 有効判定の許可集合 (真値リテラル)。片側だけ広げると、片方の配布物だけ未知の綴りで
    # 診断ログ (= トークン漏えい面) が開いてしまう。
    assert ours._TRUTHY_ENV_VALUES == other._TRUTHY_ENV_VALUES
    assert ours._EDGE_LOG_ENV != other._EDGE_LOG_ENV


# ── 可変状態の置き場 ──


def test_mutable_state_stays_out_of_the_program_directory(monkeypatch, tmp_path):
    """可変状態の置き場の決定が両実装で揃っていること。

    exe を共有フォルダ・ネットワークドライブへ置く配布で可変状態 (診断ログ等) を exe 隣へ
    書くと、複数人の同時起動が `startup.log` を共同追記して記録が混ざるうえ、プログラム
    フォルダの書き込み可能要件が DLL 差し替え (CWE-427) の温床になる。両実装とも frozen 時は
    ユーザー専用領域 (`%LOCALAPPDATA%/<App>/data`) を最優先し、書けない端末だけ exe 隣へ
    落とす。graph-editor に可搬インストール継続マーカー (pdftosvg の `dictionary.json`
    判定) が無いのは、失って困る利用者データを持たない (診断ログのみ) ための**意図した差分**。
    """
    import config

    other = _graph_editor_app()
    local = tmp_path / "LocalAppData"
    exe_dir = tmp_path / "exe"
    exe_dir.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.delenv("APPDATA", raising=False)
    monkeypatch.delenv(config._ENV_DATA_DIR, raising=False)
    monkeypatch.delenv(other._DATA_DIR_ENV, raising=False)

    monkeypatch.setattr(config, "is_frozen", lambda: True)
    monkeypatch.setattr(config, "_app_base_dir", lambda: exe_dir)
    assert config._resolve_data_dir() == local / "PdfToSvg" / "data"

    monkeypatch.setattr(other, "_is_frozen", lambda: True)
    monkeypatch.setattr(other, "_app_base_dir", lambda: str(exe_dir))
    assert Path(other._data_dir()) == local / "LabelEditor" / "data"

    # 明示指定の環境変数は**名前だけ**がプロジェクト固有 (Edge ログ env と同じ運用)。
    assert config._ENV_DATA_DIR != other._DATA_DIR_ENV
    # どちらも exe 隣には何も作っていない (ユーザー領域が使える限り触らない)。
    assert not (exe_dir / "data").exists()
