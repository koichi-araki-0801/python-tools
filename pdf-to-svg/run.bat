@echo off
chcp 65001 >nul
rem pushd にする理由: cmd.exe は UNC パスをカレントディレクトリにできず、`cd /d` は
rem 黙って C:\Windows のまま続行して後続の相対パス実行 (run.py) が即死する。
rem pushd は UNC を一時ドライブレターへ自動マップする。
pushd "%~dp0" || (
    echo [エラー] フォルダへ移動できません: %~dp0
    pause
    exit /b 1
)
title PdfToSvg 起動

rem 依存(PyMuPDF など)を使うので pdf-to-svg の開発用 venv (pdf-to-svg\.venv) の Python で起動する
rem (裸の python は WindowsApps の未導入エイリアスに化ける端末がある)。venv が無い・古いときは
rem pdf-to-svg\setup-dev.bat を案内して止める(グローバルの Python へは戻らない)。
set "VENV_PY=%~dp0.venv\Scripts\python.exe"
if not exist "%VENV_PY%" (
    echo [エラー] pdf-to-svg\.venv がありません。pdf-to-svg\setup-dev.bat を実行してください。
    pause
    exit /b 1
)
"%VENV_PY%" "%~dp0..\scripts\lib\dev_venv.py" --check --project pdf-to-svg || (
    pause
    exit /b 1
)
echo PdfToSvg を起動します...
"%VENV_PY%" run.py

if errorlevel 1 (
    echo.
    echo [エラー] 起動に失敗しました。
    echo 依存が未導入の場合は、pdf-to-svg\setup-dev.bat を実行してください。
    pause
)
