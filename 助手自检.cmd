@echo off
setlocal
pushd "%~dp0" || exit /b 1
"Runtime\ASR\ASR\Scripts\python.exe" -B -X utf8 -u "Projects\LocalVoiceAssistant\src\main.py" --check
set "result=%ERRORLEVEL%"
if "%~1"=="" pause
popd
exit /b %result%
