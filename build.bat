@echo off
setlocal EnableExtensions
REM ==========================================================================================
REM  Arcanix MIRA - build the Windows desktop applications and installer
REM
REM    build.bat [/noui] [/noinstaller] [/clean]
REM
REM  Output:
REM    dist\CaseAnalyser-Setup-<version>.exe       installer (Inno Setup)
REM    dist\CaseAnalyser-Portable-<version>.zip    portable folder (unzip, run CaseProcessor.exe)
REM
REM  Steps: Python build environment (build\venv) - icons - web UI (if Node.js is present) - portable
REM  Tesseract OCR (+eng/hin/osd language data) and 7-Zip into build\tools - PyInstaller (packaging\
REM  case_analyser.spec) - self-test of the frozen build - portable zip - WebView2 bootstrapper - Inno Setup.
REM  Prerequisites: Windows 10/11 x64, Python 3.12 or 3.13 (py launcher or python on PATH), internet access.
REM  Installed automatically if missing (winget): Inno Setup 6, and - only when no copy is found - Tesseract.
REM ==========================================================================================
cd /d "%~dp0"
set "ROOT=%CD%"
set "BUILD=%ROOT%\build"
set "VENV=%BUILD%\venv"
set "TOOLS=%BUILD%\tools"
set "REDIST=%BUILD%\redist"
set "PYI_DIST=%BUILD%\pyinstaller\dist"
set "APPDIR=%PYI_DIST%\CaseAnalyser"
set "OUT=%ROOT%\dist"
set "WINGET_ARGS=-e --silent --accept-source-agreements --accept-package-agreements"
REM download locations - update here when newer versions are released
set "SEVENZIP_MSI_URL=https://www.7-zip.org/a/7z2409-x64.msi"
set "TESS_SETUP_URL=https://github.com/UB-Mannheim/tesseract/releases/download/v5.4.0.20240606/tesseract-ocr-w64-setup-5.4.0.20240606.exe"
set "TESSDATA_URL=https://raw.githubusercontent.com/tesseract-ocr/tessdata/main"
set "WEBVIEW2_URL=https://go.microsoft.com/fwlink/p/?LinkId=2124703"

set "OPT_NOUI="
set "OPT_NOINSTALLER="
set "OPT_CLEAN="
:parseargs
if "%~1"=="" goto :argsdone
if /i "%~1"=="/noui" set "OPT_NOUI=1"
if /i "%~1"=="/noinstaller" set "OPT_NOINSTALLER=1"
if /i "%~1"=="/clean" set "OPT_CLEAN=1"
shift
goto :parseargs
:argsdone

REM ---------------------------------------------------------------- version
set "VERSION=0.0.0"
for /f "tokens=2 delims==" %%v in ('findstr /b /c:"TOOL_VERSION" analyser\core\case.py') do set "VERSION=%%v"
set "VERSION=%VERSION: =%"
set "VERSION=%VERSION:"=%"
echo.
echo ==================== Arcanix MIRA %VERSION% - Windows build ====================

if defined OPT_CLEAN (
  echo Removing previous build output...
  if exist "%BUILD%\pyinstaller" rmdir /s /q "%BUILD%\pyinstaller"
  if exist "%VENV%" rmdir /s /q "%VENV%"
)
if not exist "%BUILD%" mkdir "%BUILD%"
if not exist "%OUT%" mkdir "%OUT%"

REM ---------------------------------------------------------------- 1. Python
echo.
echo [1/9] Python build environment
set "STEP=Python 3.12/3.13 not found - install it: winget install -e --id Python.Python.3.12"
set "PY="
py -3.13 -c "import sys" >nul 2>&1 && set "PY=py -3.13"
if not defined PY py -3.12 -c "import sys" >nul 2>&1 && set "PY=py -3.12"
if not defined PY python -c "import sys; sys.exit(0 if sys.version_info[:2] in ((3,12),(3,13)) else 1)" >nul 2>&1 && set "PY=python"
if not defined PY goto :fail
echo   using: %PY%
if exist "%VENV%" if not exist "%VENV%\Scripts\python.exe" rmdir /s /q "%VENV%"
if exist "%VENV%\Scripts\python.exe" goto :venvok
echo   creating build\venv - may take a minute while antivirus scans it...
set "STEP=could not create the virtual environment build\venv"
%PY% -m venv --without-pip "%VENV%"
if errorlevel 1 goto :fail
:venvok
set "VPY=%VENV%\Scripts\python.exe"
"%VPY%" -m pip --version >nul 2>&1
if not errorlevel 1 goto :pipok
echo   installing pip...
curl.exe -sSfL -o "%BUILD%\get-pip.py" https://bootstrap.pypa.io/get-pip.py
if exist "%BUILD%\get-pip.py" "%VPY%" "%BUILD%\get-pip.py" --no-warn-script-location
"%VPY%" -m pip --version >nul 2>&1
if errorlevel 1 "%VPY%" -m ensurepip --upgrade --default-pip
set "STEP=pip could not be installed into build\venv"
"%VPY%" -m pip --version >nul 2>&1
if errorlevel 1 goto :fail
:pipok
set "STEP=pip install of requirements.txt / PyInstaller failed"
"%VPY%" -m pip install --disable-pip-version-check -q --upgrade pip
"%VPY%" -m pip install --disable-pip-version-check -r requirements.txt "pyinstaller>=6.10"
if errorlevel 1 goto :fail
set "STEP=pywebview / pythonnet not importable in build\venv"
"%VPY%" -c "import webview, clr_loader, pythonnet; print('  pywebview', webview.__version__ if hasattr(webview, '__version__') else 'ok')"
if errorlevel 1 goto :fail

