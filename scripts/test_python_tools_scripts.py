# -*- coding: utf-8 -*-
"""`scripts/` 配下の部品の単体テスト。実行: `.venv/Scripts/python.exe -m pytest scripts -q`。

`check_requirements.py` のテストベクタは monorepo `offline/lib/verify.Tests.ps1`
(`Test-OfflineRequirementLine`) の受理/拒否ケースを逐語移植する。`build_venv.py` は
実際の venv 作成・依存導入を伴わない純粋な部品 (Python ランチャ解決・検査と導入の順序)
だけを単体対象とする。実際にビルドが通ることは
`graph-editor/scripts/build.bat` / `pdftosvg/scripts/build.bat` の実行で確認する。

実 git を使うテスト (`init`/`add`/`commit`。`check_comments` のステージ済みファイル列挙)
はローカルで完結し、ネットワークには一切アクセスしない。`fetch_docs_vendor.py` の HTTP 取得も注入可能で、実ネットワークへは
アクセスしない。
"""

import ast
import fnmatch
import functools
import hashlib
import importlib.util
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tarfile
import tomllib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / "lib"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / "hooks"))

import build_venv  # noqa: E402
import check_blocks  # noqa: E402
import check_comments  # noqa: E402
import check_requirements  # noqa: E402
import check_ruff  # noqa: E402
import dev_projects  # noqa: E402
import dev_venv  # noqa: E402
import fetch_docs_vendor  # noqa: E402
import post_commit  # noqa: E402
import pre_commit  # noqa: E402
import pre_push  # noqa: E402
import pytest  # noqa: E402
import setup_dev  # noqa: E402
import venv_isolation  # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


# ── is_offline_requirement_line: 受け入れる形 ──
def test_bare_name_is_accepted():
    assert check_requirements.is_offline_requirement_line("markdown-it-py") is True


def test_name_with_version_spec_is_accepted():
    assert check_requirements.is_offline_requirement_line("PyYAML==6.0.1") is True


def test_blank_and_comment_lines_are_accepted():
    assert check_requirements.is_offline_requirement_line("") is True
    assert check_requirements.is_offline_requirement_line("  # comment") is True


def test_dotted_package_names_are_accepted():
    # PEP 508 の名前はドットを許す。index/wheelhouse 解決のみで解決先を動かせない。
    assert check_requirements.is_offline_requirement_line("zope.interface") is True
    assert check_requirements.is_offline_requirement_line("ruamel.yaml==0.18.6") is True


# ── is_offline_requirement_line: 拒否する形 ──
def test_basic_archive_extensions_are_rejected():
    for ext in ("whl", "zip", "tar", "tgz", "tbz2", "txz", "egg", "gz", "bz2", "xz"):
        assert check_requirements.is_offline_requirement_line(f"payload.{ext}") is False


def test_tar_variant_extensions_are_rejected():
    assert check_requirements.is_offline_requirement_line("payload.tbz") is False
    assert check_requirements.is_offline_requirement_line("payload.tlz") is False
    assert check_requirements.is_offline_requirement_line("payload.tar.lz") is False
    assert check_requirements.is_offline_requirement_line("payload.tar.lzma") is False


def test_local_path_references_are_rejected():
    # 拡張子網羅と二重の防御。
    assert (
        check_requirements.is_offline_requirement_line(
            "./downloads/numpy-1.9.2-cp34-none-win32.whl"
        )
        is False
    )
    assert check_requirements.is_offline_requirement_line("sub\\dir\\pkg") is False


def test_url_and_option_lines_are_rejected():
    assert (
        check_requirements.is_offline_requirement_line("pkg @ https://evil/pkg.tar.gz")
        is False
    )
    assert (
        check_requirements.is_offline_requirement_line("--find-links https://evil/")
        is False
    )
    assert check_requirements.is_offline_requirement_line("-e .") is False


# ── check_requirements_file: ファイル単位 ──
def test_check_requirements_file_reports_violation_with_line_number(tmp_path):
    path = tmp_path / "requirements.txt"
    path.write_text("markdown-it-py\n-e .\nPyYAML==6.0.1\n", encoding="utf-8")
    violations = check_requirements.check_requirements_file(path)
    assert len(violations) == 1
    assert str(path) in violations[0]
    assert ":2:" in violations[0]


def test_check_requirements_file_passes_clean_file(tmp_path):
    path = tmp_path / "requirements.txt"
    path.write_text("# comment\nmarkdown-it-py\nPyYAML==6.0.1\n\n", encoding="utf-8")
    assert check_requirements.check_requirements_file(path) == []


def test_assert_requirements_file_raises_on_violation(tmp_path):
    # `RuntimeError` を送出すること (`SystemExit` にしない)。`SystemExit` は `BaseException`
    # 直系で `Exception` を継承しないため、呼び出し側の通常の `except Exception` (build.py)
    # を素通りしてしまう。
    path = tmp_path / "requirements.txt"
    path.write_text("--find-links https://evil/\n", encoding="utf-8")
    try:
        check_requirements.assert_requirements_file(path)
    except RuntimeError:
        pass
    else:
        raise AssertionError("違反ファイルで RuntimeError が送出されなかった")


def test_assert_requirements_file_passes_clean_file(tmp_path):
    path = tmp_path / "requirements.txt"
    path.write_text("markdown-it-py\n", encoding="utf-8")
    check_requirements.assert_requirements_file(path)  # 例外を送出しないことを確認


def test_assert_requirements_file_exception_is_caught_by_except_exception(tmp_path):
    """`graph-editor` / `pdftosvg` の `scripts/build.py` が持つ通常の `except Exception`
    で確実に捕まることを回帰的に確認する。`SystemExit` を送出していた版では
    `BaseException` 直系のため `except Exception` を素通りし、`[エラー] ...` 表示と
    ダブルクリック起動時の一時停止 (`_pause()`) が飛んでいた。"""
    path = tmp_path / "requirements.txt"
    path.write_text("-e .\n", encoding="utf-8")
    caught = False
    try:
        check_requirements.assert_requirements_file(path)
    except Exception:
        caught = True
    assert caught is True


# ── CLI: -Path / 位置引数 ──
def test_main_accepts_path_flag(tmp_path, capsys):
    path = tmp_path / "requirements.txt"
    path.write_text("markdown-it-py\n", encoding="utf-8")
    code = check_requirements.main(["-Path", str(path)])
    assert code == 0
    assert "[ok]" in capsys.readouterr().out


def test_main_accepts_positional_path(tmp_path, capsys):
    path = tmp_path / "requirements.txt"
    path.write_text("markdown-it-py\n", encoding="utf-8")
    code = check_requirements.main([str(path)])
    assert code == 0


def test_main_returns_nonzero_on_violation(tmp_path):
    path = tmp_path / "requirements.txt"
    path.write_text("-e .\n", encoding="utf-8")
    code = check_requirements.main(["-Path", str(path)])
    assert code == 1


def test_main_returns_nonzero_when_no_target_given():
    assert check_requirements.main([]) == 1


# ── assert_pin_file: PyMuPDF だけを --no-deps で入れる pin ファイルの形式 ──
def _pin(tmp_path, text):
    p = tmp_path / "pymupdf-pin.txt"
    p.write_text(text, encoding="utf-8")
    return p


def test_assert_pin_file_accepts_single_exact_pymupdf_pin(tmp_path):
    check_requirements.assert_pin_file(_pin(tmp_path, "# comment\n\nPyMuPDF==2.0\n"))


@pytest.mark.parametrize("name", ["pymupdf", "PyMuPDF", "PYMUPDF"])
def test_assert_pin_file_normalizes_name(tmp_path, name):
    check_requirements.assert_pin_file(_pin(tmp_path, f"{name}==2.0\n"))


@pytest.mark.parametrize(
    "text",
    [
        "",  # 行が 0
        "PyMuPDF==2.0\nPillow==13.0.0\n",  # 行が 2
        "pymupdf-lite==2.0\n",  # 名前が違う
        "py-mupdf==2.0\n",  # 区切りを足した別名 (正規化しても pymupdf にならない)
        "py_mupdf==2.0\n",  # 同上
        "PyMuPDF>=2.0\n",  # == ではない
        "PyMuPDF==2.0,<3\n",  # 指定子が 2 つ
        "PyMuPDF==2.*\n",  # ワイルドカード
        "PyMuPDF\n",  # 指定子なし
        "--no-deps PyMuPDF==2.0\n",  # オプション行 (既存の検査が落とす)
    ],
)
def test_assert_pin_file_rejects(tmp_path, text):
    with pytest.raises(RuntimeError):
        check_requirements.assert_pin_file(_pin(tmp_path, text))


def test_normalize_name_collapses_separators():
    assert check_requirements.normalize_name("PyMuPDF") == "pymupdf"
    assert check_requirements.normalize_name("pymupdf_layout") == "pymupdf-layout"
    assert check_requirements.normalize_name("Zope..Interface") == "zope-interface"


def test_main_checks_pin_files(tmp_path, capsys):
    good = _pin(tmp_path, "PyMuPDF==2.0\n")
    req = tmp_path / "requirements.txt"
    req.write_text("Pillow==13.0.0\n", encoding="utf-8")
    assert check_requirements.main([str(req), "--pin", str(good)]) == 0
    bad = tmp_path / "bad-pin.txt"
    bad.write_text("PyMuPDF>=2.0\n", encoding="utf-8")
    assert check_requirements.main([str(req), "--pin", str(good), str(bad)]) == 1


def test_main_checks_pin_files_without_requirements(tmp_path, capsys):
    good = _pin(tmp_path, "PyMuPDF==2.0\n")
    assert check_requirements.main(["--pin", str(good)]) == 0
    assert "(pin)" in capsys.readouterr().out


def test_main_treats_values_after_pin_as_pin_files(tmp_path, capsys):
    # `--pin` は後ろの値をすべて pin として受け取る (CI が複数の pin を 1 つの `--pin` の後ろに
    # 並べるため)。requirements を後ろに置くと pin の検査に落ちて止まり、黙っては通らない。
    good = _pin(tmp_path, "PyMuPDF==2.0\n")
    req = tmp_path / "requirements.txt"
    req.write_text("Pillow==13.0.0\n", encoding="utf-8")
    assert check_requirements.main(["--pin", str(good), str(req)]) == 1
    assert "pin ファイル" in capsys.readouterr().err


# ── build_venv.py の純粋部品 ──
def test_resolve_python_launcher_finds_py_or_python():
    # Windows は `py -3.13` を優先し、py ランチャが無ければ `python` へ落ちる (setup_dev.py と同じ前提)。
    # CI(ubuntu)は `py` ランチャが無く `python` へフォールバックし、`shutil.which` は
    # フルパス(例 `/opt/hostedtoolcache/python/3.13.15/x64/bin/python`)を返すため、
    # 判定はフルパスそのものでなく basename(`.exe` 有無を問わない)で行う。
    launcher = build_venv.resolve_python_launcher()
    assert launcher is not None
    exe_name = pathlib.Path(launcher[0]).name.lower()
    assert exe_name in ("py", "python", "py.exe", "python.exe")


# ── build_venv(): requirements 検査 (assert_requirements_file) が pip install より先(M-5) ──
def test_build_venv_checks_requirements_before_pip_install(monkeypatch, tmp_path):
    calls: list[str] = []
    project_dir = tmp_path / "proj"
    project_dir.mkdir()
    requirements_path = tmp_path / "requirements.txt"
    requirements_path.write_text("markdown-it-py\n", encoding="utf-8")
    pip_cmds: list[list[str]] = []

    # 既存の健全な venv を装う(python.exe が存在し --version が成功する)ことで、実際の
    # `python -m venv` 作成(重い実処理)を経由せずに、検査 → pip install の呼び出し順序
    # だけを確認する。
    # 場所は OS で変わる (Windows は Scripts/python.exe、CI の Linux は bin/python)。
    venv_python = build_venv.venv_python_path(project_dir / ".venv-build")
    venv_python.parent.mkdir(parents=True)
    venv_python.write_bytes(b"dummy")

    def fake_run(cmd, **kwargs):
        if str(venv_python) in cmd and "--version" in cmd:
            calls.append("venv_probe")
        elif "pip" in cmd:
            calls.append("pip_install")
            pip_cmds.append(list(cmd))
        else:
            calls.append("other")
        return subprocess.CompletedProcess(args=cmd, returncode=0)

    monkeypatch.setattr(build_venv.subprocess, "run", fake_run)
    monkeypatch.setattr(
        build_venv,
        "assert_requirements_file",
        lambda path: calls.append("assert_requirements_file"),
    )

    result = build_venv.build_venv(project_dir, requirements_path)

    assert result == venv_python
    assert calls.index("assert_requirements_file") < calls.index("pip_install")
    # オンライン導入なので索引を塞ぐ引数は付けない (requirements は -r で渡すだけ)。
    assert "--no-index" not in pip_cmds[0]
    assert "--find-links" not in pip_cmds[0]
    assert pip_cmds[0][-2:] == ["-r", str(requirements_path)]


def test_venv_python_path_uses_scripts_on_windows(tmp_path):
    assert (
        build_venv.venv_python_path(tmp_path, windows=True)
        == tmp_path / "Scripts" / "python.exe"
    )


def test_venv_python_path_uses_bin_on_posix(tmp_path):
    assert (
        build_venv.venv_python_path(tmp_path, windows=False)
        == tmp_path / "bin" / "python"
    )


