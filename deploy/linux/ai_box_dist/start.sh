#!/bin/bash
# 启动 AI 盒子分布式客户端
# 优先使用预打包 venv_box，否则回退到本地 venv
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

if [ -d "venv_box" ]; then
    exec ./venv_box/bin/python ai_box_client.py "$@"
elif [ -d "venv" ]; then
    source venv/bin/activate
    exec python ai_box_client.py "$@"
else
    echo "错误: 未找到 venv_box 或 venv，请先运行 setup.sh"
    exit 1
fi
