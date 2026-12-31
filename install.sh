#!/usr/bin/env bash
# FDS LLM Assistant - One-line installer for Linux / macOS
# Usage: curl -fsSL https://raw.githubusercontent.com/Balabomma/FDS_LLM_Assistant/main/install.sh | bash
set -e

REPO="https://github.com/Balabomma/FDS_LLM_Assistant.git"
INSTALL_DIR="FDS_LLM_Assistant"

echo "========================================="
echo "  FDS LLM Assistant - Installer"
echo "========================================="

# Check for Python 3
if command -v python3 &>/dev/null; then
    PY=python3
elif command -v python &>/dev/null; then
    PY=python
else
    echo "ERROR: Python 3 is required but not found."
    echo "Install Python 3.12+ from https://www.python.org/downloads/"
    exit 1
fi

PY_VER=$($PY --version 2>&1)
echo "Found: $PY_VER"

# Check for git
if ! command -v git &>/dev/null; then
    echo "ERROR: git is required but not found."
    exit 1
fi

# Clone or update
if [ -d "$INSTALL_DIR" ]; then
    echo "Directory '$INSTALL_DIR' already exists. Pulling latest..."
    cd "$INSTALL_DIR"
    git pull
else
    echo "Cloning repository..."
    git clone "$REPO" "$INSTALL_DIR"
    cd "$INSTALL_DIR"
fi
[ -f requirements.txt ] || { echo "ERROR: this folder is not a copy of the repository."; exit 1; }

# Create virtual environment
echo "Creating virtual environment..."
$PY -m venv venv

# Activate and install dependencies
echo "Installing dependencies..."
source venv/bin/activate
pip install --upgrade pip -q
pip install -r requirements.txt -r requirements-agent.txt
# writes config.toml with the FDS found on this computer; an existing file is left alone
python -m fds_agent.config --create || true

echo ""
echo "========================================="
echo "  Installation complete!"
echo "========================================="
echo ""
echo "To run the app:"
echo "  cd $INSTALL_DIR"
echo "  source venv/bin/activate"
echo "  python app.py"
echo ""
echo "Then open http://localhost:5000 in your browser."
echo "The assistant is at http://localhost:5000/agent. It needs Ollama, FDS and a search index: see README.md, Setting up the language model"
