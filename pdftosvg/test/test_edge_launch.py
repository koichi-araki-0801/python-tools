"""Edge の起動引数と診断ログの扱い (`app.py` の「Edge の verbose 診断ログ」節) を固定する。

主張は 3 つ:

1. **既定では verbose ログを出さない**。既定プロファイルで開く設計 (VDI クラッシュ対策) の
   ため、`--enable-logging --v=1` は「このアプリの窓」ではなく利用者の Edge セッション全体の
   診断を、アプリ終了後も書き続ける。それが配布フォルダの隣に溜まると (`config.data_dir` は
   可搬運用・`%LOCALAPPDATA%` 不在で exe 隣へ落ちる)、回覧のたびに他人の閲覧履歴由来の記録
   ごと配ることになる (CWE-532)。同時に、`--app=` の URL に載せたセッショントークンがログへ
   写る懸念も、ログを出さないことで検証に頼らず閉じる。
2. **opt-in 時の出力先は配布物の隣ではなくユーザー専用領域**で、起動ごとに作り直す
   (= ローテーション) うえ、終了時に上限で切り詰める。
3. **フラグを増やさない**。隔離 `--user-data-dir` と `--disable-gpu` は VDI でレンダラごと
   クラッシュした実績があり (設計正典の却下集)、どの経路でも付かないこと。

graph-editor の同名テストと**同一仕様の複製**である (並行実装。片方を変えたら両方)。
2 実装の値が揃っていること自体は `test_parallel_impl_drift.py` が別途機械検証する。
"""

from __future__ import annotations

import logging
import os

import app
import pytest

URL = "http://127.0.0.1:5180/?token=SECRET-TOKEN"


@pytest.fixture
def log():
    """テスト用の捨てロガー (`_setup_logging` はファイルを作るので使わない)。"""
    logger = logging.getLogger("pdftosvg-test")
    logger.addHandler(logging.NullHandler())
    return logger


@pytest.fixture
def user_area(tmp_path, monkeypatch):
    """`LOCALAPPDATA` を一時ディレクトリへ差し替える (実ユーザープロファイルを汚さない)。"""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    return tmp_path


def _is_within(path, folder) -> bool:
    """`path` が `folder` の配下 (同一を含む) にあるか。

    ドライブが違う (C: と UNC、C: と D: など) ときは配下ではない。`os.path.commonpath` は
    その場合に ValueError を投げるため、リポジトリを UNC パスに置いて実行すると、
    「配布物の隣には置かない」を確かめる行が包含の判定より先に落ちていた。
    両辺は正規化してから比べる (`commonpath` は `folder` の綴りをそのまま返すので、末尾の区切りや
    スラッシュ区切り・大文字小文字の違いで、配下なのに False になる)。
    """
    folder = os.path.normcase(os.path.normpath(os.path.abspath(str(folder))))
    path = os.path.normcase(os.path.normpath(os.path.abspath(str(path))))
    try:
        return os.path.commonpath([folder, path]) == folder
    except ValueError:
        return False


# ── 既定: 診断ログのフラグが 1 つも載らない ──


