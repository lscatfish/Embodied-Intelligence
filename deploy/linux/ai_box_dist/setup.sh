#!/bin/bash
# AI 盒子分布式客户端安装脚本
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

echo "=== AI 盒子分布式客户端安装 ==="

# 检查 Python
if ! command -v python3 &>/dev/null; then
    echo "❌ Python 3 未安装"
    exit 1
fi

# 创建虚拟环境（如果不存在）
if [ ! -d "venv" ]; then
    echo "⏳ 创建虚拟环境..."
    python3 -m venv venv
fi

# 激活虚拟环境
source venv/bin/activate

# 时间校准（嵌入式板子可能无 RTC）
TIME_DIFF=$(curl -s -I http://1.1.1.1 2>/dev/null | grep -i date | head -1 || true)
if [ -n "$TIME_DIFF" ]; then
    REMOTE_TIME=$(echo "$TIME_DIFF" | grep -o 'Date:.*' | cut -d' ' -f2-)
    if [ -n "$REMOTE_TIME" ]; then
        CURRENT=$(date +%s)
        REMOTE=$(date -d "$REMOTE_TIME" +%s 2>/dev/null || echo 0)
        if [ "$REMOTE" -gt 0 ]; then
            DIFF=$((CURRENT - REMOTE))
            if [ ${DIFF#-} -gt 300 ]; then
                echo "⏳ 时间偏差 ${DIFF}s，校准中..."
                sudo date -s "$REMOTE_TIME" 2>/dev/null || true
            fi
        fi
    fi
fi

# 安装依赖
echo "⏳ 安装依赖..."
pip install -r requirements.txt -q

echo "✅ 安装完成"
echo ""
echo "使用方法:"
echo "  source venv/bin/activate"
echo "  python ai_box_client.py --pc-host <PC_IP> --pc-port 8766"
echo ""
echo "或用 systemd 服务管理（见 start.sh / stop.sh）"
