@echo off
REM FDS LLM Assistant — One-line installer for Windows
REM Usage: curl -fsSL https://raw.githubusercontent.com/Balabomma/FDS_LLM_Assistant/main/install.bat -o install.bat && install.bat
setlocal

set REPO=https://github.com/Balabomma/FDS_LLM_Assistant.git
set INSTALL_DIR=FDS_LLM_Assistant

echo =========================================
echo   FDS LLM Assistant — Installer
echo =========================================

REM Check for Python
where python >nul 2>&1
if %errorlevel% neq 0 (
    echo ERROR: Python 3 is required but not found.
    echo Install Python 3.12+ from https://www.python.org/downloads/
    echo Make sure to check "Add Python to PATH" during installation.
    exit /b 1
)

python --version

REM Check for git
where git >nul 2>&1
if %errorlevel% neq 0 (
    echo ERROR: git is required but not found.
    echo Install Git from https://git-scm.com/download/win
    exit /b 1
)

REM Clone or update
if exist "%INSTALL_DIR%" (
    echo Directory '%INSTALL_DIR%' already exists. Pulling latest...
    cd "%INSTALL_DIR%"
    git pull
) else (
    echo Cloning repository...
    git clone %REPO% %INSTALL_DIR%
    cd "%INSTALL_DIR%"
)

REM Create virtual environment
echo Creating virtual environment...
python -m venv venv

REM Activate and install dependencies
echo Installing dependencies...
call venv\Scripts\activate.bat
python -m pip install --upgrade pip -q
pip install -r requirements.txt -r requirements-agent.txt
REM writes config.toml with the FDS found on this computer; an existing file is left alone
python -m fds_agent.config --create

echo.
echo =========================================
echo   Installation complete!
echo =========================================
echo.
echo To run the app:
echo   cd %INSTALL_DIR%
echo   venv\Scripts\activate.bat
echo   python app.py
echo.
echo Then open http://localhost:5000 in your browser.
echo Then open http://localhost:5000/agent for the assistant. It needs Ollama, FDS and a search index: see README.md, Setting up the language model
