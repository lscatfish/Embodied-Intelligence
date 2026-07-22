#!/usr/bin/env bash
# Stop all running embodied-agent speech services.

echo "Stopping embodied-agent speech services..."
pkill -f "embodied-agent speech pc" 2>/dev/null || true
pkill -f "embodied-agent speech eai-bridge" 2>/dev/null || true
echo "Done."
