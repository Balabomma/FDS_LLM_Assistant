@echo off
REM FDS LLM Assistant - one-line installer for Windows
REM Usage in Command Prompt: curl -fsSL https://raw.githubusercontent.com/Balabomma/FDS_LLM_Assistant/main/install.bat -o install.bat && install.bat
REM This file is plain ASCII with Windows line ends: the Command Prompt misreads anything else.
setlocal

set "REPO=https://github.com/Balabomma/FDS_LLM_Assistant.git"
set "INSTALL_DIR=FDS_LLM_Assistant"

echo =========================================
echo   FDS LLM Assistant - Installer
echo =========================================

where python >nul 2>&1
if errorlevel 1 goto :nopython
python --version

where git >nul 2>&1
if errorlevel 1 goto :nogit

if exist "%INSTALL_DIR%\.git" goto :update
if exist "%INSTALL_DIR%" goto :taken
echo Cloning repository...
git clone "%REPO%" "%INSTALL_DIR%"
if errorlevel 1 goto :failed
cd /d "%INSTALL_DIR%"
if errorlevel 1 goto :failed
goto :install

:update
echo Folder '%INSTALL_DIR%' already exists. Pulling latest...
cd /d "%INSTALL_DIR%"
if errorlevel 1 goto :failed
git pull
if errorlevel 1 goto :failed

:install
if not exist requirements.txt goto :failed
echo Creating virtual environment...
python -m venv venv
if errorlevel 1 goto :failed

echo Installing dependencies (this downloads several hundred MB)...
call venv\Scripts\activate.bat
if errorlevel 1 goto :failed
python -m pip install --upgrade pip -q
pip install -r requirements.txt -r requirements-agent.txt
if errorlevel 1 goto :failed

REM writes config.toml with the FDS found on this computer; an existing file is left alone
python -m fds_agent.config --create

echo.
echo =========================================
echo   Installation complete!
echo =========================================
echo.
echo To run the app:
echo   cd %INSTALL_DIR%
echo   venv\Scripts\python.exe app.py
echo.
echo Then open http://localhost:5000 in your browser.
echo The assistant also needs Ollama, FDS and a search index: see README.md, Setting up the language model
exit /b 0

:nopython
echo ERROR: Python 3 is required but not found.
echo Install Python 3.12 or newer from https://www.python.org/downloads/
echo and tick "Add Python to PATH" during installation.
exit /b 1

:nogit
echo ERROR: git is required but not found.
echo Install Git from https://git-scm.com/download/win
exit /b 1

:taken
echo ERROR: a folder '%INSTALL_DIR%' is here already and is not a copy of the repository.
echo Rename or remove it, or run the installer in another folder.
exit /b 1

:failed
echo.
echo ERROR: the installation stopped at the step above. Nothing after it was done.
exit /b 1
