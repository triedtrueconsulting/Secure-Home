@echo off
setlocal
cd /d "%~dp0"
echo Joining the pieces. This takes about a minute...
if not exist secure-home.part1 goto unzip
copy /b secure-home.part1+secure-home.part2+secure-home.part3+secure-home.part4+secure-home.part5+secure-home.part6 secure-home.iso >nul
if errorlevel 1 goto bad
certutil -hashfile secure-home.iso SHA256 | findstr /i /c:"46008dd3d8678ebf3b5bad2f13e8f626894204788cc5c108b6e964ab3b5c8359" >nul
if errorlevel 1 goto bad
echo.
echo Done. secure-home.iso is ready in this folder. START-HERE.txt says what to do next.
pause
exit /b 0
:unzip
echo.
echo The pieces are not here. Right-click the downloaded zip, choose Extract All,
echo and open make-iso.bat in the new folder.
pause
exit /b 1
:bad
echo.
echo Something is missing or damaged. Download the zip again.
if exist secure-home.iso del secure-home.iso
pause
exit /b 1
