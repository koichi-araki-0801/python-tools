@echo off
chcp 65001 >nul
rem 同梱の check_requirements.py を py -3.13 で実行する(引数はそのまま転送)。
rem 手動で requirements を検査する入口。.venv を作る前に使うので py -3.13 で動かす。
rem -Path 付きの形は、monorepo 側の docs\_build\build_all.bat が呼ぶ形と揃えて保つ。
py -3.13 "%~dp0check_requirements.py" %*
exit /b %ERRORLEVEL%