def test_resolve_python_launcher_prefers_py_313(monkeypatch):
    monkeypatch.setattr(build_venv.shutil, "which", lambda exe: f"/x/{exe}")
    monkeypatch.setattr(
        build_venv.subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0),
    )
    assert build_venv.resolve_python_launcher() == ["/x/py", "-3.13"]


def test_install_pins_uses_no_deps_after_format_check(monkeypatch, tmp_path):
    calls = []
    pin = tmp_path / "pymupdf-pin.txt"
    pin.write_text("PyMuPDF==1.28.2\n", encoding="utf-8")
    monkeypatch.setattr(
        build_venv, "assert_pin_file", lambda p: calls.append(("check", p))
    )
    monkeypatch.setattr(
        build_venv.subprocess,
        "run",
        lambda cmd, **kw: (
            calls.append(("run", list(cmd))) or subprocess.CompletedProcess(cmd, 0)
        ),
    )
    build_venv.install_pins(tmp_path / "py.exe", [pin])
    assert calls[0] == ("check", pin)
    assert calls[1][1] == [
        str(tmp_path / "py.exe"),
        "-m",
        "pip",
        "install",
        "--no-deps",
        "-r",
        str(pin),
    ]


def _fake_healthy_build_venv(monkeypatch, tmp_path):
    """健全な `.venv-build` を装い、検査と pip の呼び出し列だけを記録する。"""
    calls: list[tuple] = []
    project_dir = tmp_path / "proj"
    venv_python = project_dir / ".venv-build" / "Scripts" / "python.exe"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_bytes(b"dummy")

    def fake_run(cmd, **kwargs):
        if "pip" in cmd:
            calls.append(("pip", list(cmd)))
        return subprocess.CompletedProcess(args=cmd, returncode=0)

    monkeypatch.setattr(build_venv.subprocess, "run", fake_run)
    monkeypatch.setattr(
        build_venv, "assert_requirements_file", lambda p: calls.append(("req", p))
    )
    monkeypatch.setattr(
        build_venv, "assert_pin_file", lambda p: calls.append(("pin", p))
    )
    monkeypatch.setattr(
        build_venv,
        "venv_python_path",
        lambda d, windows=None: d / "Scripts" / "python.exe",
    )
    return project_dir, calls


def test_build_venv_installs_pin_after_requirements(monkeypatch, tmp_path):
    project_dir, calls = _fake_healthy_build_venv(monkeypatch, tmp_path)
    req = tmp_path / "requirements.txt"
    pin = tmp_path / "pymupdf-pin.txt"
    build_venv.build_venv(project_dir, req, pin_path=pin)
    kinds = [c[0] for c in calls]
    assert kinds == ["req", "pip", "pin", "pip"]
    assert calls[1][1][-2:] == ["-r", str(req)] and "--no-deps" not in calls[1][1]
    assert calls[3][1][-3:] == ["--no-deps", "-r", str(pin)]


def test_build_venv_without_pin_runs_no_no_deps_install(monkeypatch, tmp_path):
    project_dir, calls = _fake_healthy_build_venv(monkeypatch, tmp_path)
    build_venv.build_venv(project_dir, tmp_path / "requirements.txt")
    pip_cmds = [c[1] for c in calls if c[0] == "pip"]
    assert len(pip_cmds) == 1
    assert all("--no-deps" not in c for c in pip_cmds)


def test_pdf_to_svg_build_passes_pin_path(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location(
        "pdftosvg_build", REPO_ROOT / "pdftosvg" / "scripts" / "build.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    seen = {}

    def fake_build_venv(project_dir, requirements_path, *, pin_path=None, clean=False):
        seen["pin_path"] = pin_path
        return pathlib.Path("py.exe")

    monkeypatch.setattr(mod, "build_venv", fake_build_venv)
    monkeypatch.setattr(
        mod.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0)
    )
    # ビルド後の同梱検査は `PROJECT_DIR/dist/PdfToSvg/_internal` と `PROJECT_DIR/build/pdftosvg/PYZ-00.toc`
    # を見る。実リポの成果物の有無に結果を左右させない (CI と fresh clone には dist も build も無い)。
    monkeypatch.setattr(mod, "PROJECT_DIR", tmp_path)
    (tmp_path / "dist" / "PdfToSvg" / "_internal").mkdir(parents=True)
    toc = tmp_path / "build" / "pdftosvg" / "PYZ-00.toc"
    toc.parent.mkdir(parents=True)
    toc.write_text(
        repr(("PYZ-00.pyz", [("pymupdf", "pymupdf.py", "PYMODULE")])), encoding="utf-8"
    )
    assert mod.main(["--no-pause"]) == 0
    assert seen["pin_path"] == REPO_ROOT / "pdftosvg" / "pymupdf-pin.txt"


# ── テスト用の一時 git repo (check_comments のステージ済みファイル列挙のテストで使う) ──
def _init_git_repo(repo: pathlib.Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", "add", "-A"],
        cwd=repo,
        check=True,
    )
    subprocess.run(
        [
            "git",
            "-c",
            "user.email=t@example.com",
            "-c",
            "user.name=t",
            "commit",
            "-q",
            "-m",
            "init",
        ],
        cwd=repo,
        check=True,
    )


# ── _FakeRunner / _completed: subprocess.run 互換の呼び出し記録スタブ(post-commit の runner 検証で使う) ──
class _FakeRunner:
    """`subprocess.run` 互換の呼び出し記録スタブ。実プロセスを起動せずに配線を検証する。"""

    def __init__(self, responses):
        # responses: {tuple(cmd): CompletedProcess} または呼び出し順のリスト
        self._responses = list(responses)
        self.calls: list[list[str]] = []

    def __call__(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        return self._responses.pop(0)


def _completed(returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=stderr
    )


# ── pip 入口列挙ガード ──
@functools.cache
def _repo_pip_call_files() -> frozenset[str]:
    """実リポジトリの走査結果。下の 3 本は同じ結果を別の観点で見るだけなので 1 回だけ歩く
    (ネットワーク共有の上では 1 回の走査に数秒かかる)。"""
    return frozenset(check_requirements.find_pip_call_files(REPO_ROOT))


def test_pip_entrypoint_guard_matches_known_set_and_requires_check_requirements():
    found = _repo_pip_call_files()
    unknown = found - check_requirements.KNOWN_PIP_ENTRYPOINTS
    assert not unknown, (
        f"未知の pip 呼び出し箇所 (KNOWN_PIP_ENTRYPOINTS へ追加するか実装を見直す): {unknown}"
    )
    # 実在するファイルはすべて check_requirements の検査を経由すること
    # (.py は識別子 check_requirements、.bat はランチャ名 check-requirements のどちらか)。
    for rel in found:
        path = REPO_ROOT / rel
        text = path.read_text(encoding="utf-8")
        assert check_requirements.has_check_requirements_marker(text), (
            f"{rel}: check_requirements の呼び出しが見当たらない"
        )


def test_pip_entrypoint_guard_finds_all_existing_known_entrypoints():
    # found ⊆ known だけでは _PIP_CALL_RE が壊れて found が空になっても検出できない。
    # 既知集合のうち実在するファイルは必ず found に入ることも固定する
    # (ci.yml は Task 6 で新設予定のため path.exists() で絞る)。
    found = _repo_pip_call_files()
    existing_known = {
        rel
        for rel in check_requirements.KNOWN_PIP_ENTRYPOINTS
        if (REPO_ROOT / rel).exists()
    }
    missing = existing_known - found
    assert not missing, f"検出漏れ (走査ロジックの劣化の疑い): {missing}"


def test_pip_entrypoint_guard_detects_setup_dev_itself():
    # 検出ロジックが壊れて何も見つからなくなる(ガードが常に無風で通る)ことを防ぐ回帰確認。
    found = _repo_pip_call_files()
    assert "scripts/setup_dev.py" in found


def test_find_pip_call_files_detects_bat_launcher(tmp_path):
    # `.bat` を走査対象へ含めないと、bat から直接 pip を呼ぶ入口を検出できない
    # (未検査の pip 入口が実在するのに無風で通る)。
    (tmp_path / "x.bat").write_bytes(b"py -3.13 -m pip install -r r.txt\x0d\x0a")
    assert check_requirements.find_pip_call_files(tmp_path) == {"x.bat"}


# ═══════════════════════════════════════════════════════════════════════════
# フック・bat ランチャ・CI を .venv で起動する
# ═══════════════════════════════════════════════════════════════════════════

HOOK_SHIMS = {
    "pre-commit": "pre_commit.py",
    "pre-push": "pre_push.py",
    "post-commit": "post_commit.py",
}


@pytest.mark.parametrize("shim,body", HOOK_SHIMS.items())
def test_hook_shim_runs_repo_venv_python(shim, body):
    text = (REPO_ROOT / "scripts" / "hooks" / shim).read_text(encoding="utf-8")
    assert 'PY="$ROOT/.venv/Scripts/python.exe"' in text
    assert 'if [ ! -f "$PY" ]' in text and "setup-dev.bat" in text
    assert f'exec "$PY" "$DIR/{body}"' in text
    assert "py -3.13" not in text


# bat -> その bat が使う開発用 venv のプロジェクト
BAT_LAUNCHERS = {
    "pdftosvg/run.bat": "pdftosvg",
    "docs/_build/build_all.bat": "root",
    "docs/pdftosvg/_build/capture_screens.bat": "pdftosvg",
    "pdftosvg/scripts/build.bat": "pdftosvg",
    "graph-editor/scripts/build.bat": "graph-editor",
}


@pytest.mark.parametrize("rel,project", BAT_LAUNCHERS.items())
def test_bat_launcher_resolves_project_venv_and_checks_stamp(rel, project):
    path = REPO_ROOT / rel
    text = path.read_text(encoding="utf-8")
    m = re.search(r'set "VENV_PY=%~dp0([^"]*)\\Scripts\\python\.exe"', text)
    assert m, rel
    venv = (path.parent / m.group(1).replace("\\", "/")).resolve()
    assert venv == (REPO_ROOT / dev_projects.get(project).venv).resolve(), rel
    check = 'dev_venv.py" --check' + (
        "" if project == "root" else f" --project {project}"
    )
    assert check in text, rel
    assert "py -3.13" not in text
    assert b"\x0d\x0a" in path.read_bytes()


def test_build_all_bat_no_longer_calls_pip():
    text = (REPO_ROOT / "docs/_build/build_all.bat").read_text(encoding="utf-8")
    assert check_requirements._PIP_CALL_RE.search(text) is None


def test_pre_commit_main_stops_with_setup_dev_hint_when_venv_is_stale(
    monkeypatch, capsys
):
    monkeypatch.setattr(pre_commit.dev_venv, "check", lambda root: "stamp が古い")
    monkeypatch.setattr(
        pre_commit.subprocess,
        "run",
        lambda *a, **k: pytest.fail("check_comments を起動しない"),
    )
    assert pre_commit.main() == 1
    assert "setup-dev.bat" in capsys.readouterr().err


def test_pre_push_main_stops_before_any_step_when_venv_is_stale(monkeypatch, capsys):
    calls = _stub_pre_push_steps(monkeypatch, stale={"root"})
    assert pre_push.main("") == 1
    assert calls == []
    assert "setup-dev.bat" in capsys.readouterr().err


def test_post_commit_skips_auto_push_when_venv_is_stale(monkeypatch, capsys):
    monkeypatch.setattr(post_commit.dev_venv, "check", lambda root: "stamp が古い")
    monkeypatch.setattr(
        post_commit, "auto_push", lambda: pytest.fail("auto_push を呼ばない")
    )
    assert post_commit.main() == 0
    assert "setup-dev.bat" in capsys.readouterr().err


def _ci_text() -> str:
    """CI の定義の中身。会社の複製は CI を持たない (それが正しい状態) ので、無ければ飛ばす。"""
    path = REPO_ROOT / ".github" / "workflows" / "ci.yml"
    if not path.is_file():
        pytest.skip("CI の定義が無い複製 (会社の複製など)")
    return path.read_text(encoding="utf-8")


def _ci_run_lines() -> list[str]:
    return [
        ln.strip() for ln in _ci_text().splitlines() if not ln.strip().startswith("#")
    ]


def test_ci_workflow_sets_up_each_project_venv_with_setup_dev():
    lines = _ci_run_lines()
    for name in ("root", "pdftosvg", "graph-editor"):
        assert f"run: python scripts/setup_dev.py --ci --project {name}" in lines
    assert not any(check_requirements._PIP_CALL_RE.search(ln) for ln in lines)


def test_ci_workflow_runs_tests_with_project_venv_python():
    lines = _ci_run_lines()
    for p in dev_projects.PROJECTS:
        for step in p.unit_steps:
            assert any(
                ln.endswith(f"{p.venv}/bin/python -m pytest {' '.join(step)}")
                for ln in lines
            ), (p.name, step)
    for name in ("pdftosvg", "graph-editor"):
        assert (
            f"run: {name}/.venv/bin/python -m playwright install --with-deps msedge"
            in lines
        )
    assert not any(".venv/Scripts" in ln for ln in lines)


def test_ci_workflow_plan_fails_when_dev_projects_fails():
    # echo の中の $(...) は中のコマンドが落ちても echo の終了コードになり、段が成功してしまう。
    # 代入を独立した行にすると bash -e が失敗で段を止める
    lines = _ci_run_lines()
    assert (
        'projects=$(python scripts/lib/dev_projects.py --base "$BASE" --head "$HEAD_SHA")'
        in lines
    )
    assert 'echo "projects=$projects" >> "$GITHUB_OUTPUT"' in lines
    assert not any(ln.startswith("run: echo") and "$(python" in ln for ln in lines)


def test_ci_workflow_plans_targets_with_dev_projects():
    text = _ci_text()
    assert "python scripts/lib/dev_projects.py" in text
    assert "fetch-depth: 0" in text
    for name in ("pdftosvg", "graph-editor"):
        assert f"contains(fromJSON(needs.plan.outputs.projects), '{name}')" in text


def test_find_pip_call_files_detects_non_ascii_named_file(tmp_path):
    # I-2 回帰: 非 ASCII 名のファイルが走査から黙って落ちないこと
    # (git 列挙時代は quotepath のエスケープで拡張子一致が壊れ、「セットアップ.bat」に
    # 無検査 pip を置いてもガードテストが緑のままだった)。ファイルシステム走査へ移した
    # 現在も、同じ形の取りこぼしが起きないことを固定する。
    jp_bat = tmp_path / "セットアップ.bat"
    jp_bat.write_text("pip install -r requirements.txt\n", encoding="utf-8")

    found = check_requirements.find_pip_call_files(tmp_path)
    assert "セットアップ.bat" in found


def test_find_pip_call_files_scans_without_git(tmp_path, monkeypatch):
    # 走査は git 管理下かどうかに依存しない (git を持たない作業コピーでも同じ結果になる)。
    # git を呼んでいないことは `subprocess.run` を落とし穴に差し替えて機械的に固定する。
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "install.py").write_text(
        'subprocess.run(["pip", "install", "x"])\n', encoding="utf-8"
    )

    def _no_subprocess(
        *args, **kwargs
    ):  # pragma: no cover - 呼ばれたら失敗させるための番人
        raise AssertionError(f"find_pip_call_files が外部プロセスを起動した: {args}")

    monkeypatch.setattr(subprocess, "run", _no_subprocess)
    found = check_requirements.find_pip_call_files(tmp_path)
    assert found == {"scripts/install.py"}


def test_find_pip_call_files_skips_folders_this_repo_does_not_own(tmp_path):
    # 会社の複製には python-tools の外のツール (Jinja2/ など) と、差分パッチの作業の置き場 (bk/) が
    # 同居する。直下のフォルダは python-tools のものだけを歩く。直下のファイルは見る。
    for rel in (
        "scripts/a.bat",
        "Jinja2/setup.bat",
        "bk/patch-x/scripts/setup_dev.py",
        "root.bat",
    ):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("pip install -r requirements.txt\n", encoding="utf-8")

    assert check_requirements.find_pip_call_files(tmp_path) == {
        "scripts/a.bat",
        "root.bat",
    }


@pytest.mark.skipif(sys.platform != "win32", reason="ジャンクションは Windows だけ")
def test_find_pip_call_files_survives_broken_junction(tmp_path):
    # リンク先の無いジャンクションは、列挙時の情報ではフォルダに見え、開くと OSError になる。
    # 走査が止まらず、隣のファイルは今までどおり拾うことを固定する。
    import _winapi

    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "a.bat").write_text(
        "pip install -r requirements.txt\n", encoding="utf-8"
    )
    target = tmp_path / "gone-target"
    target.mkdir()
    _winapi.CreateJunction(str(target), str(tmp_path / "scripts" / "gone"))
    target.rmdir()

    assert check_requirements.find_pip_call_files(tmp_path) == {"scripts/a.bat"}


