@echo off
chcp 65001 >nul
rem 同梱の build_all.py を実行する(引数はそのまま転送)。全原稿から閲覧用 HTML(手引き/設計)を一括生成する。
rem 依存(PyYAML / markdown-it-py / python-frontmatter)は setup-dev が .venv へ入れる(ここでは pip を呼ばない)。
rem 依存を使うのでリポジトリ直下の .venv (scripts と docs/_build の開発用 venv) の Python で起動する。.venv が無い・古いときは
rem setup-dev を案内して止める(グローバルの Python へは戻らない)。
set "VENV_PY=%~dp0..\..\.venv\Scripts\python.exe"
if not exist "%VENV_PY%" (
    echo [エラー] .venv がありません。リポジトリ直下で setup-dev.bat を実行してください。
    pause
    exit /b 1
)
"%VENV_PY%" "%~dp0..\..\scripts\lib\dev_venv.py" --check || (
    pause
    exit /b 1
)
"%VENV_PY%" "%~dp0build_all.py" %*
exit /b %ERRORLEVEL%
