#!/usr/bin/env bash
# AI 盒子分布式客户端安装脚本
# 支持代理下载、离线安装和预打包 venv 三种模式
#
# 环境变量:
#   PYTHON         - Python 解释器路径 (默认: python3)
#   MIRROR         - PyPI 镜像源 (默认: https://pypi.tuna.tsinghua.edu.cn/simple)
#   PROXY          - HTTP/HTTPS 代理，例如 http://192.168.0.100:7890
#   OFFLINE_WHEELS - 离线 wheels 目录路径
set -e

PYTHON="${PYTHON:-python3}"
MIRROR="${MIRROR:-https://pypi.tuna.tsinghua.edu.cn/simple}"
PROXY="${PROXY:-}"
OFFLINE_WHEELS="${OFFLINE_WHEELS:-}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

echo "=== AI 盒子分布式客户端安装 ==="

# 如果通过 SSH 连接且未指定代理，自动检测 PC 端代理
if [ -z "${PROXY}" ] && [ -n "${SSH_CONNECTION}" ]; then
    CLIENT_IP=$(echo "${SSH_CONNECTION}" | awk '{print $1}')
    PROXY="http://${CLIENT_IP}:18080"
    echo "从 SSH_CONNECTION 自动检测 PC 代理: ${PROXY}"
fi

# 有代理就导出，让 curl / pip / 所有子进程都走代理
if [ -n "${PROXY}" ]; then
    export http_proxy="${PROXY}" https_proxy="${PROXY}"
    export HTTP_PROXY="${PROXY}" HTTPS_PROXY="${PROXY}"
    echo "使用代理: ${PROXY}"
fi

# ==================== 代理环境时间检查 + 自动修复 ====================
check_time() {
    local proxy_flag=""
    [ -n "${PROXY:-}" ] && proxy_flag="-x ${PROXY}"

    local remote_time
    remote_time=$(curl -sI ${proxy_flag} --max-time 8 http://pypi.tuna.tsinghua.edu.cn/simple 2>/dev/null | \
                  grep -i '^date:' | sed 's/^[Dd]ate: *//' | head -1)

    if [ -z "$remote_time" ]; then
        remote_time=$(curl -sI ${proxy_flag} --max-time 8 http://www.baidu.com 2>/dev/null | \
                      grep -i '^date:' | sed 's/^[Dd]ate: *//' | head -1)
    fi

    if [ -z "$remote_time" ]; then
        echo "⚠️ 无法通过网络获取时间（代理 ${PROXY:-未配置} 不通？），跳过时间校准"
        return 0
    fi

    local remote_epoch local_epoch diff
    remote_epoch=$(date -d "$remote_time" +%s 2>/dev/null || echo 0)
    local_epoch=$(date +%s)
    diff=$((remote_epoch - local_epoch))
    [ $diff -lt 0 ] && diff=$((-diff))

    if [ $diff -gt 300 ]; then
        local fix_time
        fix_time=$(date -d "$remote_time" '+%Y-%m-%d %H:%M:%S' 2>/dev/null)
        echo "系统时间偏差 ${diff} 秒，正在自动校准..."
        if [ -n "$fix_time" ] && sudo -n date -s "$fix_time"; then
            echo "✅ 系统时间已校准为: $(date '+%Y-%m-%d %H:%M:%S')"
            if sudo -n hwclock --systohc 2>/dev/null; then
                echo "✅ 硬件时钟已同步"
            else
                echo "⚠️ 硬件时钟不可用，系统时间本次运行期间有效，重启后可能需重新校准"
            fi
        else
            echo "❌ 自动校准失败（需要 sudo 免密），请手动执行："
            echo "   sudo date -s '${fix_time}'"
            exit 1
        fi
    else
        echo "✅ 时间正常（偏差 ${diff} 秒）"
    fi
}

check_time

# 检查 Python
if ! command -v "${PYTHON}" &>/dev/null; then
    echo "错误: ${PYTHON} 未安装"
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
    VENV_DIR="${SCRIPT_DIR}/venv"
    if [ ! -d "${VENV_DIR}" ]; then
        "${PYTHON}" -m venv "${VENV_DIR}"
    fi

    PIP="${VENV_DIR}/bin/pip"
    PIP_FLAGS=()
    if [ -n "${MIRROR}" ]; then
        PIP_FLAGS+=("-i" "${MIRROR}")
    fi
    if [ -n "${PROXY}" ]; then
        PIP_FLAGS+=("--proxy" "${PROXY}")
    fi

    # 在线安装必须指定 PROXY 或 OFFLINE_WHEELS，禁止直接使用盒子网络
    if [ -z "${PROXY}" ] && [ -z "${OFFLINE_WHEELS}" ] && [ ! -d "wheels" ]; then
        echo "错误: 必须指定 PROXY（PC 代理 http://<PC-IP>:18080）或 OFFLINE_WHEELS，禁止直接使用盒子网络。" >&2
        exit 1
    fi

    echo "安装依赖..."
    # 优先级: OFFLINE_WHEELS > 本地 wheels > 在线安装
    if [ -n "${OFFLINE_WHEELS}" ] && [ -d "${OFFLINE_WHEELS}" ]; then
        echo "使用离线 wheels 安装: ${OFFLINE_WHEELS}"
        "${PIP}" install --upgrade pip --no-index --find-links "${OFFLINE_WHEELS}" -q
        "${PIP}" install -r requirements.txt --no-index --find-links "${OFFLINE_WHEELS}" -q
    elif [ -d "wheels" ]; then
        echo "使用本地 wheels 目录安装..."
        "${PIP}" install --upgrade pip --no-index --find-links wheels -q
        "${PIP}" install -r requirements.txt --no-index --find-links wheels -q
    else
        echo "使用在线安装（镜像: ${MIRROR:-默认}，代理: ${PROXY:-无}）..."
        "${PIP}" install --upgrade pip "${PIP_FLAGS[@]}" -q
        "${PIP}" install -r requirements.txt "${PIP_FLAGS[@]}" -q
    fi
    echo "本地 venv 安装完成"
fi

# 验证 piper-tts 可用
echo "验证 piper-tts..."
if [ -d "venv_box" ]; then
    "${SCRIPT_DIR}/venv_box/bin/python" -c "import piper; print('piper-tts OK')" 2>&1 || {
        echo "警告: piper-tts 未安装或不可用，TTS 功能将失效"
        echo "请检查 wheels/ 目录是否包含 piper_tts wheel，或手动安装: pip install piper-tts"
    }
elif [ -d "${VENV_DIR:-${SCRIPT_DIR}/venv}" ]; then
    "${VENV_DIR:-${SCRIPT_DIR}/venv}/bin/python" -c "import piper; print('piper-tts OK')" 2>&1 || {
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
echo ""
echo "环境变量说明:"
echo "  PROXY=http://<PC-IP>:18080  - 使用 PC 端代理下载依赖"
echo "  OFFLINE_WHEELS=/path/to/wheels - 使用离线 wheels 目录"
echo "  MIRROR=https://pypi.tuna.tsinghua.edu.cn/simple - 使用自定义 PyPI 镜像"