def test_check_requirements_own_dirs_match_dev_projects():
    # check_requirements は .venv を作る前に標準ライブラリだけで動くので dev_projects を import しない。
    # 自前に持つ一覧が dev_projects.OWN_DIRS とずれないことをここで固定する。
    assert check_requirements._OWN_DIRS == dev_projects.OWN_DIRS


def test_find_pip_call_files_skips_excluded_directories(tmp_path):
    # 走査対象を git 管理下に絞らなくなった分、生成物・複製の置き場を名前で除外する
    # (除外しないと `local-only/` の撤去済み配布機構等が未検査の pip 入口として挙がる)。
    for name in ("local-only", "node_modules", ".venv-build", "__pycache__"):
        d = tmp_path / name
        d.mkdir()
        (d / "x.py").write_text(
            'subprocess.run(["pip", "install", "x"])\n', encoding="utf-8"
        )

    assert check_requirements.find_pip_call_files(tmp_path) == set()


# ═══════════════════════════════════════════════════════════════════════════
# scripts/setup_dev.py
# ═══════════════════════════════════════════════════════════════════════════


def test_list_requirements_returns_the_explicit_constant(monkeypatch):
    # 列挙は明示リスト (`REQUIREMENTS`) が正。git 等の外部コマンドには一切依存しない。
    def _no_subprocess(
        *args, **kwargs
    ):  # pragma: no cover - 呼ばれたら失敗させるための番人
        raise AssertionError(f"list_requirements が外部プロセスを起動した: {args}")

    monkeypatch.setattr(subprocess, "run", _no_subprocess)
    files = setup_dev.list_requirements()
    rel = [p.relative_to(REPO_ROOT).as_posix() for p in files]
    assert rel == list(setup_dev.REQUIREMENTS)


def test_list_requirements_rejects_missing_file(tmp_path, monkeypatch):
    # 明示リストは実体とずれうる (移動・改名)。存在しないものを黙って飛ばすと、その
    # requirements が install されないまま「成功」で終わる。必ず止める。
    monkeypatch.setattr(setup_dev, "ROOT", tmp_path)
    with pytest.raises(RuntimeError):
        setup_dev.list_requirements()


def _own_files_matching(pattern: str) -> set[str]:
    """python-tools のフォルダ (`dev_projects.OWN_DIRS`) と直下にある `pattern` のファイル。

    会社の複製に同居する別のツールのフォルダ (自前の requirements.txt を持ちうる) は見ない。
    """
    skip_dirs = {".git", "__pycache__", ".pytest_cache", "local-only", "node_modules"}
    found = {p.name for p in REPO_ROOT.glob(pattern) if p.is_file()}
    # 除外するフォルダには降りない (rglob は .venv の中まで歩いてから捨てるので、
    # ネットワーク共有の上では 1 回に十数秒かかっていた)
    for top in dev_projects.OWN_DIRS:
        for d, dirs, files in os.walk(REPO_ROOT / top):
            dirs[:] = [
                x for x in dirs if x not in skip_dirs and not x.startswith(".venv")
            ]
            for name in fnmatch.filter(files, pattern):
                found.add((pathlib.Path(d) / name).relative_to(REPO_ROOT).as_posix())
    return found


def test_requirements_constant_matches_files_in_repository():
    # 明示リストの更新漏れ検出。リポジトリ内に実在する `*requirements.txt` の集合と
    # `REQUIREMENTS` の一致を固定する (新設した requirements が setup から黙って
    # 落ちる / 撤去したものが残り続ける、の両方をここで落とす)。
    assert _own_files_matching("*requirements.txt") == set(setup_dev.REQUIREMENTS)


def test_main_list_requirements_prints_one_path_per_line(capsys):
    # CI (`.github/workflows/ci.yml`) はこの出力で requirements を受け取る。CI 側にパスを
    # 書き写すと `REQUIREMENTS` とずれるため、列挙の正を 1 つに保つための入口。
    code = setup_dev.main(["--list-requirements"])
    assert code == 0
    printed = capsys.readouterr().out.split()
    assert printed == list(setup_dev.REQUIREMENTS)


# ── install_requirements: 索引を塞がずに PyPI から 1 回の pip で導入する ──
def test_install_requirements_passes_all_files_in_one_pip_call(monkeypatch, tmp_path):
    req_a = tmp_path / "requirements.txt"
    req_b = tmp_path / "dev-requirements.txt"
    cmds: list[list[str]] = []
    monkeypatch.setattr(build_venv, "assert_requirements_file", lambda p: None)
    monkeypatch.setattr(
        build_venv.subprocess,
        "run",
        lambda cmd, **kw: cmds.append(list(cmd)) or subprocess.CompletedProcess(cmd, 0),
    )
    build_venv.install_requirements(tmp_path / "py.exe", [req_a, req_b])
    assert len(cmds) == 1
    assert cmds[0][:4] == [str(tmp_path / "py.exe"), "-m", "pip", "install"]
    assert "--no-index" not in cmds[0]
    assert "--find-links" not in cmds[0]
    assert cmds[0][4:] == ["-r", str(req_a), "-r", str(req_b)]


def test_no_requirements_file_lists_pymupdf():
    # PyMuPDF を requirements へ戻すと、フル版の依存 (onnxruntime・numpy など) が丸ごと入る。
    banned = {"pymupdf", "pymupdf-lite", "pymupdf4llm", "pymupdf-layout", "fitz"}
    for rel in setup_dev.REQUIREMENTS:
        for line in (REPO_ROOT / rel).read_text(encoding="utf-8").splitlines():
            t = line.split("#", 1)[0].strip()
            if not t:
                continue
            name = re.split(r"[<>=!~\s]", t, maxsplit=1)[0]
            assert check_requirements.normalize_name(name) not in banned, f"{rel}: {t}"


def test_pins_constant_matches_pin_files_in_repository():
    assert _own_files_matching("*-pin.txt") == set(setup_dev.PINS)


def test_main_list_pins_prints_one_path_per_line(capsys):
    assert setup_dev.main(["--list-pins"]) == 0
    assert capsys.readouterr().out.split() == list(setup_dev.PINS)


def test_pyproject_does_not_declare_pymupdf():
    text = (REPO_ROOT / "pdftosvg" / "pyproject.toml").read_text(encoding="utf-8")
    deps = tomllib.loads(text)["project"]["dependencies"]
    names = [
        check_requirements.normalize_name(re.split(r"[<>=!~\s]", d, maxsplit=1)[0])
        for d in deps
    ]
    assert not any(n.startswith("pymupdf") for n in names)


# ═══════════════════════════════════════════════════════════════════════════
# scripts/lib/dev_venv.py と setup_dev の .venv 化
# ═══════════════════════════════════════════════════════════════════════════


def _fake_root(tmp_path, *, project="root", with_python=True):
    for rel in dev_projects.all_requirements() + dev_projects.all_pins():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x==1\n", encoding="utf-8")
    if with_python:
        py = dev_venv.venv_python(tmp_path, project)
        py.parent.mkdir(parents=True)
        py.write_bytes(b"")
    return tmp_path


def test_dev_venv_check_reports_missing_python(tmp_path):
    assert "見つかりません" in dev_venv.check(_fake_root(tmp_path, with_python=False))


def test_dev_venv_check_reports_missing_stamp(tmp_path):
    assert dev_venv.check(_fake_root(tmp_path)) is not None


def test_dev_venv_check_passes_after_write_stamp(tmp_path):
    root = _fake_root(tmp_path)
    dev_venv.write_stamp(root)
    assert dev_venv.check(root) is None


def test_dev_venv_check_names_changed_file(tmp_path):
    root = _fake_root(tmp_path)
    dev_venv.write_stamp(root)
    (root / "docs/_build/requirements.txt").write_text(
        "markdown-it-py==9\n", encoding="utf-8"
    )
    assert "docs/_build/requirements.txt" in dev_venv.check(root)


def test_dev_venv_check_reports_unreadable_stamp(tmp_path):
    root = _fake_root(tmp_path)
    (root / ".venv" / dev_venv.STAMP_NAME).write_text("{broken", encoding="utf-8")
    assert dev_venv.check(root) is not None


def test_requirements_digest_ignores_comments(tmp_path):
    root = _fake_root(tmp_path)
    rel = "pdftosvg/requirements.txt"
    (root / rel).write_text("# 依存\nPillow==12.3.0\n", encoding="utf-8")
    before = dev_venv.requirements_digest(root)[rel]
    (root / rel).write_bytes(
        "# 依存（説明を直した）\n\n# もう 1 行\nPillow==12.3.0  # 画像\r\n".encode(
            "utf-8"
        )
    )
    # コメント・空行・行内コメント・CRLF だけの変更では変わらない
    assert dev_venv.requirements_digest(root)[rel] == before
    (root / rel).write_text("# 依存\nPillow==13.0.0\n", encoding="utf-8")
    assert dev_venv.requirements_digest(root)[rel] != before  # 版を変えたら変わる


def test_requirements_digest_ignores_line_order(tmp_path):
    root = _fake_root(tmp_path)
    rel = "pdftosvg/requirements.txt"
    (root / rel).write_text("Pillow==13.0.0\nfonttools==4.67.0\n", encoding="utf-8")
    before = dev_venv.requirements_digest(root)[rel]
    # 行の順序は pip の解決に効かないので、並べ替えただけでは変わらない
    (root / rel).write_text("fonttools==4.67.0\nPillow==13.0.0\n", encoding="utf-8")
    assert dev_venv.requirements_digest(root)[rel] == before


def test_dev_venv_clear_stamp_makes_check_fail(tmp_path):
    root = _fake_root(tmp_path)
    dev_venv.write_stamp(root)
    dev_venv.clear_stamp(root)
    assert dev_venv.check(root) is not None
    dev_venv.clear_stamp(root)  # 無くても例外にしない


