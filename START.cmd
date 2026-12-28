@echo off
setlocal
pushd "%~dp0" || exit /b 1
where python >nul 2>nul
if errorlevel 1 (
    echo Python 3.11 or newer is required. Install Python and reopen Command Prompt.
    popd
    exit /b 1
)
python -B -m scripts.launch %*
set "result=%errorlevel%"
popd
exit /b %result%
