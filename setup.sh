#!/usr/bin/env bash
set -euo pipefail

# Create virtual environment if it doesn't exist
if [ ! -d "./.venv" ]; then
  echo "Creating virtual environment..."
  python3 -m venv .venv
fi

echo "Installing dependencies..."
./.venv/bin/python -m pip install -r requirements.txt

echo "Setup complete!"
echo "To use this pipeline:"
echo "  cp .env.example .env   # then edit it (key file path)"
echo "  bin/secondbrain-build <COURSE>   # see docs/COURSES_V2.json"
