@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not exist build\lab mkdir build\lab
if not defined VSINSTALLDIR call "%ProgramFiles%\Microsoft Visual Studio\2022\Community\Common7\Tools\VsDevCmd.bat" -arch=x64 -host_arch=x64 -no_logo
if errorlevel 1 exit /b 1
pushd build\lab || exit /b 1
cl /nologo /std:c11 /utf-8 /O2 /fp:fast /W4 /WX /MT ..\..\lab.c /link /out:lab.exe || exit /b 1
popd
if "%~1"=="" exit /b 0
build\lab\lab.exe %*
exit /b %errorlevel%