REM ---------------------------------------------------------------- 2. icons
echo.
echo [2/9] Icons and launch splash (Arcanix MIRA branding)
if exist packaging\branding\mira-process.ico if exist packaging\branding\mira-examine.ico if exist packaging\branding\mira-setup.ico if exist packaging\branding\splash-process.png if exist packaging\branding\splash-examine.png goto :iconsok
set "STEP=branding generation failed"
"%VPY%" tools\branding\make_branding.py
if errorlevel 1 goto :fail
:iconsok
echo   packaging\branding OK

REM ---------------------------------------------------------------- 3. web UI
echo.
echo [3/9] Web UI
if defined OPT_NOUI goto :uiskip
where npm >nul 2>&1
if errorlevel 1 goto :uinonpm
pushd web
set "STEP=npm install / npm run build failed in web\"
if exist node_modules goto :uibuild
call npm ci --no-audit --no-fund
if errorlevel 1 call npm install --no-audit --no-fund
if errorlevel 1 (popd & goto :fail)
:uibuild
call npm run build
if errorlevel 1 (popd & goto :fail)
popd
goto :uicheck
:uinonpm
echo   Node.js not found - using the UI already built in analyser\api\static
goto :uicheck
:uiskip
echo   skipped (/noui) - using analyser\api\static
:uicheck
set "STEP=the web UI is not built: analyser\api\static\examine.html missing - install Node.js LTS (winget install -e --id OpenJS.NodeJS.LTS) and re-run"
if not exist analyser\api\static\examine.html if not exist analyser\api\static\index.html goto :fail
if not exist analyser\api\static\process.html echo   WARNING: analyser\api\static\process.html missing - MIRA Process UI not built

REM ---------------------------------------------------------------- 4. Tesseract
echo.
echo [4/9] Tesseract OCR (portable copy in build\tools\Tesseract-OCR)
if not exist "%TOOLS%" mkdir "%TOOLS%"
if exist "%TOOLS%\Tesseract-OCR\tesseract.exe" goto :tessdata
set "TESS_SRC="
if exist "%ProgramFiles%\Tesseract-OCR\tesseract.exe" set "TESS_SRC=%ProgramFiles%\Tesseract-OCR"
if not defined TESS_SRC if exist "%LocalAppData%\Programs\Tesseract-OCR\tesseract.exe" set "TESS_SRC=%LocalAppData%\Programs\Tesseract-OCR"
if defined TESS_SRC goto :tesscopy
echo   no installed Tesseract found - installing with winget (UB-Mannheim build, may ask for permission)...
winget install --id UB-Mannheim.TesseractOCR %WINGET_ARGS%
if exist "%ProgramFiles%\Tesseract-OCR\tesseract.exe" set "TESS_SRC=%ProgramFiles%\Tesseract-OCR"
if defined TESS_SRC goto :tesscopy
echo   winget unavailable/failed - downloading the installer and installing silently into build\tools...
set "STEP=Tesseract download failed: %TESS_SETUP_URL%"
curl.exe -sSfL -o "%BUILD%\tesseract-setup.exe" "%TESS_SETUP_URL%"
if errorlevel 1 goto :fail
set "STEP=Tesseract silent install into build\tools\Tesseract-OCR failed"
start "" /wait "%BUILD%\tesseract-setup.exe" /S /D=%TOOLS%\Tesseract-OCR
if not exist "%TOOLS%\Tesseract-OCR\tesseract.exe" goto :fail
goto :tessdata
:tesscopy
echo   copying %TESS_SRC%
REM everything except the language packs (only eng, hin and osd are bundled - see below)
robocopy "%TESS_SRC%" "%TOOLS%\Tesseract-OCR" /E /NFL /NDL /NJH /NJS /NP /XD tessdata /XF unins*.* >nul
if errorlevel 8 goto :failrobo
robocopy "%TESS_SRC%\tessdata" "%TOOLS%\Tesseract-OCR\tessdata" /E /NFL /NDL /NJH /NJS /NP /XF *.traineddata >nul
if errorlevel 8 goto :failrobo
:tessdata
if not exist "%TOOLS%\Tesseract-OCR\tessdata" mkdir "%TOOLS%\Tesseract-OCR\tessdata"
for %%L in (eng hin osd) do call :getlang %%L
set "STEP=OCR language data incomplete (eng/hin) in build\tools\Tesseract-OCR\tessdata"
if not exist "%TOOLS%\Tesseract-OCR\tessdata\eng.traineddata" goto :fail
if not exist "%TOOLS%\Tesseract-OCR\tessdata\hin.traineddata" goto :fail
set "TESSDATA_PREFIX=%TOOLS%\Tesseract-OCR\tessdata"
"%TOOLS%\Tesseract-OCR\tesseract.exe" --list-langs
set "TESSDATA_PREFIX="
set "STEP=the bundled tesseract.exe does not run"
"%TOOLS%\Tesseract-OCR\tesseract.exe" --version >nul 2>&1
if errorlevel 1 goto :fail

