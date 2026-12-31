@echo off
cd /d "%~dp0"
rem Build LanSync.exe from the newest lansync_v*.py in this folder
set SRC=
for /f "delims=" %%F in ('dir /b /o-d lansync_v*.py 2^>nul') do if not defined SRC set SRC=%%F
if defined SRC goto found
if exist lansync.py set SRC=lansync.py
if defined SRC goto found
echo No lansync_v*.py or lansync.py found in this folder.
pause
exit /b 1
:found
echo Building from %SRC%
python --version >nul 2>&1
if errorlevel 1 goto usepy
set PY=python
goto check
:usepy
set PY=py
:check
%PY% -m pip show pyinstaller >nul 2>&1
if not errorlevel 1 goto build
echo Installing PyInstaller...
%PY% -m pip install pyinstaller
if errorlevel 1 goto fail
:build
%PY% -m PyInstaller --onefile --windowed --name LanSync --icon lansync.ico "%SRC%"
if errorlevel 1 goto fail
copy /y dist\LanSync.exe LanSync.exe
echo.
echo Done: LanSync.exe built from %SRC%
pause
exit /b 0
:fail
echo.
echo Build failed. Check the messages above.
pause
exit /b 1
