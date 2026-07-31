#!/bin/bash
# AI 盒子分布式客户端安装脚本
# 优先使用预打包 venv_box.tar.gz（盒子端 pip 不可用时的方案）
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

echo "=== AI 盒子分布式客户端安装 ==="

# 检查 Python
if ! command -v python3 &>/dev/null; then
    echo "错误: Python 3 未安装"
    exit 1
fi

# 优先解压预打包 venv
if [ -f "venv_box.tar.gz" ]; then
    echo "解压预打包 venv_box.tar.gz..."
    tar xzf venv_box.tar.gz
    rm venv_box.tar.gz
    echo "venv_box 解压完成"
elif [ -d "venv_box" ]; then
    echo "venv_box 已存在，跳过解压"
else
    echo "未找到预打包 venv，创建本地 venv..."
    if [ ! -d "venv" ]; then
        python3 -m venv venv
    fi
    source venv/bin/activate
    echo "安装依赖..."
    # 如果有离线 wheels 目录，优先使用离线安装
    if [ -d "wheels" ]; then
        echo "使用离线 wheels 安装..."
        pip install --upgrade pip --no-index --find-links wheels -q
        pip install -r requirements.txt --no-index --find-links wheels -q
    else
        pip install -r requirements.txt -q
    fi
    echo "本地 venv 安装完成"
fi

# 验证 piper-tts 可用
echo "验证 piper-tts..."
if [ -d "venv_box" ]; then
    ./venv_box/bin/python -c "import piper; print('piper-tts OK')" 2>&1 || {
        echo "警告: piper-tts 未安装或不可用，TTS 功能将失效"
        echo "请检查 wheels/ 目录是否包含 piper_tts wheel，或手动安装: pip install piper-tts"
    }
elif [ -d "venv" ]; then
    ./venv/bin/python -c "import piper; print('piper-tts OK')" 2>&1 || {
        echo "警告: piper-tts 未安装或不可用，TTS 功能将失效"
        echo "请检查 wheels/ 目录是否包含 piper_tts wheel，或手动安装: pip install piper-tts"
    }
fi

echo ""
echo "安装完成"
echo "使用方法:"
echo "  ./start.sh"
echo ""
echo "或用 systemd 服务管理"