REM ---------------------------------------------------------------- 5. 7-Zip
echo.
echo [5/9] 7-Zip (portable copy in build\tools\7-Zip)
if exist "%TOOLS%\7-Zip\7z.exe" if exist "%TOOLS%\7-Zip\7z.dll" goto :szok
if not exist "%TOOLS%\7-Zip" mkdir "%TOOLS%\7-Zip"
set "SZ_SRC="
if exist "%ProgramFiles%\7-Zip\7z.exe" if exist "%ProgramFiles%\7-Zip\7z.dll" set "SZ_SRC=%ProgramFiles%\7-Zip"
if defined SZ_SRC goto :szcopy
echo   no installed 7-Zip found - extracting the official MSI (administrative install, no admin rights needed)...
set "STEP=7-Zip download failed: %SEVENZIP_MSI_URL%"
curl.exe -sSfL -o "%BUILD%\7zip.msi" "%SEVENZIP_MSI_URL%"
if errorlevel 1 goto :fail
if exist "%BUILD%\7zip-msi" rmdir /s /q "%BUILD%\7zip-msi"
set "STEP=7-Zip MSI extraction failed"
start "" /wait msiexec /a "%BUILD%\7zip.msi" /qn TARGETDIR="%BUILD%\7zip-msi"
if not exist "%BUILD%\7zip-msi\Files\7-Zip\7z.exe" goto :fail
set "SZ_SRC=%BUILD%\7zip-msi\Files\7-Zip"
:szcopy
echo   copying %SZ_SRC%
set "STEP=copying 7-Zip failed"
copy /y "%SZ_SRC%\7z.exe" "%TOOLS%\7-Zip\7z.exe" >nul || goto :fail
copy /y "%SZ_SRC%\7z.dll" "%TOOLS%\7-Zip\7z.dll" >nul || goto :fail
if exist "%SZ_SRC%\License.txt" copy /y "%SZ_SRC%\License.txt" "%TOOLS%\7-Zip\License.txt" >nul
:szok
"%TOOLS%\7-Zip\7z.exe" i | findstr /b /c:"7-Zip"
set "STEP=the bundled 7z.exe does not run"
"%TOOLS%\7-Zip\7z.exe" i >nul 2>&1
if errorlevel 1 goto :fail

REM ---------------------------------------------------------------- 6. PyInstaller
echo.
echo [6/9] PyInstaller (packaging\case_analyser.spec)
set "STEP=PyInstaller failed - see the messages above"
if exist "%APPDIR%" rmdir /s /q "%APPDIR%"
"%VPY%" -m PyInstaller --noconfirm --clean --log-level WARN --distpath "%PYI_DIST%" --workpath "%BUILD%\pyinstaller\work" packaging\case_analyser.spec
if errorlevel 1 goto :fail
if not exist "%APPDIR%\CaseProcessor.exe" goto :fail
if not exist "%APPDIR%\CaseExaminer.exe" goto :fail
echo   copying tools into the application folder...
robocopy "%TOOLS%" "%APPDIR%\tools" /E /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 goto :failrobo

