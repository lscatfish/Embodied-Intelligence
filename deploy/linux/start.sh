#!/usr/bin/env bash
# Start script for the embodied-agent speech subsystem on Linux.
# Usage: ./start.sh [pc|bridge|all]
#   pc     - start only the PC inference service
#   bridge - start only the EAI_BOX audio bridge
#   all    - start both (default, useful for local testing)
#
# The script keeps running until you press Ctrl+C or send SIGTERM.
# Child processes are terminated on exit.

set -e

ROLE="${1:-all}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"
VENV_DIR="${PROJECT_DIR}/venv"
LOG_DIR="${PROJECT_DIR}/logs"

mkdir -p "${LOG_DIR}"
cd "${PROJECT_DIR}"

if [[ ! -d "${VENV_DIR}" ]]; then
    echo "Virtual environment not found. Run ${SCRIPT_DIR}/setup.sh first."
    exit 1
fi

source "${VENV_DIR}/bin/activate"

PIDS=()

cleanup() {
    echo ""
    echo "Stopping services..."
    for pid in "${PIDS[@]}"; do
        if kill -0 "${pid}" 2>/dev/null; then
            kill -TERM "${pid}" 2>/dev/null || true
        fi
    done
    sleep 1
    for pid in "${PIDS[@]}"; do
        if kill -0 "${pid}" 2>/dev/null; then
            kill -KILL "${pid}" 2>/dev/null || true
        fi
    done
    echo "Stopped."
    exit 0
}

trap cleanup INT TERM

start_pc() {
    echo "Starting PC speech service (logs: ${LOG_DIR}/pc_service.log)..."
    nohup embodied-agent speech pc > "${LOG_DIR}/pc_service.log" 2>&1 &
    PIDS+=("$!")
}

start_bridge() {
    echo "Starting EAI_BOX audio bridge (logs: ${LOG_DIR}/eai_bridge.log)..."
    nohup embodied-agent speech eai-bridge > "${LOG_DIR}/eai_bridge.log" 2>&1 &
    PIDS+=("$!")
}

case "${ROLE}" in
    pc) start_pc ;;
    bridge) start_bridge ;;
    all) start_pc; start_bridge ;;
    *)
        echo "Usage: $0 {pc|bridge|all}"
        exit 1
        ;;
esac

echo ""
echo "Services are running. Press Ctrl+C to stop."
wait
