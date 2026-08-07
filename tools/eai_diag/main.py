"""EAI_BOX 卡死瞬间取证：SSH 采集 bridge 进程/本地日志/网络/内存证据。

用途：语音链路"黑洞"（盒子停止响应 58~116s）复现期间，在卡死窗口内运行，
采集盒子侧的地面真相，区分两类根因：
  A. bridge 进程/事件循环冻结（进程在但日志不推进、无 aplay）
  B. 盒子↔PC 链路停滞（进程健康、本地日志在推进、网卡有错误/丢包）

用法：
    uv run python tools/eai_diag/main.py [--host 192.168.0.197] [--user lscatfish] [--password ***]
"""

from __future__ import annotations

import argparse

import paramiko

_COMMANDS = [
    ("bridge 进程", "pgrep -fa 'eai_bridge|bridge_dist|python' | grep -v grep || echo 'NO BRIDGE PROCESS'"),
    (
        "服务状态",
        "XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user status eai-bridge.service --no-pager -l | head -25",
    ),
    (
        "本地日志（地面真相）",
        "XDG_RUNTIME_DIR=/run/user/$(id -u) journalctl --user -u eai-bridge.service -n 60 --no-pager",
    ),
    ("aplay 进程", "pgrep -fa aplay || echo 'no aplay'"),
    ("残留 WAV", "ls -la /tmp/eai_box_tts_* 2>/dev/null || echo 'no tmp wav'"),
    ("内存", "free -m"),
    ("网卡统计", "ip -s link 2>/dev/null | tail -30"),
    (
        "网络连通（回 PC）",
        "timeout 3 bash -c 'echo > /dev/tcp/192.168.0.100/8765' && echo 'PC:8765 reachable' || echo 'PC:8765 UNREACHABLE'",
    ),
]


def main() -> int:
    parser = argparse.ArgumentParser(description="EAI_BOX 卡死取证")
    parser.add_argument("--host", default="192.168.0.197")
    parser.add_argument("--user", default="lscatfish")
    parser.add_argument("--password", default="qqert12345")
    args = parser.parse_args()

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(
        args.host, username=args.user, password=args.password, timeout=8, allow_agent=False, look_for_keys=False
    )
    try:
        for title, command in _COMMANDS:
            print(f"\n{'=' * 20} {title} {'=' * 20}")
            _, stdout, stderr = client.exec_command(command, timeout=15)
            out = (
                stdout.read().decode("utf-8", errors="replace") + stderr.read().decode("utf-8", errors="replace")
            ).strip()
            print(out or "(无输出)")
    finally:
        client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
