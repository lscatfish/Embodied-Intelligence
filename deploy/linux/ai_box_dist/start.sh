#!/bin/bash
# 启动 AI 盒子分布式客户端
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"
source venv/bin/activate
exec python ai_box_client.py "$@"
