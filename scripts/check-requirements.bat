@echo off
chcp 65001 >nul
rem 同梱の check_requirements.py を venv の外の Python で実行する(引数はそのまま転送)。
rem 手動で requirements を検査する入口。.venv を作る前に使うので venv の外の Python で動かす。
rem py ランチャ (py -3.13) が起動できなければ PATH の python で起動する (標準ライブラリだけで動く)。
rem -Path 付きの形は、monorepo 側の docs\_build\build_all.bat が呼ぶ形と揃えて保つ。
setlocal
set "BASE_PY=python"
py -3.13 --version >nul 2>&1 && set "BASE_PY=py -3.13"
%BASE_PY% "%~dp0check_requirements.py" %*
exit /b %ERRORLEVEL%