def test_setup_dev_clears_stamp_before_rmtree_fails(monkeypatch, tmp_path):
    # rmtree が使用中の python.exe で止まる状況を、ensure_venv の失敗で模す。stamp は先に消えている。
    calls = _fake_setup(monkeypatch, tmp_path, check_result=None)

    def busy(d, launcher, *, clean):
        raise PermissionError("python.exe は使用中")

    monkeypatch.setattr(setup_dev.build_venv, "ensure_venv", busy)
    with pytest.raises(PermissionError):
        setup_dev.main(["--clean"])
    assert "clear_stamp" in calls and "write_stamp" not in calls


@pytest.mark.parametrize("rel", list(BAT_LAUNCHERS))
def test_bat_launcher_pauses_before_exiting_on_venv_failure(rel):
    # ダブルクリック起動で案内を読めずに窓が閉じないよう、.venv の検査に落ちたら pause してから終える。
    text = (REPO_ROOT / rel).read_text(encoding="utf-8")
    assert "exit /b 1" in text
    for m in re.finditer(r"exit /b 1", text):
        before = text[: m.start()].rstrip().splitlines()[-1].strip()
        assert before == "pause", f"{rel}: {before}"


def test_dev_venv_stamp_lives_inside_venv(tmp_path):
    root = _fake_root(tmp_path)
    dev_venv.write_stamp(root)
    assert (root / ".venv" / "python-tools-setup.json").is_file()


def test_dev_venv_cli_check_exits_1_with_setup_dev_hint(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(dev_venv, "ROOT", _fake_root(tmp_path))
    assert dev_venv.main(["--check"]) == 1
    assert "setup-dev.bat" in capsys.readouterr().err


def test_dev_venv_cli_check_exits_0_when_fresh(tmp_path, monkeypatch):
    root = _fake_root(tmp_path)
    dev_venv.write_stamp(root)
    monkeypatch.setattr(dev_venv, "ROOT", root)
    assert dev_venv.main(["--check"]) == 0


def _fake_setup(monkeypatch, tmp_path, *, check_result):
    """setup_dev.main の外部作用をすべて記録する偽物へ差し替える (実際の venv は作らない)。"""
    calls: list[str] = []
    root = _fake_root(tmp_path, with_python=False)
    monkeypatch.setattr(setup_dev, "ROOT", root)
    monkeypatch.setattr(setup_dev, "resolve_base_python", lambda: ["py", "-3.13"])
    monkeypatch.setattr(setup_dev, "check_edge", lambda: calls.append("check_edge"))
    monkeypatch.setattr(
        setup_dev, "assert_pin_file", lambda p: calls.append("assert_pin_file")
    )
    monkeypatch.setattr(
        setup_dev.dev_venv, "check", lambda r, *a: calls.append("check") or check_result
    )
    monkeypatch.setattr(
        setup_dev.dev_venv,
        "write_stamp",
        lambda r, *a, **k: calls.append("write_stamp"),
    )
    monkeypatch.setattr(
        setup_dev.dev_venv, "clear_stamp", lambda r, *a: calls.append("clear_stamp")
    )
    monkeypatch.setattr(
        setup_dev.build_venv,
        "ensure_venv",
        lambda d, launcher, *, clean: (
            calls.extend([f"venv_dir:{d}", f"ensure_venv(clean={clean})"])
            or d / "py.exe"
        ),
    )
    monkeypatch.setattr(
        setup_dev.build_venv,
        "install_requirements",
        lambda py, reqs: calls.append("install_requirements"),
    )
    monkeypatch.setattr(
        setup_dev.build_venv,
        "install_pins",
        lambda py, pins: calls.extend(
            ["install_pins", "pins:" + ",".join(p.name for p in pins)]
        ),
    )
    monkeypatch.setattr(
        setup_dev, "run_isolation_check", lambda py, project: calls.append("isolation")
    )
    monkeypatch.setattr(
        setup_dev.fetch_docs_vendor, "fetch", lambda: calls.append("fetch") or True
    )
    monkeypatch.setattr(
        setup_dev, "_run", lambda cmd, **kw: calls.append("run:" + " ".join(cmd))
    )
    return calls


def test_setup_dev_skips_install_when_stamp_matches(monkeypatch, tmp_path):
    calls = _fake_setup(monkeypatch, tmp_path, check_result=None)
    assert setup_dev.main([]) == 0
    assert not any(
        c.startswith(("ensure_venv", "install_", "write_stamp")) for c in calls
    )


def test_setup_dev_rebuilds_venv_when_stamp_differs(monkeypatch, tmp_path):
    calls = _fake_setup(monkeypatch, tmp_path, check_result="stamp が古い")
    assert setup_dev.main([]) == 0
    order = [
        c for c in calls if c.startswith(("ensure_venv", "install_", "write_stamp"))
    ]
    assert order == [
        "ensure_venv(clean=True)",
        "install_requirements",
        "install_pins",
        "write_stamp",
    ]
    # 作り直しを始める前に stamp を消す (rmtree が途中で止まっても stamp が残らない)。
    assert calls.index("clear_stamp") < calls.index("ensure_venv(clean=True)")


def test_setup_dev_clean_rebuilds_even_when_stamp_matches(monkeypatch, tmp_path):
    calls = _fake_setup(monkeypatch, tmp_path, check_result=None)
    assert setup_dev.main(["--clean"]) == 0
    assert "ensure_venv(clean=True)" in calls and "write_stamp" in calls


def test_setup_dev_does_not_write_stamp_when_install_fails(monkeypatch, tmp_path):
    calls = _fake_setup(monkeypatch, tmp_path, check_result="stamp が古い")

    def boom(py, pins):
        raise RuntimeError("pin の導入に失敗しました")

    monkeypatch.setattr(setup_dev.build_venv, "install_pins", boom)
    with pytest.raises(RuntimeError):
        setup_dev.main([])
    assert "write_stamp" not in calls


def test_setup_dev_refuses_to_run_from_inside_venv(monkeypatch, tmp_path, capsys):
    calls = _fake_setup(monkeypatch, tmp_path, check_result="stamp が古い")
    monkeypatch.setattr(setup_dev.sys, "prefix", str(tmp_path / ".venv"))
    assert setup_dev.main([]) == 1
    assert not any(c.startswith("ensure_venv") for c in calls)
    assert "リポジトリ直下で setup-dev.bat" in capsys.readouterr().err


def test_setup_dev_inside_project_venv_names_that_project(
    monkeypatch, tmp_path, capsys
):
    # プロジェクトの venv の Python から起動したら、直下ではなくそのプロジェクトの venv と bat を案内する
    _fake_setup(monkeypatch, tmp_path, check_result="stamp が古い")
    monkeypatch.setattr(
        setup_dev.sys, "prefix", str(setup_dev.ROOT / "pdftosvg" / ".venv")
    )
    assert setup_dev.main(["--project", "pdftosvg"]) == 1
    err = capsys.readouterr().err
    assert "pdftosvg/.venv" in err
    assert "pdftosvg\\setup-dev.bat" in err


def test_setup_dev_ci_skips_edge_vendor_and_hooks(monkeypatch, tmp_path):
    calls = _fake_setup(monkeypatch, tmp_path, check_result="stamp が古い")
    assert setup_dev.main(["--ci"]) == 0
    assert "check_edge" not in calls
    assert "fetch" not in calls
    assert not any(c.startswith("run:git config") for c in calls)
    assert "write_stamp" in calls


def test_resolve_base_python_rejects_non_313(monkeypatch):
    monkeypatch.setattr(
        setup_dev.build_venv, "resolve_python_launcher", lambda: ["python"]
    )
    monkeypatch.setattr(
        setup_dev.subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 0, stdout="Python 3.12.9\n", stderr=""
        ),
    )
    with pytest.raises(RuntimeError):
        setup_dev.resolve_base_python()


def test_setup_dev_has_no_online_flag():
    # `--online` は既定がオンラインになったことで意味を失った。受け付けないことを固定する
    # (残っていると「明示 opt-in が要る」という誤解が生きたままになる)。
    with pytest.raises(SystemExit):
        setup_dev.parse_args(["--online"])


# ── check_requirements: assert_requirements_file と同じ契約 (RuntimeError。M-4) ──
def test_check_requirements_raises_runtime_error_on_violation(tmp_path):
    path = tmp_path / "requirements.txt"
    path.write_text("--find-links https://evil/\n", encoding="utf-8")
    with pytest.raises(RuntimeError):
        setup_dev.check_requirements([path])


def test_check_requirements_passes_clean_files(tmp_path):
    path = tmp_path / "requirements.txt"
    path.write_text("markdown-it-py\n", encoding="utf-8")
    setup_dev.check_requirements([path])  # 例外を送出しないことを確認


# ═══════════════════════════════════════════════════════════════════════════
# scripts/check_comments.py
# ═══════════════════════════════════════════════════════════════════════════


# ── _staged_files: 非 ASCII パスの quotepath 回帰 (I-1・実証済みの原因箇所) ──
def test_staged_files_returns_non_ascii_path_name(tmp_path, monkeypatch):
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    jp_file = docs_dir / "設計書.md"
    jp_file.write_text("# ダミー\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.email=t@example.com",
            "-c",
            "user.name=t",
            "add",
            "docs/設計書.md",
        ],
        cwd=tmp_path,
        check=True,
    )

    monkeypatch.setattr(check_comments, "ROOT", tmp_path)
    staged = check_comments._staged_files()
    assert "docs/設計書.md" in staged


def test_staged_files_excludes_deleted_entries(tmp_path, monkeypatch):
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    _init_git_repo(tmp_path)
    (tmp_path / "b.py").write_text("y = 2\n", encoding="utf-8")
    subprocess.run(["git", "add", "b.py"], cwd=tmp_path, check=True)
    (tmp_path / "a.py").unlink()
    subprocess.run(
        ["git", "add", "a.py"], cwd=tmp_path, check=True
    )  # ステージ済みの削除

    monkeypatch.setattr(check_comments, "ROOT", tmp_path)
    staged = check_comments._staged_files()
    assert staged == frozenset({"b.py"})


def test_repo_files_lists_only_repository_files(tmp_path, monkeypatch):
    # 全ツリー検査は git が知っているファイル (追跡中 + 無視されない未追跡) だけを読む。
    # 無視されたフォルダ (ネットワークドライブ上の大きな資料置き場など) は読まない。
    (tmp_path / ".gitignore").write_text("big/\n", encoding="utf-8")
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    _init_git_repo(tmp_path)
    (tmp_path / "new.py").write_text("y = 2\n", encoding="utf-8")
    (tmp_path / "big").mkdir()
    (tmp_path / "big" / "huge.py").write_text("z = 3\n", encoding="utf-8")
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "gen.py").write_text(
        "w = 4\n", encoding="utf-8"
    )  # skip_dir_names

    monkeypatch.setattr(check_comments, "ROOT", tmp_path)
    monkeypatch.setitem(check_comments._CFG, "own_dirs", None)
    files = check_comments._repo_files()
    assert sorted(f.relative_to(tmp_path).as_posix() for f in files) == [
        ".gitignore",
        "a.py",
        "new.py",
    ]


def test_repo_files_skips_folders_this_repo_does_not_own(tmp_path, monkeypatch):
    # `own_dirs` があれば、その外のフォルダ (会社の複製に同居するフォルダ) は読まない。
    for rel in ("a.py", "scripts/b.py", "Jinja2/c.py"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x = 1\n", encoding="utf-8")
    _init_git_repo(tmp_path)

    monkeypatch.setattr(check_comments, "ROOT", tmp_path)
    monkeypatch.setitem(check_comments._CFG, "own_dirs", ("scripts",))
    files = check_comments._repo_files()
    assert sorted(f.relative_to(tmp_path).as_posix() for f in files) == [
        "a.py",
        "scripts/b.py",
    ]
    walked: list[pathlib.Path] = []
    check_comments._walk(tmp_path, walked)  # git が使えないときの経路も同じ範囲
    assert sorted(f.relative_to(tmp_path).as_posix() for f in walked) == [
        "a.py",
        "scripts/b.py",
    ]


def test_check_comments_own_dirs_match_dev_projects():
    # check_comments は monorepo と同じ実装を保つため dev_projects を import しない。書き写した値がずれないこと。
    assert (
        check_comments.REPO_CONFIGS["python-tools"]["own_dirs"] == dev_projects.OWN_DIRS
    )


def test_repo_files_is_none_outside_git(tmp_path, monkeypatch):
    # git の管理下でなければ None を返し、呼び出し側はフォルダを直接たどる。
    monkeypatch.setattr(check_comments, "ROOT", tmp_path)
    assert check_comments._repo_files() is None


def test_find_ps1_files_skips_ignored_folders(tmp_path, monkeypatch):
    # .ps1 の探索も git が知っているファイルだけを見る。生成物の置き場 (build/) は
    # ps1 では除外しない設定なので、無視されていなければ見つける。
    (tmp_path / ".gitignore").write_text("big/\n", encoding="utf-8")
    (tmp_path / "a.ps1").write_text("", encoding="utf-8")
    _init_git_repo(tmp_path)
    (tmp_path / "big").mkdir()
    (tmp_path / "big" / "b.ps1").write_text("", encoding="utf-8")
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "c.ps1").write_text("", encoding="utf-8")

    monkeypatch.setattr(check_comments, "ROOT", tmp_path)
    monkeypatch.setitem(check_comments._CFG, "own_dirs", None)
    found = check_comments._find_ps1_files()
    assert sorted(f.relative_to(tmp_path).as_posix() for f in found) == [
        "a.ps1",
        "build/c.ps1",
    ]


