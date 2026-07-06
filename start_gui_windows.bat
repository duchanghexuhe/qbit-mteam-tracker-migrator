@echo off
setlocal

cd /d "%~dp0"

set "VENV_DIR=.venv"
set "PYTHON_EXE=%VENV_DIR%\Scripts\python.exe"
set "PIP_EXE=%VENV_DIR%\Scripts\pip.exe"

echo [1/4] Checking Python...
py -3 --version >nul 2>&1
if errorlevel 1 (
    echo ERROR: Python 3 is not available from the py launcher.
    echo Please install Python 3.10+ and make sure the Python launcher is enabled.
    pause
    exit /b 1
)

if not exist "%PYTHON_EXE%" (
    echo [2/4] Creating virtual environment...
    py -3 -m venv "%VENV_DIR%"
    if errorlevel 1 (
        echo ERROR: Failed to create virtual environment.
        pause
        exit /b 1
    )
) else (
    echo [2/4] Virtual environment already exists.
)

echo [3/4] Installing/updating dependencies...
"%PYTHON_EXE%" -m pip install --upgrade pip
if errorlevel 1 (
    echo ERROR: Failed to upgrade pip.
    pause
    exit /b 1
)

"%PIP_EXE%" install -r requirements.txt
if errorlevel 1 (
    echo ERROR: Failed to install dependencies.
    pause
    exit /b 1
)

echo [4/4] Starting GUI...
"%PYTHON_EXE%" gui.py
if errorlevel 1 (
    echo GUI exited with an error.
    pause
    exit /b 1
)

endlocal