def test_default_launch_args_have_no_logging_flags():
    args = app._edge_launch_args("msedge.exe", URL)
    assert args == [
        "msedge.exe",
        f"--app={URL}",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    joined = " ".join(args)
    for flag in ("--enable-logging", "--log-file", "--v="):
        assert flag not in joined


@pytest.mark.parametrize(
    "value", [None, "", "0", "false", "FALSE", "no", "off", "  off  "]
)
def test_edge_log_is_off_unless_explicitly_enabled(monkeypatch, log, user_area, value):
    if value is None:
        monkeypatch.delenv(app._EDGE_LOG_ENV, raising=False)
    else:
        monkeypatch.setenv(app._EDGE_LOG_ENV, value)
    assert app._prepare_edge_log(log) is None
    # 出力先を用意すらしないこと (空フォルダが配られるのも避ける)。
    assert not (user_area / "PdfToSvg").exists()


def test_launch_args_never_include_flags_that_crashed_vdi(monkeypatch, log, user_area):
    monkeypatch.setenv(app._EDGE_LOG_ENV, "1")
    joined = " ".join(
        app._edge_launch_args("msedge.exe", URL, app._prepare_edge_log(log))
    )
    assert "--user-data-dir" not in joined
    assert "--disable-gpu" not in joined


# ── opt-in: 出力先はユーザー専用領域 / 起動ごとに作り直す ──


def test_opt_in_log_lives_in_the_user_profile_not_next_to_the_exe(
    monkeypatch, log, user_area
):
    import config

    monkeypatch.setenv(app._EDGE_LOG_ENV, "1")
    path = app._prepare_edge_log(log)
    assert path is not None
    assert _is_within(path, user_area)
    # `config.log_dir()` (可搬運用や `%LOCALAPPDATA%` 不在では exe 隣) には置かない。
    assert not _is_within(path, config.log_dir())


def test_opt_in_adds_exactly_the_three_logging_flags(monkeypatch, log, user_area):
    monkeypatch.setenv(app._EDGE_LOG_ENV, "1")
    path = app._prepare_edge_log(log)
    args = app._edge_launch_args("msedge.exe", URL, path)
    assert args[-3:] == ["--enable-logging", f"--log-file={path}", "--v=1"]


def test_previous_run_log_is_discarded_at_startup(monkeypatch, log, user_area):
    monkeypatch.setenv(app._EDGE_LOG_ENV, "1")
    path = app._prepare_edge_log(log)
    with open(path, "wb") as f:
        f.write(b"previous run\n" * 1000)
    # 2 回目の起動でも同じパスを使い、前回分は残さない (Edge は追記で開くため)。
    again = app._prepare_edge_log(log)
    assert again == path
    assert not os.path.exists(path)


# ── 終了時の後始末: 上限で切り詰める ──


def test_cleanup_truncates_an_oversized_log_to_the_tail(monkeypatch, log, user_area):
    monkeypatch.setenv(app._EDGE_LOG_ENV, "1")
    path = app._prepare_edge_log(log)
    body = b"x" * (app._EDGE_LOG_MAX_BYTES + 4096) + b"TAIL-MARKER"
    with open(path, "wb") as f:
        f.write(body)

    app._trim_edge_log(path, log)

    assert os.path.getsize(path) == app._EDGE_LOG_MAX_BYTES
    with open(path, "rb") as f:
        kept = f.read()
    assert kept.endswith(b"TAIL-MARKER")  # 直前の行が調査対象なので末尾を残す
    assert kept == body[-app._EDGE_LOG_MAX_BYTES :]


def test_cleanup_leaves_a_small_log_untouched(monkeypatch, log, user_area):
    monkeypatch.setenv(app._EDGE_LOG_ENV, "1")
    path = app._prepare_edge_log(log)
    with open(path, "wb") as f:
        f.write(b"small\n")

    app._trim_edge_log(path, log)

    with open(path, "rb") as f:
        assert f.read() == b"small\n"


def test_cleanup_is_a_no_op_when_logging_was_disabled(log):
    # 既定経路 (`_prepare_edge_log` が `None`) では終了処理も何もしない。
    app._trim_edge_log(None, log)


def test_cleanup_survives_a_missing_file(log, user_area):
    app._trim_edge_log(str(user_area / "gone.log"), log)


# ── 環境変数の読み方 ──


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1", True),
        ("true", True),
        ("yes", True),
        ("on", True),
        ("0", False),
        ("false", False),
        ("no", False),
        ("off", False),
        ("diag", False),
        ("", False),
        ("   ", False),
    ],
)
def test_env_flag_truthiness(monkeypatch, value, expected):
    monkeypatch.setenv("PDFTOSVG_TEST_FLAG", value)
    assert app._env_flag("PDFTOSVG_TEST_FLAG") is expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        # 許可集合外・空文字は無効 (fail-close)。末尾空白は畳まない (小文字化のみ)。
        ("disabled", False),
        ("2", False),
        ("TRUE ", False),
        ("", False),
        # 許可集合は小文字畳み後の完全一致。
        ("1", True),
        ("true", True),
        ("ON", True),
    ],
)
def test_env_flag_unknown_value_is_off(monkeypatch, value, expected):
    monkeypatch.setenv("PDFTOSVG_TEST_FLAG", value)
    assert app._env_flag("PDFTOSVG_TEST_FLAG") is expected


# Windows でだけ流す。ドライブ文字と UNC は Windows のパスの規則 (`ntpath`) でしか意味を持たず、
# CI の Linux では `os.path` が `posixpath` になって `C:\a` を 1 つのファイル名として扱うため、
# このテストは成り立たない。exe も開発機も Windows なので、確かめるべきは Windows での挙動だけ。
@pytest.mark.skipif(
    os.name != "nt", reason="ドライブ文字・UNC は Windows のパスでだけ意味を持つ"
)
def test_is_within_treats_other_drives_and_unc_as_outside():
    # リポジトリや配布物を UNC パス (`\\server\share\...`) に置いて実行すると、ログの置き場
    # (`LOCALAPPDATA` = C:) と配布物の隣 (UNC) のドライブが違う。`os.path.commonpath` は
    # ドライブが違うと ValueError を投げるので、包含の判定はそれを「外」として扱う。
    assert _is_within(r"C:\a\b\c.log", r"C:\a")
    assert not _is_within(r"C:\a\b\c.log", r"\\server\share\a")
    assert not _is_within(r"\\server\share\a\c.log", r"C:\a")
    assert _is_within(r"\\server\share\a\c.log", r"\\server\share\a")
    assert not _is_within(r"C:\ab\c.log", r"C:\a")
    # 綴りの違いは正規化して比べる (末尾の区切り・スラッシュ区切り・大文字小文字)。
    assert _is_within(r"C:\a\b\c.log", "C:\\a\\")
    assert _is_within(r"C:\a\b\c.log", "C:/a")
    assert _is_within(r"C:\A\b\c.log", r"c:\a")
