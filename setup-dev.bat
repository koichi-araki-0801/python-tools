@echo off
chcp 65001 >nul
rem 直下の開発用 venv (.venv) を作る。同梱の scripts\setup_dev.py を venv の外の Python で実行する(引数はそのまま転送)。
rem py ランチャ (py -3.13) が起動できなければ PATH の python で起動する。3.13 系かどうかは
rem setup_dev.py が確かめる。
setlocal
set "BASE_PY=python"
py -3.13 --version >nul 2>&1 && set "BASE_PY=py -3.13"
%BASE_PY% "%~dp0scripts\setup_dev.py" %*
exit /b %ERRORLEVEL%
