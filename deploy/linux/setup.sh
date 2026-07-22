#!/usr/bin/env bash
# Setup script for Linux deployment of the embodied-agent speech subsystem.
# Usage: ./setup.sh [pc|bridge|all]
#   pc     - install only PC inference service dependencies
#   bridge - install only EAI_BOX audio bridge dependencies
#   all    - install everything (default)

set -e

ROLE="${1:-all}"
PYTHON="${PYTHON:-python3.10}"
MIRROR="${MIRROR:-https://pypi.tuna.tsinghua.edu.cn/simple}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"
VENV_DIR="${PROJECT_DIR}/venv"

cd "${PROJECT_DIR}"

if ! command -v "${PYTHON}" &>/dev/null; then
    echo "Error: ${PYTHON} not found. Please install Python 3.10 first."
    exit 1
fi

echo "Creating virtual environment with ${PYTHON}..."
"${PYTHON}" -m venv "${VENV_DIR}"

echo "Upgrading pip using mirror ${MIRROR}..."
"${VENV_DIR}/bin/pip" install --upgrade pip -i "${MIRROR}"

case "${ROLE}" in
    pc)
        echo "Installing PC speech service dependencies..."
        "${VENV_DIR}/bin/pip" install -e ".[speech-pc]" -i "${MIRROR}"
        ;;
    bridge)
        echo "Installing EAI_BOX bridge dependencies..."
        "${VENV_DIR}/bin/pip" install -e ".[speech-bridge]" -i "${MIRROR}"
        ;;
    all)
        echo "Installing all speech dependencies..."
        "${VENV_DIR}/bin/pip" install -e ".[speech]" -i "${MIRROR}"
        ;;
    *)
        echo "Usage: $0 {pc|bridge|all}"
        exit 1
        ;;
esac

echo ""
echo "Setup complete. Virtual environment: ${VENV_DIR}"
echo "Activate manually with: source ${VENV_DIR}/bin/activate"
echo "Start services with:    ${SCRIPT_DIR}/start.sh [pc|bridge|all]"
