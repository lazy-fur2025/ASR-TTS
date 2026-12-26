@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PY=Runtime\ASR\ASR\Scripts\python.exe"
set "APP=Projects\LocalVoiceAssistant\src\main.py"
if not exist "%PY%" (
    echo Missing ASR runtime at "%PY%".
    if "%~1"=="" pause
    popd
    exit /b 1
)
"%PY%" -B -X utf8 -u "%APP%" %*
set "result=%ERRORLEVEL%"
if not "%result%"=="0" if "%~1"=="" pause
popd
exit /b %result%