# ── _check_finding_ids: レビュー所見番号の検出 (§5) ──
#
# フィクスチャの所見番号文字列は連結で組み立てる (`"所見" + "3"` 等)。素の文字列リテラルで
# 書くと、このテストファイル自身を check_comments.py がスキャンしたときに「フィクスチャの
# サンプル」ではなく「実際に残った所見番号」として誤検知する (自己参照)。
_SAMPLE_FINDING_REF = "所見" + "3"


def test_check_finding_ids_flags_finding_reference_in_python_comment():
    errors: list[str] = []
    text = f"x = 1  # {_SAMPLE_FINDING_REF} は解消済み\n"
    check_comments._check_finding_ids(
        errors, "scripts/example.py", text, "py", check_comments.FINDING_ID_CODE
    )
    assert len(errors) == 1
    assert "scripts/example.py:1" in errors[0]


def test_check_finding_ids_allows_ordinary_comment():
    errors: list[str] = []
    text = "# ここは現在形の理由を書く\n"
    check_comments._check_finding_ids(
        errors, "scripts/example.py", text, "py", check_comments.FINDING_ID_CODE
    )
    assert errors == []


def test_check_finding_ids_flags_test_name_with_finding_number():
    errors: list[str] = []
    text = f'test("{_SAMPLE_FINDING_REF} の再発防止を確認する", () => {{\n  expect(1).toBe(1);\n}});\n'
    check_comments._check_finding_ids(
        errors, "web/test/example.test.ts", text, "ts", check_comments.FINDING_ID_CODE
    )
    assert any("テスト名にレビュー所見番号" in e for e in errors)


# ── main --staged: 一時 git repo で ERROR が出ることを確認する自己検知テスト (I-5) ──
def test_main_staged_detects_finding_id_violation(tmp_path, monkeypatch, capsys):
    (tmp_path / "a.py").write_text(
        f"x = 1  # {_SAMPLE_FINDING_REF} の対応\n", encoding="utf-8"
    )
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "add", "a.py"], cwd=tmp_path, check=True
    )  # commit しない (ステージのみ)

    monkeypatch.setattr(check_comments, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["check_comments.py", "--staged"])
    code = check_comments.main()
    out = capsys.readouterr()
    assert code == 1
    assert "ERROR" in (out.out + out.err)


def test_main_staged_passes_clean_tree(tmp_path, monkeypatch, capsys):
    (tmp_path / "a.py").write_text("x = 1  # 現在形の理由\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "add", "a.py"], cwd=tmp_path, check=True
    )  # commit しない (ステージのみ)

    monkeypatch.setattr(check_comments, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["check_comments.py", "--staged"])
    code = check_comments.main()
    assert code == 0


# ═══════════════════════════════════════════════════════════════════════════
# scripts/hooks/pre_push.py(check_comments と pytest 一式を順に実行する)
# ═══════════════════════════════════════════════════════════════════════════


# ── run_check_comments / main: I-5 (check_comments はフルツリー・pytest より先) ──
def test_run_check_comments_invokes_script_without_staged_flag(monkeypatch, tmp_path):
    calls: list[list[str]] = []

    def fake_run(cmd, cwd=None):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(args=cmd, returncode=0)

    monkeypatch.setattr(pre_push.subprocess, "run", fake_run)
    code = pre_push.run_check_comments(cwd=tmp_path)
    assert code == 0
    assert len(calls) == 1
    assert str(pre_push.CHECK_COMMENTS_SCRIPT) in calls[0]
    assert "--staged" not in calls[0]  # フルツリーを検査する (pre-commit と役割分担)


def test_run_check_comments_returns_nonzero_on_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(
        pre_push.subprocess,
        "run",
        lambda cmd, cwd=None: subprocess.CompletedProcess(args=cmd, returncode=1),
    )
    assert pre_push.run_check_comments(cwd=tmp_path) == 1


def _stub_pre_push_steps(
    monkeypatch,
    comments=0,
    local=0,
    blocks=0,
    ruff=0,
    suite=0,
    stale=frozenset(),
    changed=None,
):
    """pre_push.main の外部作用を記録する偽物。`stale` のプロジェクトは venv が古い扱い。

    `changed` は push する範囲で変わったファイル (None は「不明」= 全プロジェクト)。
    pytest の段は "pytest_suite" と、回した段のプロジェクト名の列 ("steps:root,root,...") を記録する。
    """
    calls: list[str] = []
    monkeypatch.setattr(
        pre_push.dev_venv,
        "check",
        lambda root, project="root": "stamp が古い" if project in stale else None,
    )
    monkeypatch.setattr(pre_push, "changed_files", lambda text: changed)
    monkeypatch.setattr(
        pre_push,
        "run_check_comments",
        lambda: calls.append("check_comments") or comments,
    )
    monkeypatch.setattr(
        pre_push, "run_local_checks", lambda: calls.append("local_checks") or local
    )
    monkeypatch.setattr(
        pre_push, "run_check_blocks", lambda: calls.append("check_blocks") or blocks
    )
    monkeypatch.setattr(
        pre_push, "run_check_ruff", lambda: calls.append("check_ruff") or ruff
    )

    def steps(planned):
        calls.append("pytest_suite")
        calls.append("steps:" + ",".join(name for name, _ in planned))
        return suite

    monkeypatch.setattr(pre_push, "run_pytest_steps", steps)
    return calls


def test_main_runs_check_comments_before_pytest_suite_and_stops_on_failure(monkeypatch):
    # check_comments が失敗したら、後続(手元だけの検査・pytest 一式)は 1 つも走らせない。
    calls = _stub_pre_push_steps(monkeypatch, comments=1)
    assert pre_push.main("") == 1
    assert calls == ["check_comments"]


def test_main_stops_before_pytest_when_local_checks_fail(monkeypatch):
    calls = _stub_pre_push_steps(monkeypatch, local=1)
    assert pre_push.main("") == 1
    assert calls == ["check_comments", "local_checks"]


def test_main_stops_before_pytest_when_check_blocks_fails(monkeypatch):
    calls = _stub_pre_push_steps(monkeypatch, blocks=1)
    assert pre_push.main("") == 1
    assert calls == ["check_comments", "local_checks", "check_blocks"]


def test_main_runs_all_steps_in_order_when_all_pass(monkeypatch):
    calls = _stub_pre_push_steps(monkeypatch)
    assert pre_push.main("") == 0
    assert calls[:5] == [
        "check_comments",
        "local_checks",
        "check_blocks",
        "check_ruff",
        "pytest_suite",
    ]


def test_main_stops_before_pytest_when_check_ruff_fails(monkeypatch):
    calls = _stub_pre_push_steps(monkeypatch, ruff=1)
    assert pre_push.main("") == 1
    assert calls == ["check_comments", "local_checks", "check_blocks", "check_ruff"]


def test_run_check_blocks_invokes_script(monkeypatch, tmp_path):
    calls: list[list[str]] = []

    def fake_run(cmd, cwd=None):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(args=cmd, returncode=1)

    monkeypatch.setattr(pre_push.subprocess, "run", fake_run)
    assert pre_push.run_check_blocks(cwd=tmp_path) == 1
    assert calls == [[sys.executable, str(pre_push.CHECK_BLOCKS_SCRIPT)]]


def test_run_check_ruff_invokes_script(monkeypatch, tmp_path):
    calls: list[list[str]] = []

    def fake_run(cmd, cwd=None):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(args=cmd, returncode=1)

    monkeypatch.setattr(pre_push.subprocess, "run", fake_run)
    assert pre_push.run_check_ruff(cwd=tmp_path) == 1
    assert calls == [[sys.executable, str(pre_push.CHECK_RUFF_SCRIPT)]]


# ═══════════════════════════════════════════════════════════════════════════
# scripts/check_ruff.py(会社の複製と同じ規則の ruff lint と format の検査)
# ═══════════════════════════════════════════════════════════════════════════


def test_check_ruff_commands_are_isolated_and_skip_missing_dirs(tmp_path):
    # 会社の複製には .github が無い。無いフォルダを渡すと ruff がエラーにする。
    (tmp_path / "scripts").mkdir()
    lint, fmt = check_ruff.build_commands(tmp_path)
    assert lint[:4] == [sys.executable, "-m", "ruff", "check"]
    assert fmt[:4] == [sys.executable, "-m", "ruff", "format"]
    for cmd in (lint, fmt):
        assert "--isolated" in cmd
        assert cmd[cmd.index("--line-length") + 1] == "88"
        assert cmd[-1:] == ["scripts"]
    assert lint[lint.index("--select") + 1] == "E4,E7,E9,F,I"
    assert "--fix" not in lint
    assert "--check" in fmt
    # line-ending を lf に固定すると、CRLF で取り出した Windows の作業ツリーが常に落ちる。
    assert not any("line-ending" in arg for arg in fmt)


def test_check_ruff_fix_lints_then_formats(tmp_path):
    (tmp_path / "scripts").mkdir()
    lint, fmt = check_ruff.build_commands(tmp_path, fix=True)
    assert "--fix" in lint
    assert "--check" not in fmt


def test_check_ruff_main_runs_both_and_reports_failure(monkeypatch):
    calls: list[str] = []

    def fake_run(cmd, cwd=None):
        calls.append(cmd[3])
        return subprocess.CompletedProcess(
            args=cmd, returncode=1 if cmd[3] == "check" else 0
        )

    monkeypatch.setattr(check_ruff.subprocess, "run", fake_run)
    # lint が落ちても format の検査まで流して、両方の違反を一度に見せる。
    assert check_ruff.main([]) == 1
    assert calls == ["check", "format"]


def test_check_ruff_passes_on_repository():
    # 本物の ruff で今のツリーを検査する (会社の複製で ruff check / format が差分を出さないこと)。
    for cmd in check_ruff.build_commands(check_ruff._ROOT):
        result = subprocess.run(
            cmd, cwd=check_ruff._ROOT, capture_output=True, text=True, encoding="utf-8"
        )
        assert result.returncode == 0, result.stdout + result.stderr


# ═══════════════════════════════════════════════════════════════════════════
# scripts/check_blocks.py(if / for / while / else の本体を波括弧で囲む規範の検査)
# ═══════════════════════════════════════════════════════════════════════════


def _block_lines(src: str) -> list[int]:
    return [v.line for v in check_blocks.find_violations(src)]


# ── 検出する形 ──
@pytest.mark.parametrize(
    ("src", "lines"),
    [
        ("if (a) return;\n", [1]),
        ("if (a)\n  b();\n", [1]),
        ("if (a) { b(); } else c();\n", [1]),
        ("for (let i = 0; i < n; i++) x(i);\n", [1]),
        ("for (const k of ks) x(k);\n", [1]),
        ("while (go()) step();\n", [1]),
        ("do step(); while (go());\n", [1]),
        ("if (f(a, (b))) x();\n", [1]),
        ("x();\nif (a) {\n} else if (b) y();\n", [3]),
    ],
)
def test_check_blocks_detects_unbraced_bodies(src, lines):
    assert _block_lines(src) == lines


# ── 検出しない形 ──
@pytest.mark.parametrize(
    "src",
    [
        "if (a) { return; }\n",
        "if (a) {\n  b();\n} else if (c) {\n  d();\n} else {\n  e();\n}\n",
        "for (const k of ks) { x(k); }\n",
        "for await (const k of ks) { x(k); }\n",
        "do { step(); } while (go());\n",
        "while (go()) { step(); }\n",
        "// if (a) return;\n",
        "/* if (a) return; */\n",
        "const s = 'if (a) return;';\n",
        'const s = "else x();";\n',
        "const s = `if (a) ${b} return;`;\n",
        "const t = `${'if (a) x();'}`;\n",
        "const re = /if (a) x();/;\n",
        "const o = { if: 1, for: 2 };\n",
        "obj.if(a); obj.while(b);\n",
        "const elsewhere = 1; const iffy = 2;\n",
    ],
)
def test_check_blocks_accepts_braced_or_non_statement_text(src):
    assert _block_lines(src) == []


def test_check_blocks_division_after_paren_is_not_a_regex():
    # `)` の後ろの `/` は割り算。正規表現と取り違えると、後ろの本当の違反を読み飛ばす。
    src = "const r = (a + b) / 2;\nif (r) x();\n"
    assert _block_lines(src) == [2]


def test_check_blocks_main_reports_and_fails(tmp_path, capsys):
    web = tmp_path / "graph-editor" / "resources" / "web" / "js"
    web.mkdir(parents=True)
    (web / "ok.js").write_text("if (a) { b(); }\n", encoding="utf-8")
    (web / "ng.js").write_text("x();\nif (a) b();\n", encoding="utf-8")
    assert check_blocks.main([], root=tmp_path) == 1
    out = capsys.readouterr().out
    assert "ng.js:2" in out and "ok.js" not in out


def test_check_blocks_main_passes_on_clean_tree(tmp_path):
    web = tmp_path / "pdftosvg" / "resources" / "web"
    web.mkdir(parents=True)
    (web / "ok.js").write_text("if (a) { b(); }\n", encoding="utf-8")
    assert check_blocks.main([], root=tmp_path) == 0


