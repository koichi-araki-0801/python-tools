@echo off
chcp 65001 >nul
rem 同梱の capture_screens.py を実行する(引数はそのまま転送)。PdfToSvg の操作手順書向けスクショ取得。
rem 依存を使うのでリポジトリ直下の .venv の Python で起動する。.venv が無い・古いときは
rem setup-dev を案内して止める(グローバルの Python へは戻らない)。
set "VENV_PY=%~dp0..\..\..\.venv\Scripts\python.exe"
if not exist "%VENV_PY%" (
    echo [エラー] .venv がありません。リポジトリ直下で setup-dev.bat を実行してください。
    pause
    exit /b 1
)
"%VENV_PY%" "%~dp0..\..\..\scripts\lib\dev_venv.py" --check || (
    pause
    exit /b 1
)
"%VENV_PY%" "%~dp0capture_screens.py" %*
exit /b %ERRORLEVEL%
