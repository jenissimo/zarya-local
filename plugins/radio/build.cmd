@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not exist build mkdir build
python -B make_bank.py || exit /b 1
python -B make_library.py --check || exit /b 1
if not defined VSINSTALLDIR call "%ProgramFiles%\Microsoft Visual Studio\2022\Community\Common7\Tools\VsDevCmd.bat" -arch=x64 -host_arch=x64 -no_logo
if errorlevel 1 exit /b 1
pushd build
cl /nologo /std:c11 /utf-8 /O2 /fp:fast /W4 /WX /MT /c ..\engine.c /Fo:engine.obj || exit /b 1
cl /nologo /std:c11 /utf-8 /O2 /W4 /WX /LD /MT ..\vibe.c ..\score.c engine.obj winmm.lib avrt.lib /link /out:vibe.dll || exit /b 1
copy /y ..\vibe.lua vibe.lua >nul || exit /b 1
popd
echo Radio is ready in %CD%\build. Listen: python -B demo.py