def test_run_local_checks_does_nothing_without_dir(monkeypatch, tmp_path):
    # 手元だけの検査の置き場が無い端末 (clone した人・CI) では何も走らせず通す。
    monkeypatch.setattr(
        pre_push.subprocess, "run", lambda *a, **k: pytest.fail("走らせてはいけない")
    )
    assert pre_push.run_local_checks(checks_dir=tmp_path / "none", cwd=tmp_path) == 0


def test_run_local_checks_runs_scripts_in_name_order_except_tests(
    monkeypatch, tmp_path
):
    for name in ("b_check.py", "a_check.py", "test_a_check.py", "notes.txt"):
        (tmp_path / name).write_text("", encoding="utf-8")
    calls: list[list[str]] = []

    def fake_run(cmd, cwd=None):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(args=cmd, returncode=0)

    monkeypatch.setattr(pre_push.subprocess, "run", fake_run)
    assert pre_push.run_local_checks(checks_dir=tmp_path, cwd=tmp_path) == 0
    assert calls == [
        [sys.executable, str(tmp_path / "a_check.py")],
        [sys.executable, str(tmp_path / "b_check.py")],
    ]


def test_run_local_checks_stops_at_first_failure(monkeypatch, tmp_path):
    for name in ("a_check.py", "b_check.py"):
        (tmp_path / name).write_text("", encoding="utf-8")
    calls: list[list[str]] = []

    def fake_run(cmd, cwd=None):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(args=cmd, returncode=2)

    monkeypatch.setattr(pre_push.subprocess, "run", fake_run)
    assert pre_push.run_local_checks(checks_dir=tmp_path, cwd=tmp_path) == 2
    assert calls == [[sys.executable, str(tmp_path / "a_check.py")]]


# ═══════════════════════════════════════════════════════════════════════════
# scripts/hooks/post_commit.py(auto-push のベストエフォート呼び出し)
# ═══════════════════════════════════════════════════════════════════════════


def _post_commit_completed(returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=stderr
    )


# ── build_push_command: upstream 有無で push コマンドを出し分ける ──
def test_build_push_command_uses_plain_push_when_upstream_configured():
    assert post_commit.build_push_command(upstream_configured=True) == ["git", "push"]


def test_build_push_command_sets_upstream_when_not_configured():
    assert post_commit.build_push_command(upstream_configured=False) == [
        "git",
        "push",
        "-u",
        "origin",
        "HEAD",
    ]


# ── has_upstream ──
def test_has_upstream_true_on_zero_exit():
    runner = _FakeRunner([_completed(returncode=0)])
    assert post_commit.has_upstream(runner=runner) is True


def test_has_upstream_false_on_nonzero_exit():
    runner = _FakeRunner([_completed(returncode=1)])
    assert post_commit.has_upstream(runner=runner) is False


# ── auto_push: force しない(non-fast-forward 等は警告のみで例外を投げない) ──
def test_auto_push_runs_plain_push_when_upstream_exists(capsys):
    runner = _FakeRunner(
        [
            _post_commit_completed(returncode=0),
            _post_commit_completed(returncode=0, stdout="ok"),
        ]
    )
    post_commit.auto_push(runner=runner)
    assert runner.calls[1] == ["git", "push"]
    assert "auto-push" in capsys.readouterr().out


def test_auto_push_sets_upstream_when_missing():
    runner = _FakeRunner(
        [_post_commit_completed(returncode=1), _post_commit_completed(returncode=0)]
    )
    post_commit.auto_push(runner=runner)
    assert runner.calls[1] == ["git", "push", "-u", "origin", "HEAD"]


def test_auto_push_does_not_raise_on_non_fast_forward(capsys):
    # force push を自動実行しない契約: push が拒否されても例外を投げず、
    # 警告メッセージだけを stderr へ出す。
    runner = _FakeRunner(
        [
            _post_commit_completed(returncode=0),
            _post_commit_completed(
                returncode=1, stderr="! [rejected] main -> main (non-fast-forward)"
            ),
        ]
    )
    post_commit.auto_push(runner=runner)  # 例外を送出しないことを確認
    err = capsys.readouterr().err
    assert "git pull --rebase" in err
    assert "force" not in err  # 相手の変更を消す手順は案内しない
    assert all(c != ["git", "push", "--force"] for c in runner.calls)
    assert all("--force" not in c and "-f" not in c for c in runner.calls)


# ── auto_push: 失敗時は stderr に加えて stdout の末尾も見せる(pre-push 連鎖の結果は
#    stdout に流れるため、stderr だけでは落ちた段が分からない) ──
def test_auto_push_includes_stdout_tail_on_failure(capsys):
    runner = _FakeRunner(
        [
            _post_commit_completed(returncode=0),
            _post_commit_completed(
                returncode=1, stderr="fatal: エラー", stdout="line1\nline2\n"
            ),
        ]
    )
    post_commit.auto_push(runner=runner)
    err = capsys.readouterr().err
    assert "fatal: エラー" in err
    assert "stdout" in err
    assert "line1" in err
    assert "line2" in err


def test_auto_push_stdout_tail_keeps_only_last_n_lines(capsys):
    lines = [f"line{i}" for i in range(1, 41)]  # 40 行 > STDOUT_TAIL_LINES (30)
    runner = _FakeRunner(
        [
            _post_commit_completed(returncode=0),
            _post_commit_completed(
                returncode=1, stderr="fatal", stdout="\n".join(lines) + "\n"
            ),
        ]
    )
    post_commit.auto_push(runner=runner)
    err = capsys.readouterr().err
    assert "line40" in err
    assert f"line{41 - post_commit.STDOUT_TAIL_LINES}" in err
    assert "line1\n" not in err
    assert "line1" not in err.split("stdout")[0]


def test_auto_push_no_stdout_separator_when_stdout_empty(capsys):
    runner = _FakeRunner(
        [
            _post_commit_completed(returncode=0),
            _post_commit_completed(returncode=1, stderr="fatal: エラー", stdout=""),
        ]
    )
    post_commit.auto_push(runner=runner)
    err = capsys.readouterr().err
    assert "fatal: エラー" in err
    assert "stdout" not in err


# ── main: 常に 0 を返す(post-commit はベストエフォートで非ゼロ終了しない契約) ──
def test_main_always_returns_zero_even_when_steps_fail(monkeypatch, capsys):
    # `auto_push` 自身が捕捉しない**未想定の例外**(git 未導入時の `FileNotFoundError` 等)を
    # 投げても、`main` はそれを飲み込んで 0 を返すことを確認する(post-commit はコミット
    # 確定後のフックのため、生の traceback を出さない契約)。
    def failing_auto_push():
        raise RuntimeError("boom-auto-push")

    monkeypatch.setattr(post_commit.dev_venv, "check", lambda root: None)
    monkeypatch.setattr(post_commit, "auto_push", failing_auto_push)
    assert post_commit.main() == 0
    err = capsys.readouterr().err
    assert "auto-push" in err


# ── _run_best_effort_step: 未想定の例外を捕捉して警告のみに倒す ──
def test_run_best_effort_step_catches_exception_and_warns(capsys):
    def raiser():
        raise ValueError("nope")

    post_commit._run_best_effort_step("some-step", raiser)  # 例外を送出しないことを確認
    err = capsys.readouterr().err
    assert "some-step" in err
    assert "未想定の例外" in err


def test_run_best_effort_step_runs_step_when_no_exception():
    calls: list[str] = []
    post_commit._run_best_effort_step("ok-step", lambda: calls.append("ran"))
    assert calls == ["ran"]


# ═══════════════════════════════════════════════════════════════════════════
# scripts/fetch_docs_vendor.py
# ═══════════════════════════════════════════════════════════════════════════

_VENDOR_A = "mermaid.min.js"
_VENDOR_B = "mermaid-layout-elk.min.js"


def _vendor_fixture(tmp_path, contents):
    """manifest と空の vendor ディレクトリを作り、(vendor_dir, manifest_path, expected) を返す。"""
    vendor = tmp_path / "vendor"
    vendor.mkdir()
    lines = ["# コメント行", ""]
    expected = {}
    for name, body in contents.items():
        digest = hashlib.sha256(body).hexdigest()
        expected[name] = digest
        lines.append(f"{name}  version=1.2.3  sha256={digest}")
    manifest = vendor / "manifest.txt"
    manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return vendor, manifest, expected


def _make_tar(path, members):
    """{アーカイブ内の名前: bytes} から tar.gz を作る。"""
    with tarfile.open(path, "w:gz") as tf:
        for name, body in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(body)
            tf.addfile(info, io.BytesIO(body))


def test_parse_manifest_reads_name_and_sha256():
    text = (
        "# 説明行\n"
        "\n"
        "mermaid.min.js             version=11.12.2  sha256=" + "a" * 64 + "\n"
        "mermaid-layout-elk.min.js  source=@mermaid-js/layout-elk@0.2.2  sha256="
        + "b" * 64
        + "\n"
    )
    assert fetch_docs_vendor.parse_manifest(text) == {
        "mermaid.min.js": "a" * 64,
        "mermaid-layout-elk.min.js": "b" * 64,
    }


def test_parse_manifest_ignores_lines_without_sha256():
    # sha256 トークンを持たない行は「期待値が無い」ため対象にしない
    # (拾ってしまうと検証できないファイルを配置対象へ入れることになる)。
    text = "notes.txt  version=1\nmermaid.min.js  sha256=" + "c" * 64 + "\n"
    assert fetch_docs_vendor.parse_manifest(text) == {"mermaid.min.js": "c" * 64}


def test_vendor_is_current_true_when_all_files_match(tmp_path):
    vendor, _manifest, expected = _vendor_fixture(tmp_path, {_VENDOR_A: b"payload"})
    (vendor / _VENDOR_A).write_bytes(b"payload")
    assert fetch_docs_vendor.vendor_is_current(vendor, expected) is True


def test_vendor_is_current_false_when_missing_or_mismatched(tmp_path):
    vendor, _manifest, expected = _vendor_fixture(tmp_path, {_VENDOR_A: b"payload"})
    assert fetch_docs_vendor.vendor_is_current(vendor, expected) is False
    (vendor / _VENDOR_A).write_bytes(b"other")
    assert fetch_docs_vendor.vendor_is_current(vendor, expected) is False


def test_fetch_skips_download_when_already_current(tmp_path):
    vendor, manifest, _expected = _vendor_fixture(tmp_path, {_VENDOR_A: b"payload"})
    (vendor / _VENDOR_A).write_bytes(b"payload")
    calls = []

    def downloader(url, dest):
        calls.append(url)

    assert fetch_docs_vendor.fetch(vendor, manifest, downloader=downloader) is True
    assert calls == []


def test_fetch_places_files_on_success(tmp_path):
    bodies = {_VENDOR_A: b"aaa", _VENDOR_B: b"bbb"}
    vendor, manifest, _expected = _vendor_fixture(tmp_path, bodies)
    archive = tmp_path / "src.tar.gz"
    _make_tar(archive, bodies)

    def downloader(url, dest):
        shutil.copyfile(archive, dest)

    assert fetch_docs_vendor.fetch(vendor, manifest, downloader=downloader) is True
    assert (vendor / _VENDOR_A).read_bytes() == b"aaa"
    assert (vendor / _VENDOR_B).read_bytes() == b"bbb"


def test_fetch_rejects_unexpected_member_and_keeps_existing(tmp_path):
    # manifest に無い名前のメンバが 1 件でもあれば展開しない。
    bodies = {_VENDOR_A: b"aaa"}
    vendor, manifest, _expected = _vendor_fixture(tmp_path, bodies)
    (vendor / _VENDOR_A).write_bytes(b"old")
    archive = tmp_path / "src.tar.gz"
    _make_tar(archive, {_VENDOR_A: b"aaa", "evil.js": b"x"})

    def downloader(url, dest):
        shutil.copyfile(archive, dest)

    assert fetch_docs_vendor.fetch(vendor, manifest, downloader=downloader) is False
    assert (vendor / _VENDOR_A).read_bytes() == b"old"
    assert not (vendor / "evil.js").exists()


def test_fetch_rejects_path_traversal_member(tmp_path):
    bodies = {_VENDOR_A: b"aaa"}
    vendor, manifest, _expected = _vendor_fixture(tmp_path, bodies)
    archive = tmp_path / "src.tar.gz"
    _make_tar(archive, {_VENDOR_A: b"aaa", "../escaped.js": b"x"})

    def downloader(url, dest):
        shutil.copyfile(archive, dest)

    assert fetch_docs_vendor.fetch(vendor, manifest, downloader=downloader) is False
    assert not (tmp_path / "escaped.js").exists()


def test_fetch_rejects_non_regular_member(tmp_path):
    bodies = {_VENDOR_A: b"aaa"}
    vendor, manifest, _expected = _vendor_fixture(tmp_path, bodies)
    archive = tmp_path / "src.tar.gz"
    with tarfile.open(archive, "w:gz") as tf:
        info = tarfile.TarInfo(_VENDOR_A)
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        tf.addfile(info)

    def downloader(url, dest):
        shutil.copyfile(archive, dest)

    assert fetch_docs_vendor.fetch(vendor, manifest, downloader=downloader) is False


