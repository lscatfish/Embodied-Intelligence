#!/usr/bin/env bash
# Setup script for Linux deployment of the embodied-agent speech subsystem.
# Usage: ./setup.sh [pc|bridge|all]
#   pc     - install only PC inference service dependencies
#   bridge - install only EAI_BOX audio bridge dependencies
#   all    - install everything (default)
#
# Environment variables:
#   PYTHON         - Python interpreter to use (default: python3.10)
#   MIRROR         - PyPI mirror URL (default: https://pypi.tuna.tsinghua.edu.cn/simple)
#   PROXY          - HTTP/HTTPS proxy for pip, e.g. http://192.168.0.100:7890
#   OFFLINE_WHEELS - Directory containing pre-downloaded .whl files

set -e

# ==================== 代理环境时间检查（精简版） ====================
# 无外网机器，通过代理HTTP获取时间，防止SSL证书未生效
check_time() {
    local proxy_flag=""
    [ -n "${PROXY:-}" ] && proxy_flag="-x ${PROXY}"
    
    # 通过代理抓HTTP时间（不走HTTPS，避免SSL验证）
    local remote_time
    remote_time=$(curl -sI ${proxy_flag} --max-time 8 http://pypi.tuna.tsinghua.edu.cn/simple 2>/dev/null | \
                  grep -i '^date:' | sed 's/^[Dd]ate: *//' | head -1)
    
    if [ -z "$remote_time" ]; then
        # 备用源
        remote_time=$(curl -sI ${proxy_flag} --max-time 8 http://www.baidu.com 2>/dev/null | \
                      grep -i '^date:' | sed 's/^[Dd]ate: *//' | head -1)
    fi
    
    if [ -n "$remote_time" ]; then
        local remote_epoch local_epoch diff
        remote_epoch=$(date -d "$remote_time" +%s 2>/dev/null || echo 0)
        local_epoch=$(date +%s)
        diff=$((remote_epoch - local_epoch))
        [ $diff -lt 0 ] && diff=$((-diff))
        
        if [ $diff -gt 300 ]; then
            local fix_time
            fix_time=$(date -d "$remote_time" '+%Y-%m-%d %H:%M:%S' 2>/dev/null)

            echo "系统时间偏差 ${diff} 秒，正在通过代理获取的时间自动校准..."
            if [ -n "$fix_time" ] && sudo date -s "$fix_time" && sudo hwclock --systohc; then
                echo "时间已校准为: $(date '+%Y-%m-%d %H:%M:%S')"
            else
                echo "自动校准失败（可能无 sudo 权限），请手动执行："
                echo "   sudo date -s '${fix_time}' && sudo hwclock --systohc"
                exit 1
            fi
        fi
    fi
}

check_time
# ==================== 时间检查结束 ===================


ROLE="${1:-all}"
PYTHON="${PYTHON:-python3.10}"
MIRROR="${MIRROR:-https://pypi.tuna.tsinghua.edu.cn/simple}"
PROXY="${PROXY:-}"
OFFLINE_WHEELS="${OFFLINE_WHEELS:-}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"
VENV_DIR="${PROJECT_DIR}/venv"

cd "${PROJECT_DIR}"

if ! command -v "${PYTHON}" &>/dev/null; then
    echo "Error: ${PYTHON} not found. Please install Python 3.10 first."
    exit 1
fi

# Build pip common flags
PIP_FLAGS=()
if [ -n "${MIRROR}" ]; then
    PIP_FLAGS+=("-i" "${MIRROR}")
fi
if [ -n "${PROXY}" ]; then
    PIP_FLAGS+=("--proxy" "${PROXY}")
fi

echo "Creating virtual environment with ${PYTHON}..."
"${PYTHON}" -m venv "${VENV_DIR}"

PIP="${VENV_DIR}/bin/pip"

echo "Upgrading pip..."
if [ -n "${OFFLINE_WHEELS}" ]; then
    "${PIP}" install --upgrade --no-index --find-links "${OFFLINE_WHEELS}" pip
else
    "${PIP}" install --upgrade pip "${PIP_FLAGS[@]}"
fi

install_group() {
    local extra="$1"
    if [ -n "${OFFLINE_WHEELS}" ]; then
        "${PIP}" install -e ".[${extra}]" --no-index --find-links "${OFFLINE_WHEELS}"
    else
        "${PIP}" install -e ".[${extra}]" "${PIP_FLAGS[@]}" --trusted-host pypi.org --trusted-host files.pythonhosted.org
    fi
}

case "${ROLE}" in
    pc)
        echo "Installing PC speech service dependencies..."
        install_group "speech-pc"
        # Transitive dependencies may pull in the CPU-only onnxruntime package.
        # Replace it with onnxruntime-gpu since all target machines have NVIDIA GPUs.
        echo "Switching to onnxruntime-gpu..."
        "${PIP}" uninstall -y onnxruntime || true
        if [ -n "${OFFLINE_WHEELS}" ]; then
            "${PIP}" install "onnxruntime-gpu>=1.24,<1.25" --no-index --find-links "${OFFLINE_WHEELS}"
        else
            "${PIP}" install "onnxruntime-gpu>=1.24,<1.25" "${PIP_FLAGS[@]}"
        fi
        ;;
    bridge)
        echo "Installing EAI_BOX bridge dependencies (lightweight, no inference libs)..."
        install_group "speech-bridge"
        ;;
    all)
        echo "Installing all speech dependencies..."
        install_group "speech"
        echo "Switching to onnxruntime-gpu..."
        "${PIP}" uninstall -y onnxruntime || true
        if [ -n "${OFFLINE_WHEELS}" ]; then
            "${PIP}" install "onnxruntime-gpu>=1.24,<1.25" --no-index --find-links "${OFFLINE_WHEELS}"
        else
            "${PIP}" install "onnxruntime-gpu>=1.24,<1.25" "${PIP_FLAGS[@]}"
        fi
        ;;
    *)
        echo "Usage: $0 {pc|bridge|all}"
        echo "Optional env: PYTHON MIRROR PROXY OFFLINE_WHEELS"
        exit 1
        ;;
esac

echo ""
echo "Setup complete. Virtual environment: ${VENV_DIR}"
echo "Activate manually with: source ${VENV_DIR}/bin/activate"
echo "Start services with:    ${SCRIPT_DIR}/start.sh [pc|bridge|all]"
