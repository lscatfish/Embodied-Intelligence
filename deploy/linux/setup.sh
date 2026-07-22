#!/usr/bin/env bash
# Setup script for Linux deployment of the embodied-agent speech subsystem.
# Usage: ./setup.sh [pc|bridge|all]
#   pc     - install only PC inference service dependencies
#   bridge - install only EAI_BOX audio bridge dependencies
#   all    - install everything (default)
#
# Environment variables:
#   PYTHON         - Python interpreter to use (default: python3.10)
#   MIRROR         - PyPI mirror URL (default: https://pypi.tuna.tsinghua.edu.cn/simple)
#   PROXY          - HTTP/HTTPS proxy for pip, e.g. http://192.168.0.100:7890
#   OFFLINE_WHEELS - Directory containing pre-downloaded .whl files

set -e

ROLE="${1:-all}"
PYTHON="${PYTHON:-python3.10}"
MIRROR="${MIRROR:-https://pypi.tuna.tsinghua.edu.cn/simple}"
PROXY="${PROXY:-}"
OFFLINE_WHEELS="${OFFLINE_WHEELS:-}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"
VENV_DIR="${PROJECT_DIR}/venv"

cd "${PROJECT_DIR}"

if ! command -v "${PYTHON}" &>/dev/null; then
    echo "Error: ${PYTHON} not found. Please install Python 3.10 first."
    exit 1
fi

# Build pip common flags
PIP_FLAGS=()
if [ -n "${MIRROR}" ]; then
    PIP_FLAGS+=("-i" "${MIRROR}")
fi
if [ -n "${PROXY}" ]; then
    PIP_FLAGS+=("--proxy" "${PROXY}")
fi

echo "Creating virtual environment with ${PYTHON}..."
"${PYTHON}" -m venv "${VENV_DIR}"

PIP="${VENV_DIR}/bin/pip"

echo "Upgrading pip..."
if [ -n "${OFFLINE_WHEELS}" ]; then
    "${PIP}" install --upgrade --no-index --find-links "${OFFLINE_WHEELS}" pip
else
    "${PIP}" install --upgrade pip "${PIP_FLAGS[@]}"
fi

install_group() {
    local extra="$1"
    if [ -n "${OFFLINE_WHEELS}" ]; then
        "${PIP}" install -e ".[${extra}]" --no-index --find-links "${OFFLINE_WHEELS}"
    else
        "${PIP}" install -e ".[${extra}]" "${PIP_FLAGS[@]}"
    fi
}

case "${ROLE}" in
    pc)
        echo "Installing PC speech service dependencies..."
        install_group "speech-pc"
        # Transitive dependencies may pull in the CPU-only onnxruntime package.
        # Replace it with onnxruntime-gpu since all target machines have NVIDIA GPUs.
        echo "Switching to onnxruntime-gpu..."
        "${PIP}" uninstall -y onnxruntime || true
        if [ -n "${OFFLINE_WHEELS}" ]; then
            "${PIP}" install "onnxruntime-gpu>=1.24,<1.25" --no-index --find-links "${OFFLINE_WHEELS}"
        else
            "${PIP}" install "onnxruntime-gpu>=1.24,<1.25" "${PIP_FLAGS[@]}"
        fi
        ;;
    bridge)
        echo "Installing EAI_BOX bridge dependencies (lightweight, no inference libs)..."
        install_group "speech-bridge"
        ;;
    all)
        echo "Installing all speech dependencies..."
        install_group "speech"
        echo "Switching to onnxruntime-gpu..."
        "${PIP}" uninstall -y onnxruntime || true
        if [ -n "${OFFLINE_WHEELS}" ]; then
            "${PIP}" install "onnxruntime-gpu>=1.24,<1.25" --no-index --find-links "${OFFLINE_WHEELS}"
        else
            "${PIP}" install "onnxruntime-gpu>=1.24,<1.25" "${PIP_FLAGS[@]}"
        fi
        ;;
    *)
        echo "Usage: $0 {pc|bridge|all}"
        echo "Optional env: PYTHON MIRROR PROXY OFFLINE_WHEELS"
        exit 1
        ;;
esac

echo ""
echo "Setup complete. Virtual environment: ${VENV_DIR}"
echo "Activate manually with: source ${VENV_DIR}/bin/activate"
echo "Start services with:    ${SCRIPT_DIR}/start.sh [pc|bridge|all]"
