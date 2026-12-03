@echo off
chcp 65001 >nul
rem 同梱の build.py を実行する(引数はそのまま転送。例: build.bat clean)。build.py 自身は標準ライブラリ
rem だけを使い、ビルド用の .venv-build は build_venv がグローバルの Python 3.13 から作る。起動はほかの入口と揃えて
rem pdf-to-svg の開発用 venv (pdf-to-svg\.venv) の Python で行う。
set "VENV_PY=%~dp0..\.venv\Scripts\python.exe"
if not exist "%VENV_PY%" (
    echo [エラー] pdf-to-svg\.venv がありません。pdf-to-svg\setup-dev.bat を実行してください。
    pause
    exit /b 1
)
"%VENV_PY%" "%~dp0..\..\scripts\lib\dev_venv.py" --check --project pdf-to-svg || (
    pause
    exit /b 1
)
"%VENV_PY%" "%~dp0build.py" %*
exit /b %ERRORLEVEL%
