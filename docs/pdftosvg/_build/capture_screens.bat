@echo off
chcp 65001 >nul
rem 同梱の capture_screens.py を実行する(引数はそのまま転送)。PdfToSvg の操作手順書向けスクショ取得。
rem PyMuPDF と pdftosvg の src を使うので pdftosvg の開発用 venv (pdftosvg\.venv) の Python で
rem 起動する。venv が無い・古いときは pdftosvg\setup-dev.bat を案内して止める(グローバルの Python
rem へは戻らない)。
set "VENV_PY=%~dp0..\..\..\pdftosvg\.venv\Scripts\python.exe"
if not exist "%VENV_PY%" (
    echo [エラー] pdftosvg\.venv がありません。pdftosvg\setup-dev.bat を実行してください。
    pause
    exit /b 1
)
"%VENV_PY%" "%~dp0..\..\..\scripts\lib\dev_venv.py" --check --project pdftosvg || (
    pause
    exit /b 1
)
"%VENV_PY%" "%~dp0capture_screens.py" %*
exit /b %ERRORLEVEL%
