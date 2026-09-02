#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Stop the EAI_BOX audio bridge.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PID_FILE="${SCRIPT_DIR}/eai_bridge.pid"

echo "Stopping EAI_BOX audio bridge..."

if [ -f "${PID_FILE}" ]; then
    PID=$(cat "${PID_FILE}")
    if kill -0 "${PID}" 2>/dev/null; then
        kill -TERM "${PID}" 2>/dev/null || true
        sleep 1
        if kill -0 "${PID}" 2>/dev/null; then
            kill -KILL "${PID}" 2>/dev/null || true
        fi
    fi
    rm -f "${PID_FILE}"
fi

# Fallback: kill any matching process
pkill -f "python eai_bridge.py" 2>/dev/null || true

echo "Done."
