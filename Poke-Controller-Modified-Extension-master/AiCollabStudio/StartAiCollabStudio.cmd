@echo off
setlocal
rem AI 共同開発スタジオ。引数で作業フォルダーを渡せる（無ければ settings.json の default_workspace）
set "PY=%~dp0..\.venv314\Scripts\pythonw.exe"
if not exist "%PY%" set "PY=pythonw"
start "AI Collab Studio" "%PY%" "%~dp0studio.py" %*
endlocal