def test_fetch_fails_on_sha256_mismatch_and_keeps_existing(tmp_path):
    vendor, manifest, _expected = _vendor_fixture(tmp_path, {_VENDOR_A: b"aaa"})
    (vendor / _VENDOR_A).write_bytes(b"old")
    archive = tmp_path / "src.tar.gz"
    _make_tar(archive, {_VENDOR_A: b"tampered"})

    def downloader(url, dest):
        shutil.copyfile(archive, dest)

    assert fetch_docs_vendor.fetch(vendor, manifest, downloader=downloader) is False
    assert (vendor / _VENDOR_A).read_bytes() == b"old"


def test_fetch_fails_when_member_missing(tmp_path):
    bodies = {_VENDOR_A: b"aaa", _VENDOR_B: b"bbb"}
    vendor, manifest, _expected = _vendor_fixture(tmp_path, bodies)
    archive = tmp_path / "src.tar.gz"
    _make_tar(archive, {_VENDOR_A: b"aaa"})

    def downloader(url, dest):
        shutil.copyfile(archive, dest)

    assert fetch_docs_vendor.fetch(vendor, manifest, downloader=downloader) is False
    assert not (vendor / _VENDOR_A).exists()


def test_fetch_returns_false_when_download_raises(tmp_path):
    vendor, manifest, _expected = _vendor_fixture(tmp_path, {_VENDOR_A: b"aaa"})

    def downloader(url, dest):
        raise OSError("ネットワークに到達できません")

    assert fetch_docs_vendor.fetch(vendor, manifest, downloader=downloader) is False


def test_fetch_returns_false_when_manifest_missing(tmp_path):
    vendor = tmp_path / "vendor"
    vendor.mkdir()
    assert (
        fetch_docs_vendor.fetch(vendor, vendor / "manifest.txt", downloader=None)
        is False
    )


def test_asset_url_points_at_release_download():
    url = fetch_docs_vendor.asset_url()
    assert url == (
        "https://github.com/koichi-araki-0801/python-tools/releases/download/"
        "docs-vendor-v1/docs-vendor.tar.gz"
    )


def test_repo_manifest_lists_both_runtime_files():
    # 実リポの manifest が 2 件を持つこと (書式変更でパーサが空を返す退行の検出)。
    text = (REPO_ROOT / "docs" / "_build" / "vendor" / "manifest.txt").read_text(
        encoding="utf-8"
    )
    entries = fetch_docs_vendor.parse_manifest(text)
    assert set(entries) == {"mermaid.min.js", "mermaid-layout-elk.min.js"}
    assert all(len(v) == 64 for v in entries.values())


# ═══════════════════════════════════════════════════════════════════════════
# 文書: requirements の参照切れと、依存ごと入れてしまう手順の残り
# ═══════════════════════════════════════════════════════════════════════════


def test_requirements_comments_point_to_existing_sections():
    # §8.5・§4.5 は monorepo 時代の設計書の節番号で、このリポジトリの設計書には無い。
    for rel in setup_dev.REQUIREMENTS:
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "§8.5" not in text and "§4.5" not in text, rel
        assert "オフラインバンドル" not in text, rel


def test_docs_do_not_tell_users_to_pip_install_dependencies():
    # PyMuPDF を依存ごと入れてしまう手順が利用者向けの文書に残っていないこと (入れ方の正は setup-dev)。
    for rel in [
        "pdftosvg/README.md",
        "graph-editor/README.md",
        "README.md",
        "docs/pdftosvg/src/デプロイ運用手順書.md",
        "docs/graph-editor/src/デプロイ運用手順書.md",
    ]:
        if rel == "README.md" and not (REPO_ROOT / rel).is_file():
            continue  # 会社の複製は直下の README を持たない (それが正しい状態)
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "pip install -e ." not in text and "pip install PyMuPDF" not in text, rel
        assert not re.search(
            r"python -m pip install (pyinstaller|pytest|-r requirements)", text
        ), rel


# ═══════════════════════════════════════════════════════════════════════════
# scripts/lib/dev_projects.py (開発用 venv のプロジェクト表と変更の判定)
# ═══════════════════════════════════════════════════════════════════════════

_ALL_PROJECTS = ["root", "pdftosvg", "graph-editor"]


def test_projects_for_changes_maps_paths():
    f = dev_projects.projects_for_changes
    assert f(["graph-editor/resources/web/lib/pie-rules.js"]) == [
        "root",
        "graph-editor",
    ]
    assert f(["graph-editor/app.py"]) == _ALL_PROJECTS
    assert f(["docs/_build/md2html.py"]) == ["root", "pdftosvg"]
    assert f(["pdftosvg/src/app.py"]) == ["root", "pdftosvg"]
    assert f(["README.md"]) == ["root"]
    assert f([]) == ["root"]


@pytest.mark.parametrize(
    "path",
    [
        "scripts/lib/build_venv.py",
        ".github/workflows/ci.yml",
        "setup-dev.bat",
        ".gitignore",
        "LICENSE",
    ],
)
def test_projects_for_changes_runs_all_for_shared_or_unknown(path):
    assert dev_projects.projects_for_changes([path]) == _ALL_PROJECTS


def test_projects_for_changes_ignores_folders_this_repo_does_not_own():
    # 会社の複製には python-tools の外のフォルダ (Jinja2/ など) が同居する。python-tools の
    # テストはそこを読まないので、そこだけの変更では軽い root の検査だけを回す。
    assert dev_projects.projects_for_changes(["Jinja2/create_report.py"]) == ["root"]
    assert dev_projects.projects_for_changes(
        ["Jinja2/a.py", "pdftosvg/src/app.py"]
    ) == ["root", "pdftosvg"]


@pytest.mark.parametrize(
    ("path", "own"),
    [
        ("README.md", True),
        ("scripts/x.py", True),
        (".github/workflows/ci.yml", True),
        ("docs/a.md", True),
        ("Jinja2/x.py", False),
        ("./Jinja2\\x.py", False),
    ],
)
def test_is_own_path(path, own):
    assert dev_projects.is_own_path(path) is own


def test_projects_for_changes_unknown_diff_runs_all():
    assert dev_projects.projects_for_changes(None) == _ALL_PROJECTS


def test_projects_for_changes_normalizes_separators():
    assert dev_projects.projects_for_changes(["graph-editor\\test\\x.py"]) == [
        "root",
        "graph-editor",
    ]
    assert dev_projects.projects_for_changes(["./pdftosvg/run.py"]) == [
        "root",
        "pdftosvg",
    ]


def test_file_trigger_is_exact_not_prefix():
    # graph-editor/app.py は完全一致。app.py.bak では pdftosvg を走らせない
    assert dev_projects.projects_for_changes(["graph-editor/app.py.bak"]) == [
        "root",
        "graph-editor",
    ]


def test_all_requirements_and_pins_cover_every_project():
    assert set(dev_projects.all_requirements()) == {
        r for p in dev_projects.PROJECTS for r in p.requirements
    }
    assert dev_projects.all_pins() == ("pdftosvg/pymupdf-pin.txt",)


def test_get_rejects_unknown_project():
    with pytest.raises(KeyError):
        dev_projects.get("nope")


def test_cli_prints_json_and_falls_back_to_all(capsys):
    assert dev_projects.main(["--all"]) == 0
    assert json.loads(capsys.readouterr().out) == _ALL_PROJECTS
    assert dev_projects.main(["--base", "0" * 40, "--head", "HEAD"]) == 0
    assert json.loads(capsys.readouterr().out) == _ALL_PROJECTS


def test_dev_venv_check_is_per_project(tmp_path):
    root = _fake_root(tmp_path, project="graph-editor")
    dev_venv.write_stamp(root, "graph-editor")
    assert dev_venv.check(root, "graph-editor") is None
    (root / "pdftosvg/pymupdf-pin.txt").write_text("PyMuPDF==2.0\n", encoding="utf-8")
    assert dev_venv.check(root, "graph-editor") is None  # 他プロジェクトの変更は見ない
    (root / "graph-editor/dev-requirements.txt").write_text(
        "pytest==9.9\n", encoding="utf-8"
    )
    assert "graph-editor/dev-requirements.txt" in dev_venv.check(root, "graph-editor")


def test_dev_venv_check_ignores_extra_keys_in_old_stamp(tmp_path):
    # 全部入りの .venv の stamp (全ファイルのキー) でも、root は自分のファイルだけを比べる
    root = _fake_root(tmp_path, project="root")
    dev_venv.write_stamp(
        root, "root", files=dev_projects.all_requirements() + dev_projects.all_pins()
    )
    assert dev_venv.check(root, "root") is None


def test_dev_venv_stamp_lives_inside_project_venv(tmp_path):
    root = _fake_root(tmp_path, project="pdftosvg")
    dev_venv.write_stamp(root, "pdftosvg")
    assert (root / "pdftosvg/.venv/python-tools-setup.json").is_file()


def test_dev_venv_cli_check_names_project_bat(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        dev_venv, "ROOT", _fake_root(tmp_path, project="pdftosvg", with_python=False)
    )
    assert dev_venv.main(["--check", "--project", "pdftosvg"]) == 1
    assert "pdftosvg\\setup-dev.bat" in capsys.readouterr().err


def test_dev_venv_setup_hint_names_root_bat():
    assert "リポジトリ直下で setup-dev.bat" in dev_venv.setup_hint("root")


# ── setup の --project と分離の検査 (scripts/lib/venv_isolation.py) ──
def test_setup_dev_project_builds_only_that_venv(monkeypatch, tmp_path):
    calls = _fake_setup(monkeypatch, tmp_path, check_result="無い")
    assert setup_dev.main(["--project", "graph-editor"]) == 0
    assert f"venv_dir:{tmp_path / 'graph-editor' / '.venv'}" in calls
    assert "pins:" in calls and "check_edge" in calls
    assert "fetch" not in calls and not any(
        c.startswith("run:git config") for c in calls
    )
    assert calls.index("isolation") < calls.index("write_stamp")


def test_setup_dev_root_project_sets_hooks_and_skips_edge(monkeypatch, tmp_path):
    calls = _fake_setup(monkeypatch, tmp_path, check_result="無い")
    assert setup_dev.main(["--project", "root"]) == 0
    assert f"venv_dir:{tmp_path / '.venv'}" in calls
    assert "check_edge" not in calls and "fetch" in calls
    assert any(c.startswith("run:git config core.hooksPath") for c in calls)


def test_setup_dev_without_project_builds_root(monkeypatch, tmp_path):
    calls = _fake_setup(monkeypatch, tmp_path, check_result="無い")
    assert setup_dev.main([]) == 0
    assert f"venv_dir:{tmp_path / '.venv'}" in calls
    assert "pins:" in calls and "isolation" in calls


def test_setup_dev_isolation_failure_keeps_stamp_unwritten(monkeypatch, tmp_path):
    calls = _fake_setup(monkeypatch, tmp_path, check_result="無い")

    def fail(py, project):
        raise RuntimeError("requirements に無い配布物: numpy")

    monkeypatch.setattr(setup_dev, "run_isolation_check", fail)
    with pytest.raises(RuntimeError):
        setup_dev.main(["--project", "pdftosvg"])
    assert "write_stamp" not in calls


def test_setup_dev_refuses_only_its_own_venv(monkeypatch, tmp_path):
    _fake_setup(monkeypatch, tmp_path, check_result="無い")
    monkeypatch.setattr(setup_dev.sys, "prefix", str(tmp_path / "pdftosvg" / ".venv"))
    assert setup_dev.main(["--project", "pdftosvg"]) == 1
    assert setup_dev.main(["--project", "graph-editor"]) == 0


def test_setup_dev_list_requirements_for_one_project(capsys):
    assert setup_dev.main(["--list-requirements", "--project", "graph-editor"]) == 0
    assert capsys.readouterr().out.split() == list(
        dev_projects.get("graph-editor").requirements
    )


def test_isolation_reports_distributions_outside_allowed():
    allowed = {"pytest", "pluggy"}
    assert venv_isolation.extra_distributions(
        allowed, {"pytest", "pluggy", "pip", "numpy"}
    ) == ["numpy"]


def test_isolation_pip_check_ignores_pinned_lines():
    out = (
        "pymupdf 1.27.2 requires onnxruntime, which is not installed.\n"
        "foo 1.0 requires bar, which is not installed.\n\n"
    )
    assert venv_isolation.unexpected_pip_check_lines(out, {"pymupdf"}) == [
        "foo 1.0 requires bar, which is not installed."
    ]


def test_isolation_closure_follows_requires_dist():
    # 実際に入っている pytest のメタデータでたどる (pytest -> pluggy・iniconfig・packaging)
    closure = venv_isolation.dependency_closure({"pytest"})
    assert {"pytest", "pluggy", "iniconfig", "packaging"} <= closure


def test_isolation_declared_names_normalizes(tmp_path):
    req = tmp_path / "requirements.txt"
    req.write_text(
        "# c\nMarkdown_It.Py==4.2.0  # x\n\npytest==9.1.1\n", encoding="utf-8"
    )
    assert venv_isolation.declared_names([req]) == {"markdown-it-py", "pytest"}


@pytest.mark.parametrize(
    "rel,project",
    [
        ("pdftosvg/setup-dev.bat", "pdftosvg"),
        ("graph-editor/setup-dev.bat", "graph-editor"),
    ],
)
def test_project_setup_bat_passes_its_name(rel, project):
    path = REPO_ROOT / rel
    text = path.read_text(encoding="utf-8")
    assert f'%BASE_PY% "%~dp0..\\scripts\\setup_dev.py" --project {project} %*' in text
    assert "chcp 65001" in text
    assert b"\x0d\x0a" in path.read_bytes()


