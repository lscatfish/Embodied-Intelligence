#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# 盒子麦克风增益归一（2026-09-18 现场故障修复，issue 待补）。
#
# 背景：ALC256 模拟输入默认增益被调爆——Mic Boost +30dB 与 Capture +30dB 叠加
# 共 +60dB，麦克风把环境音放大成满幅削顶噪声（静音 RMS≈0.70、26% 样本削顶）。
# Silero VAD 把这种持续噪声当"语音"，永远等不到 800ms 静音 → 分段膨胀
# （现场实测 13s/37s/218s）→ ASR 解码一坨噪声出垃圾（'language'/环境音抄录）。
# 降回正常增益后 VAD 分段（1.3s）、ASR 识别立即恢复。
#
# 用法：在盒子执行 `bash fix_mic_gain.sh`；持久化（重启不丢）需 sudo：
#       sudo alsactl store
# 注意：alsactl store 会覆盖 /var/lib/alsa/asound.state，执行前可先备份。

set -euo pipefail

# 定位 ALC256 模拟输入所在声卡（fallback 1）
CARD="$(arecord -l 2>/dev/null | sed -n 's/^card \([0-9]*\):.*ALC256.*/\1/p' | head -1)"
CARD="${CARD:-1}"

echo "== 调整前 =="
amixer -c "${CARD}" sget 'Mic Boost' 2>/dev/null | tail -3 || true
amixer -c "${CARD}" sget 'Capture' 2>/dev/null | tail -3 || true

# Mic Boost 3(+30dB) → 0(0dB)；Capture 63(+30dB) → 60%(+11.25dB)。合计约 -49dB。
amixer -c "${CARD}" sset 'Mic Boost' 0 >/dev/null
amixer -c "${CARD}" sset 'Capture' 60% >/dev/null

echo "== 调整后 =="
amixer -c "${CARD}" sget 'Mic Boost' 2>/dev/null | tail -3 || true
amixer -c "${CARD}" sget 'Capture' 2>/dev/null | tail -3 || true

echo "麦克风增益已归一（Mic Boost 0dB / Capture 60%）。"
echo "当前为运行时生效；重启后失效，持久化请执行：sudo alsactl store"
