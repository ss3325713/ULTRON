#!/bin/bash
# ULTRON One-Click Launcher
cd "$(dirname "$0")"

# Ensure venv exists
if [ ! -d ".venv" ]; then
    echo "[!] .venv not found. Setting up virtual environment..."
    uv venv
    uv pip install -r requirements.txt
fi

echo "[*] Launching ULTRON on HP EliteBook..."
.venv/bin/python3 main.py
