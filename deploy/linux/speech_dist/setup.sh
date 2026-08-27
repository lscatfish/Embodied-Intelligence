#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Setup script for the EAI_BOX box-side speech service.
# Creates a Python 3.10 venv and installs speech inference dependencies (CPU).
#
# Environment variables:
#   PYTHON         - Python interpreter to use (default: python3.10)
#   MIRROR         - PyPI mirror URL (default: https://pypi.tuna.tsinghua.edu.cn/simple)
#   PROXY          - HTTP/HTTPS proxy for pip, e.g. http://192.168.0.100:7890
#   OFFLINE_WHEELS - Directory containing pre-downloaded .whl files

set -e

PYTHON="${PYTHON:-python3.10}"
MIRROR="${MIRROR:-https://pypi.tuna.tsinghua.edu.cn/simple}"
PROXY="${PROXY:-}"
OFFLINE_WHEELS="${OFFLINE_WHEELS:-}"

# If SSH_CONNECTION is set, derive the client (PC) IP and assume a proxy on port 18080.
# This avoids hardcoding the PC IP, which may change.
if [ -z "${PROXY}" ] && [ -n "${SSH_CONNECTION}" ]; then
    CLIENT_IP=$(echo "${SSH_CONNECTION}" | awk '{print $1}')
    PROXY="http://${CLIENT_IP}:18080"
    echo "Auto-detected PC proxy from SSH_CONNECTION: ${PROXY}"
fi

# 有代理就导出，让 curl / pip / 所有子进程都走代理
if [ -n "${PROXY}" ]; then
    export http_proxy="${PROXY}" https_proxy="${PROXY}"
    export HTTP_PROXY="${PROXY}" HTTPS_PROXY="${PROXY}"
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
            # 部分嵌入式板子没有 RTC，写硬件时钟失败不致命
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



SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="${SCRIPT_DIR}/venv"

cd "${SCRIPT_DIR}"

if ! command -v "${PYTHON}" &>/dev/null; then
    echo "Error: ${PYTHON} not found. Please install Python 3.10 first."
    exit 1
fi

echo "Creating virtual environment with ${PYTHON}..."
"${PYTHON}" -m venv "${VENV_DIR}"

PIP="${VENV_DIR}/bin/pip"
PIP_FLAGS=()
if [ -n "${MIRROR}" ]; then
    PIP_FLAGS+=("-i" "${MIRROR}")
fi
if [ -n "${PROXY}" ]; then
    PIP_FLAGS+=("--proxy" "${PROXY}")
fi

if [ -z "${PROXY}" ] && [ -z "${OFFLINE_WHEELS}" ]; then
    echo "Error: 必须指定 PROXY（PC 代理 http://<PC-IP>:18080）或 OFFLINE_WHEELS，禁止直接使用盒子网络。" >&2
    exit 1
fi

echo "Upgrading pip..."
if [ -n "${OFFLINE_WHEELS}" ]; then
    "${PIP}" install --upgrade --no-index --find-links "${OFFLINE_WHEELS}" pip
else
    "${PIP}" install --upgrade pip "${PIP_FLAGS[@]}"
fi

echo "Installing speech inference dependencies (CPU)..."
if [ -n "${OFFLINE_WHEELS}" ]; then
    "${PIP}" install -r requirements.txt --no-index --find-links "${OFFLINE_WHEELS}"
else
    "${PIP}" install -r requirements.txt "${PIP_FLAGS[@]}"
fi

echo ""
echo "Setup complete. Virtual environment: ${VENV_DIR}"
echo "Start the speech service with: ${SCRIPT_DIR}/start.sh"
echo "Stop with:             ${SCRIPT_DIR}/stop.sh"


