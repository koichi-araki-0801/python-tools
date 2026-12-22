"""ログと一時データの置き場 (`config.py`) の決め方を確かめる。

配布した exe では、書き換わるデータをプログラムのフォルダの外へ出す。プログラムのフォルダには
DLL が並んでいて、そこへ書き込めると、DLL を差し替えて次に起動した人の権限で動かせてしまう。
"""

from __future__ import annotations

import os
from pathlib import Path

import config
import pytest


@pytest.fixture
def exe_dir(monkeypatch, tmp_path):
    """配布した exe として動いている状態にし、exe のフォルダを返す。

    ユーザー専用の場所は `tmp_path/local` にする。
    """
    folder = tmp_path / "PdfToSvg"
    folder.mkdir()
    monkeypatch.setattr(config, "is_frozen", lambda: True)
    monkeypatch.setattr(config, "_app_base_dir", lambda: folder)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.delenv("APPDATA", raising=False)
    monkeypatch.delenv(config._ENV_DATA_DIR, raising=False)
    return folder


def test_exe_keeps_its_data_out_of_the_program_folder(exe_dir, tmp_path):
    assert config._resolve_data_dir() == tmp_path / "local" / "PdfToSvg" / "data"
    assert not (exe_dir / "data").exists()


def test_environment_variable_wins(exe_dir, monkeypatch, tmp_path):
    chosen = tmp_path / "usb" / "state"
    monkeypatch.setenv(config._ENV_DATA_DIR, str(chosen))
    assert config._resolve_data_dir() == chosen
    assert chosen.is_dir()


def _old_dictionary(monkeypatch, exe_dir):
    (exe_dir / "data").mkdir()
    (exe_dir / "data" / "dictionary.json").write_text("[]", encoding="utf-8")


def _share_is_down(monkeypatch, exe_dir):
    """共有フォルダが一時的に読めず、辞書があるかどうかを確かめられない。"""
    real_stat = Path.stat

    def flaky_stat(self, *args, **kwargs):
        if self.name == "dictionary.json":
            raise OSError(21, "device not ready")
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", flaky_stat)


def _no_user_area(monkeypatch, exe_dir):
    monkeypatch.delenv("LOCALAPPDATA")


def _unwritable_user_area(monkeypatch, exe_dir):
    monkeypatch.setattr(config, "_is_writable_dir", lambda path: False)


@pytest.mark.parametrize(
    "arrange",
    [_old_dictionary, _share_is_down, _no_user_area, _unwritable_user_area],
)
def test_exe_uses_the_folder_next_to_it(exe_dir, monkeypatch, arrange):
    """前の版の辞書が隣にある (かもしれない) ときと、ユーザー専用の場所が使えないとき。"""
    arrange(monkeypatch, exe_dir)
    assert config._resolve_data_dir() == exe_dir / "data"


def test_source_checkout_uses_the_project_folder(exe_dir, monkeypatch):
    monkeypatch.setattr(config, "is_frozen", lambda: False)
    assert config._resolve_data_dir() == exe_dir / "data"


# ── 一時データの置き場 ──


@pytest.mark.parametrize("writable", [True, False])
def test_run_tmp_dir(monkeypatch, tmp_path, writable):
    """ユーザー専用の場所を先に使い、書けなければログと同じ場所の下に作る。

    フォルダ名は `<プロセス番号>-<乱数>`。番号だけだと、共有フォルダで別の PC と重なり、終了時に
    他人の一時データを消しうる。
    """
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(config, "_resolved_run_tmp_dir", None)
    monkeypatch.setattr(config, "data_dir", lambda: tmp_path / "data")
    if not writable:
        monkeypatch.setattr(config, "_is_writable_dir", lambda path: False)

    d = config.run_tmp_dir()

    base = tmp_path / "local" / "PdfToSvg" if writable else tmp_path / "data"
    assert d.parent == base / "tmp"
    assert d.is_dir()
    pid, _, suffix = d.name.partition("-")
    assert pid == str(os.getpid()) and suffix
    assert config.run_tmp_dir() == d  # 呼ぶたびに別のフォルダを作らない
