@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not exist build\bank.bin python -B make_bank.py
if not exist build\bank.bin exit /b 1
if not defined VSINSTALLDIR call "%ProgramFiles%\Microsoft Visual Studio\2022\Community\Common7\Tools\VsDevCmd.bat" -arch=x64 -host_arch=x64 -no_logo
if errorlevel 1 exit /b 1
pushd build || exit /b 1
cl /nologo /std:c11 /utf-8 /O2 /W4 /WX /MT /c ..\score.c /Fo:worker_score.obj || exit /b 1
cl /nologo /std:c11 /utf-8 /O2 /fp:fast /W4 /WX /MT /c ..\engine.c /Fo:worker_engine.obj || exit /b 1
cl /nologo /std:c11 /utf-8 /O2 /W4 /WX /MT ..\test_worker.c worker_score.obj worker_engine.obj avrt.lib /link /nodefaultlib:winmm.lib /out:test_worker.exe || exit /b 1
test_worker.exe
set "result=%errorlevel%"
popd
exit /b %result%
