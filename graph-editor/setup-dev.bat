@echo off
chcp 65001 >nul
rem graph-editor の開発用 venv (graph-editor\.venv) を作る。同梱の scripts\setup_dev.py を py -3.13 で実行する(引数はそのまま転送)。
py -3.13 "%~dp0..\scripts\setup_dev.py" --project graph-editor %*
exit /b %ERRORLEVEL%
