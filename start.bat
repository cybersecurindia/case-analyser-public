@echo off
REM Case Analyser - start the analyser (UI at http://127.0.0.1:8765)
cd /d %~dp0
call .venv\Scripts\activate.bat
if not exist cases mkdir cases
start "" http://127.0.0.1:8765
python -m analyser serve --workspace cases
