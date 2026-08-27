#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Start the EAI_BOX audio bridge.
# Keeps running until you press Ctrl+C or send SIGTERM.

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="${SCRIPT_DIR}/venv"
LOG_DIR="${SCRIPT_DIR}/logs"

mkdir -p "${LOG_DIR}"
cd "${SCRIPT_DIR}"

if [[ ! -d "${VENV_DIR}" ]]; then
    echo "Virtual environment not found. Run ${SCRIPT_DIR}/setup.sh first."
    exit 1
fi

source "${VENV_DIR}/bin/activate"

cleanup() {
    echo ""
    echo "Stopping EAI_BOX bridge..."
    if kill -0 "${PID}" 2>/dev/null; then
        kill -TERM "${PID}" 2>/dev/null || true
        sleep 1
        if kill -0 "${PID}" 2>/dev/null; then
            kill -KILL "${PID}" 2>/dev/null || true
        fi
    fi
    echo "Stopped."
    exit 0
}

trap cleanup INT TERM

echo "Starting EAI_BOX audio bridge (logs: ${LOG_DIR}/eai_bridge.log)..."
nohup python eai_bridge.py > "${LOG_DIR}/eai_bridge.log" 2>&1 &
echo $! > "${SCRIPT_DIR}/eai_bridge.pid"
PID=$(cat "${SCRIPT_DIR}/eai_bridge.pid")

echo ""
echo "Bridge is running (pid ${PID}). Press Ctrl+C to stop."
wait "${PID}"