REM ---------------------------------------------------------------- 7. self-test
echo.
echo [7/9] Self-test of the frozen build (bundled tools + a small ingest through the worker pool)
if exist "%BUILD%\selftest.json" del "%BUILD%\selftest.json"
start "" /wait "%APPDIR%\CaseProcessor.exe" --self-test "%BUILD%\selftest.json"
set "SELFTEST_RC=%ERRORLEVEL%"
if exist "%BUILD%\selftest.json" type "%BUILD%\selftest.json"
echo.
set "STEP=self-test failed (exit code %SELFTEST_RC%) - see build\selftest.json and %%LOCALAPPDATA%%\CaseAnalyser\logs"
if not exist "%BUILD%\selftest.json" goto :fail
if not "%SELFTEST_RC%"=="0" goto :fail
echo   self-test passed

REM ---------------------------------------------------------------- 8. portable zip
echo.
echo [8/9] Portable zip
set "ZIP=%OUT%\CaseAnalyser-Portable-%VERSION%.zip"
if exist "%ZIP%" del "%ZIP%"
tar.exe -a -c -f "%ZIP%" -C "%PYI_DIST%" CaseAnalyser >nul 2>&1
if exist "%ZIP%" goto :zipok
set "STEP=creating the portable zip failed"
powershell -NoProfile -ExecutionPolicy Bypass -Command "Compress-Archive -Path '%APPDIR%' -DestinationPath '%ZIP%' -Force"
if not exist "%ZIP%" goto :fail
:zipok
echo   %ZIP%

REM ---------------------------------------------------------------- 9. installer
echo.
echo [9/9] Installer (Inno Setup)
if defined OPT_NOINSTALLER goto :skipinstaller
if not exist "%REDIST%" mkdir "%REDIST%"
if exist "%REDIST%\MicrosoftEdgeWebview2Setup.exe" goto :wv2ok
curl.exe -sSfL -o "%REDIST%\MicrosoftEdgeWebview2Setup.exe" "%WEBVIEW2_URL%"
if errorlevel 1 echo   WARNING: WebView2 bootstrapper download failed - the installer will not install WebView2 on old Windows 10 builds
:wv2ok
call :findiscc
if defined ISCC goto :isccok
echo   Inno Setup not found - installing with winget...
winget install --id JRSoftware.InnoSetup %WINGET_ARGS%
call :findiscc
set "STEP=Inno Setup 6 (ISCC.exe) not found - install it: winget install -e --id JRSoftware.InnoSetup"
if not defined ISCC goto :fail
:isccok
echo   using %ISCC%
set "STEP=Inno Setup compilation failed"
"%ISCC%" /Qp /DAppVersion=%VERSION% "/DSourceDir=%APPDIR%" "/DRedistDir=%REDIST%" "/DOutputDir=%OUT%" packaging\installer.iss
if errorlevel 1 goto :fail
if not exist "%OUT%\CaseAnalyser-Setup-%VERSION%.exe" goto :fail
goto :done
:skipinstaller
echo   skipped (/noinstaller)

:done
echo.
echo ==================== BUILD SUCCEEDED ====================
if exist "%OUT%\CaseAnalyser-Setup-%VERSION%.exe" echo   Installer : %OUT%\CaseAnalyser-Setup-%VERSION%.exe
echo   Portable  : %OUT%\CaseAnalyser-Portable-%VERSION%.zip
echo   Folder    : %APPDIR%
echo.
endlocal
exit /b 0

REM ---------------------------------------------------------------- subroutines
:getlang
set "TD=%TOOLS%\Tesseract-OCR\tessdata\%1.traineddata"
if exist "%TD%" for %%S in ("%TD%") do if %%~zS LSS 100000 del "%TD%"
if exist "%TD%" exit /b 0
if exist "tools\tessdata\%1.traineddata" copy /y "tools\tessdata\%1.traineddata" "%TD%" >nul
if exist "%TD%" for %%S in ("%TD%") do if %%~zS LSS 100000 del "%TD%"
if exist "%TD%" exit /b 0
echo   downloading %1.traineddata
curl.exe -sSfL -o "%TD%" "%TESSDATA_URL%/%1.traineddata"
if exist "%TD%" for %%S in ("%TD%") do if %%~zS LSS 100000 del "%TD%"
if not exist "%TD%" echo   WARNING: %1.traineddata could not be downloaded
exit /b 0

:findiscc
set "ISCC="
for /f "delims=" %%I in ('where ISCC.exe 2^>nul') do if not defined ISCC set "ISCC=%%I"
if not defined ISCC if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not defined ISCC if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if not defined ISCC if exist "%LocalAppData%\Programs\Inno Setup 6\ISCC.exe" set "ISCC=%LocalAppData%\Programs\Inno Setup 6\ISCC.exe"
exit /b 0

:failrobo
set "STEP=robocopy failed"
:fail
echo.
echo ==================== BUILD FAILED ====================
echo   %STEP%
echo.
endlocal
exit /b 1
