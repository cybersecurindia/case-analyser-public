@echo off
setlocal EnableExtensions
REM ======================================================================
REM  Case Analyser - one-time setup for Windows 10/11 (64-bit)
REM  Installs (if missing): Python 3.12, Tesseract OCR, 7-Zip  (via winget)
REM  Then: Python virtual environment + libraries, OCR language data.
REM  Safe to run again at any time.
REM ======================================================================
cd /d "%~dp0"
set "WINGET_ARGS=-e --silent --accept-source-agreements --accept-package-agreements"
set "NEED_REOPEN="

echo.
echo [1/5] Checking Python...
python --version >nul 2>&1
if errorlevel 1 (
  echo   Python not found - installing Python 3.12 with winget...
  winget install --id Python.Python.3.12 %WINGET_ARGS%
  set "NEED_REOPEN=1"
)

echo [2/5] Checking Tesseract OCR...
set "TESS="
where tesseract >nul 2>&1 && set "TESS=1"
if exist "%ProgramFiles%\Tesseract-OCR\tesseract.exe" set "TESS=1"
if exist "%LocalAppData%\Programs\Tesseract-OCR\tesseract.exe" set "TESS=1"
if not defined TESS (
  echo   Tesseract not found - installing with winget...
  winget install --id UB-Mannheim.TesseractOCR %WINGET_ARGS%
) else (
  echo   OK
)

echo [3/5] Checking 7-Zip (RAR, CAB, ISO and other archives)...
set "SZ="
where 7z >nul 2>&1 && set "SZ=1"
if exist "%ProgramFiles%\7-Zip\7z.exe" set "SZ=1"
if not defined SZ (
  echo   7-Zip not found - installing with winget...
  winget install --id 7zip.7zip %WINGET_ARGS%
) else (
  echo   OK
)

if defined NEED_REOPEN (
  echo.
  echo Python was just installed. Close this window, open a NEW terminal and run setup.bat again.
  exit /b 0
)

echo [4/5] Python environment and libraries...
REM A half-created .venv (interrupted earlier run) is removed and rebuilt.
if exist .venv if not exist .venv\Scripts\python.exe rmdir /s /q .venv
if exist .venv\Scripts\python.exe (
  .venv\Scripts\python.exe -m pip --version >nul 2>&1 || rmdir /s /q .venv
)
if not exist .venv (
  echo   creating virtual environment (may take a minute while antivirus scans it)...
  python -m venv --without-pip .venv || (echo ERROR: could not create virtual environment & exit /b 1)
)
.venv\Scripts\python.exe -m pip --version >nul 2>&1
if errorlevel 1 (
  echo   installing pip into the environment...
  curl.exe -sSfL -o "%TEMP%\get-pip.py" https://bootstrap.pypa.io/get-pip.py
  if exist "%TEMP%\get-pip.py" (
    .venv\Scripts\python.exe "%TEMP%\get-pip.py" --no-warn-script-location
  ) else (
    .venv\Scripts\python.exe -m ensurepip --upgrade --default-pip
  )
)
.venv\Scripts\python.exe -m pip --version >nul 2>&1 || (echo ERROR: pip could not be installed - see docs\WINDOWS_SETUP.md & exit /b 1)
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip >nul
pip install -r requirements.txt || (echo ERROR: pip install failed & exit /b 1)

echo [5/5] OCR language data (English + Hindi)...
if not exist tools\tessdata mkdir tools\tessdata
for %%L in (eng hin osd) do call :getlang %%L
goto :afterlang
:getlang
set "TD=tools\tessdata\%1.traineddata"
if exist "%TD%" for %%S in ("%TD%") do if %%~zS LSS 100000 del "%TD%"
if not exist "%TD%" (
  echo   downloading %1.traineddata
  curl.exe -sSfL -o "%TD%" "https://raw.githubusercontent.com/tesseract-ocr/tessdata/main/%1.traineddata" || echo   WARNING: download of %1 failed
  if exist "%TD%" for %%S in ("%TD%") do if %%~zS LSS 100000 (del "%TD%" & echo   WARNING: %1 download incomplete, removed)
)
exit /b 0
:afterlang

echo.
echo ---------------- Capability check ----------------
python -m analyser.extract.ocr
python -c "from analyser.api.routes.system import _archives as a; r=a(); r.pop('tools',None); print('Archives:', ', '.join(k for k,v in r.items() if v)); print('Missing :', ', '.join(k for k,v in r.items() if not v) or 'none')"
echo --------------------------------------------------
echo.
echo Setup complete. Run start.bat to launch Case Analyser.
endlocal
