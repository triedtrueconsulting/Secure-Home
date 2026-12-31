@echo off
setlocal
cd /d "%~dp0"
set F=Secure-Home-Setup-1.5.1.exe
echo Joining the pieces. This takes about a minute...
if not exist secure-home-windows.part1 goto unzip
copy /b secure-home-windows.part1+secure-home-windows.part2+secure-home-windows.part3+secure-home-windows.part4+secure-home-windows.part5 %F% >nul
if errorlevel 1 goto bad
certutil -hashfile %F% SHA256 | findstr /i /c:"45179a436206f8c49d569764c40c8e7fe7647c0d1d537ac498fe174571d764f3" >nul
if errorlevel 1 goto bad
echo.
echo Done. %F% is ready in this folder. Open it to install or update.
echo START-HERE-WINDOWS.txt says what to do next.
pause
exit /b 0
:unzip
echo.
echo The pieces are not here. Right-click the downloaded zip, choose Extract All,
echo and open make-windows.bat in the new folder.
pause
exit /b 1
:bad
echo.
echo Something is missing or damaged. Download the zip again.
if exist %F% del %F%
pause
exit /b 1
