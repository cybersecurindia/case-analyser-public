@echo off
REM Case Analyser - one-time setup on Windows (needs Python 3.11+ on PATH)
cd /d %~dp0
if not exist .venv (
  python -m venv .venv || (echo Python 3.11+ is required: https://www.python.org/downloads/ & exit /b 1)
)
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt || exit /b 1
echo.
echo Setup complete. Run start.bat to launch Case Analyser.