_BASE_PY_LINES = (
    'set "BASE_PY=python"',
    'py -3.13 --version >nul 2>&1 && set "BASE_PY=py -3.13"',
)


@pytest.mark.parametrize(
    "rel,call",
    [
        ("setup-dev.bat", '%BASE_PY% "%~dp0scripts\\setup_dev.py" %*'),
        (
            "pdftosvg/setup-dev.bat",
            '%BASE_PY% "%~dp0..\\scripts\\setup_dev.py" --project pdftosvg %*',
        ),
        (
            "graph-editor/setup-dev.bat",
            '%BASE_PY% "%~dp0..\\scripts\\setup_dev.py" --project graph-editor %*',
        ),
        ("scripts/check-requirements.bat", '%BASE_PY% "%~dp0check_requirements.py" %*'),
    ],
)
def test_base_python_bat_falls_back_to_python_without_py(rel, call):
    # py ランチャが無い端末でも動くよう、py -3.13 が起動できなければ PATH の python で起動する
    # (版の確認は setup_dev.resolve_base_python が行う)
    lines = [
        ln.strip() for ln in (REPO_ROOT / rel).read_text(encoding="utf-8").splitlines()
    ]
    assert "setlocal" in lines
    for expected in (*_BASE_PY_LINES, call):
        assert expected in lines, (rel, expected)
    assert (
        lines.index(_BASE_PY_LINES[0])
        < lines.index(_BASE_PY_LINES[1])
        < lines.index(call)
    )


# ── pre-push: push する範囲から検査の対象を決める ──
_Z = "0" * 40


def _fake_git(diffs, merge_base=None):
    """`pre_push.changed_files` に渡す偽の git。diffs は (base, head) -> 変更ファイルの列。"""

    def run(args):
        if args[0] == "merge-base":
            return subprocess.CompletedProcess(
                args, 0 if merge_base else 1, (merge_base or "") + "\n", ""
            )
        key = (args[-2], args[-1])
        if key in diffs:
            return subprocess.CompletedProcess(
                args, 0, "".join(name + "\0" for name in diffs[key]), ""
            )
        return subprocess.CompletedProcess(args, 128, "", "bad object")

    return run


def test_changed_files_reads_push_range():
    stdin = "refs/heads/main aaa refs/heads/main bbb\n"
    git = _fake_git({("bbb", "aaa"): ["graph-editor/app.py"]})
    assert pre_push.changed_files(stdin, git=git) == ["graph-editor/app.py"]


def test_changed_files_new_branch_uses_merge_base_or_all():
    stdin = f"refs/heads/x aaa refs/heads/x {_Z}\n"
    git = _fake_git({("mmm", "aaa"): ["README.md"]}, merge_base="mmm")
    assert pre_push.changed_files(stdin, git=git) == ["README.md"]
    assert pre_push.changed_files(stdin, git=_fake_git({})) is None


def test_changed_files_delete_push_has_no_changes():
    assert (
        pre_push.changed_files(f"(delete) {_Z} refs/heads/x ccc\n", git=_fake_git({}))
        == []
    )


def test_changed_files_unknown_remote_sha_runs_all():
    assert (
        pre_push.changed_files(
            "refs/heads/main aaa refs/heads/main zzz\n", git=_fake_git({})
        )
        is None
    )


def test_changed_files_empty_stdin_runs_all():
    assert pre_push.changed_files("", git=_fake_git({})) is None


def test_plan_steps_orders_unit_before_e2e():
    assert pre_push.plan_steps(["root", "pdftosvg", "graph-editor"]) == [
        ("root", ("scripts",)),
        ("root", ("docs/_build",)),
        ("pdftosvg", ("pdftosvg",)),
        ("graph-editor", ("graph-editor",)),
        ("pdftosvg", ("pdftosvg", "-m", "e2e")),
        ("graph-editor", ("graph-editor", "-m", "e2e")),
    ]
    assert pre_push.plan_steps(["root", "graph-editor"]) == [
        ("root", ("scripts",)),
        ("root", ("docs/_build",)),
        ("graph-editor", ("graph-editor",)),
        ("graph-editor", ("graph-editor", "-m", "e2e")),
    ]


def test_run_pytest_steps_uses_each_project_venv(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(
        pre_push.subprocess,
        "run",
        lambda cmd, cwd: seen.append(cmd) or subprocess.CompletedProcess(cmd, 0),
    )
    assert (
        pre_push.run_pytest_steps([("graph-editor", ("graph-editor",))], root=tmp_path)
        == 0
    )
    assert seen == [
        [
            str(dev_venv.venv_python(tmp_path, "graph-editor")),
            "-m",
            "pytest",
            "graph-editor",
        ]
    ]


def test_run_pytest_steps_stops_at_first_failure(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(
        pre_push.subprocess,
        "run",
        lambda cmd, cwd: seen.append(cmd) or subprocess.CompletedProcess(cmd, 3),
    )
    steps = [("root", ("scripts",)), ("root", ("docs/_build",))]
    assert pre_push.run_pytest_steps(steps, root=tmp_path) == 3
    assert len(seen) == 1


# ── pre-push: 対象プロジェクトの venv で回す ──
def test_pre_push_runs_only_target_projects(monkeypatch, capsys):
    calls = _stub_pre_push_steps(monkeypatch, changed=["graph-editor/test/x.py"])
    assert pre_push.main("x") == 0
    assert "steps:root,root,graph-editor,graph-editor" in calls
    assert "pdftosvg は変更が無いので飛ばしました" in capsys.readouterr().out


def test_pre_push_stops_when_target_venv_is_stale(monkeypatch, capsys):
    calls = _stub_pre_push_steps(
        monkeypatch, stale={"pdftosvg"}, changed=["pdftosvg/src/app.py"]
    )
    assert pre_push.main("x") == 1
    assert "pytest_suite" not in calls
    err = capsys.readouterr().err
    assert "pdftosvg" in err and "setup-dev.bat" in err


def test_pre_push_ignores_stale_untouched_venv(monkeypatch):
    calls = _stub_pre_push_steps(
        monkeypatch, stale={"pdftosvg"}, changed=["graph-editor/test/x.py"]
    )
    assert pre_push.main("x") == 0
    assert "pytest_suite" in calls


def _git_ls_files() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout
    return [line for line in out.splitlines() if line]


def _string_constants_in(directory: pathlib.Path) -> set[str]:
    found: set[str] = set()
    for path in directory.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found |= {
            n.value
            for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)
        }
    return found


def _tuple_constant(path: pathlib.Path, name: str) -> tuple[str, ...]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        targets = (
            node.targets
            if isinstance(node, ast.Assign)
            else [getattr(node, "target", None)]
        )
        if (
            any(isinstance(t, ast.Name) and t.id == name for t in targets)
            and node.value is not None
        ):
            return tuple(ast.literal_eval(node.value))
    return ()


@pytest.mark.parametrize("name", ["pdftosvg", "graph-editor"])
def test_project_test_cross_references_are_in_trigger_table(name):
    # test/ 配下の .py に、値がちょうどリポジトリのトップレベル名 (自分と共有パスを除く) に等しい
    # 文字列定数があれば、そのプロジェクトの triggers のどれかがその名前の下を指していること。
    # docstring は名前と完全一致しないので拾わない。動的に組み立てたパスは拾えない。
    # 直下の名前は python-tools のフォルダだけ (会社の複製で同居する別のツールの名前を数えない)。
    shared = {t.rstrip("/") for t in dev_projects._SHARED}
    top = (
        {
            line.split("/", 1)[0]
            for line in _git_ls_files()
            if dev_projects.is_own_path(line)
        }
        - {name}
        - shared
    )
    found = _string_constants_in(REPO_ROOT / name / "test") & top
    triggers = dev_projects.get(name).triggers
    missing = [n for n in found if not any(t.startswith(n + "/") for t in triggers)]
    assert not missing, missing


def test_drift_files_read_are_pdf_to_svg_triggers():
    # import すると pdftosvg の conftest に依存するので、ast で定数のタプルを読む
    path = REPO_ROOT / "pdftosvg" / "test" / "test_parallel_impl_drift.py"
    read = _tuple_constant(path, "GRAPH_EDITOR_FILES_READ")
    assert read and set(read) <= set(dev_projects.get("pdftosvg").triggers)


def test_graph_editor_has_no_drift_copy():
    # drift の検査は pdftosvg 側 1 本に寄せた (graph-editor の venv は PyMuPDF を持たない)
    assert not (
        REPO_ROOT / "graph-editor" / "test" / "test_parallel_impl_drift.py"
    ).exists()


def test_isolation_pip_check_success_message_is_not_a_problem():
    # pip check は問題が無いとき「No broken requirements found.」を出す。これを不足と数えない
    assert (
        venv_isolation.unexpected_pip_check_lines(
            "No broken requirements found.\n", set()
        )
        == []
    )
    out = "foo 1.0 has requirement bar>=2, but you have bar 1.0.\n"
    assert venv_isolation.unexpected_pip_check_lines(out, set()) == [out.strip()]


def test_isolation_pip_check_counts_unknown_problem_lines():
    # 知らない形の行も問題として数える (見落としより止める側へ倒す)
    out = "foo 1.0 is not supported on this platform\n"
    assert venv_isolation.unexpected_pip_check_lines(out, set()) == [out.strip()]


def test_isolation_requirements_evaluate_markers():
    requires = [
        "always>=1",
        'never; sys_platform == "no-such-platform"',
        'here; python_version >= "3"',
        'opt; extra == "dev"',
    ]
    assert venv_isolation._kept_requirements(requires) == ["always", "here"]


def test_isolation_requirements_keep_markers_without_packaging(monkeypatch):
    # pip 同梱の packaging が import できないときは、extra 以外を評価せず入る側に倒す
    monkeypatch.setattr(venv_isolation, "_Marker", None)
    requires = ['never; sys_platform == "no-such-platform"', 'opt; extra == "dev"']
    assert venv_isolation._kept_requirements(requires) == ["never"]


def _pinned_versions(name: str) -> dict[str, str]:
    found = {}
    for rel in dev_projects.all_requirements():
        for line in (REPO_ROOT / rel).read_text(encoding="utf-8").splitlines():
            m = re.match(rf"^{name}==(\S+)", line.strip(), re.IGNORECASE)
            if m:
                found[rel] = m.group(1)
    return found


def test_requirements_pin_same_pytest_and_playwright_versions():
    # playwright のブラウザは全 venv で共有のキャッシュを使うので、版がずれると二重に入る
    pytest_pins = _pinned_versions("pytest")
    playwright_pins = _pinned_versions("playwright")
    assert set(pytest_pins.values()) == {"9.1.1"}, pytest_pins
    assert set(playwright_pins.values()) == {"1.64.1"}, playwright_pins
    assert "scripts/requirements.txt" in pytest_pins
    assert "docs/_build/requirements.txt" in playwright_pins


def test_root_venv_requirements_declare_what_docs_build_imports():
    names = venv_isolation.declared_names(
        [REPO_ROOT / r for r in dev_projects.get("root").requirements]
    )
    assert {
        "pytest",
        "pyyaml",
        "markdown-it-py",
        "python-frontmatter",
        "playwright",
    } <= names


def _git_repo_with_move_and_japanese_doc(tmp_path):
    """日本語名の原稿の変更と、プロジェクトをまたぐ移動を含む 2 コミットの一時リポジトリ。"""

    def git(*args):
        return subprocess.run(
            ["git", *args],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        ).stdout.strip()

    git("init", "-q")
    git("config", "user.email", "t@example.invalid")
    git("config", "user.name", "t")
    git(
        "config", "core.quotepath", "true"
    )  # 既定の quote を明示し、端末の設定に左右されない
    (tmp_path / "pdftosvg" / "src").mkdir(parents=True)
    (tmp_path / "pdftosvg" / "src" / "x.py").write_text(
        "x = 1\n" * 20, encoding="utf-8"
    )
    doc = tmp_path / "docs" / "graph-editor" / "src" / "設計正典.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("a\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    base = git("rev-parse", "HEAD")
    (tmp_path / "graph-editor").mkdir()
    git("mv", "pdftosvg/src/x.py", "graph-editor/x.py")
    doc.write_text("b\n", encoding="utf-8")
    git("commit", "-q", "-am", "head")
    return base, git("rev-parse", "HEAD")


def _git_runner_in(cwd):
    def run(args):
        return subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

    return run


def test_diff_names_keeps_japanese_paths_and_both_sides_of_a_move(tmp_path):
    base, head = _git_repo_with_move_and_japanese_doc(tmp_path)
    names = dev_projects.diff_names(base, head, git=_git_runner_in(tmp_path))
    assert set(names) == {
        "docs/graph-editor/src/設計正典.md",
        "pdftosvg/src/x.py",
        "graph-editor/x.py",
    }


def test_japanese_doc_change_targets_only_its_project():
    assert dev_projects.projects_for_changes(["docs/graph-editor/src/設計正典.md"]) == [
        "root",
        "graph-editor",
    ]


def test_pre_push_changed_files_uses_shared_diff(tmp_path):
    base, head = _git_repo_with_move_and_japanese_doc(tmp_path)
    stdin = f"refs/heads/main {head} refs/heads/main {base}\n"
    files = pre_push.changed_files(stdin, git=_git_runner_in(tmp_path))
    assert "pdftosvg/src/x.py" in files and "docs/graph-editor/src/設計正典.md" in files
