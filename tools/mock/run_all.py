"""一键启动所有 mock 服务，用于联合调试。

启动：
    python tools/mock/run_all.py

会同时启动：
    - VisionMaster 模拟服务端 (TCP :8000)
    - EAI_BOX 语音模拟服务端 (HTTP/WS :8765)
    - 提示用户手动启动 AUBO 模拟客户端（因为它是客户端，需要 Agent 先启动）

按 Ctrl+C 停止所有服务。
"""

import multiprocessing
import sys
import time


def run_vm_server():
    from tools.mock.vm_server import run_server
    run_server("0.0.0.0", 8000)


def run_speech_server():
    import uvicorn
    from tools.mock.speech_server import app
    uvicorn.run(app, host="0.0.0.0", port=8765, log_level="warning")


def main():
    print("=" * 60)
    print("  具身智能 Agent — Mock 服务联合调试")
    print("=" * 60)
    print()
    print("启动以下模拟服务：")
    print("  [1] VisionMaster TCP 服务端  → 0.0.0.0:8000")
    print("  [2] EAI_BOX 语音服务端       → 0.0.0.0:8765")
    print()
    print("AUBO 机械臂模拟客户端需要 Agent 先启动后再运行：")
    print("  python tools/mock/aubo_client.py --server 127.0.0.1 --port 8888")
    print()
    print("按 Ctrl+C 停止所有服务")
    print("-" * 60)

    processes = []

    vm_proc = multiprocessing.Process(target=run_vm_server, name="vm_server", daemon=True)
    vm_proc.start()
    processes.append(vm_proc)
    print("[启动] VisionMaster Mock → :8000")

    speech_proc = multiprocessing.Process(target=run_speech_server, name="speech_server", daemon=True)
    speech_proc.start()
    processes.append(speech_proc)
    print("[启动] Speech Mock → :8765")

    print()
    print("所有 Mock 服务已启动，等待 Agent 连接...")
    print()

    try:
        while True:
            time.sleep(1)
            for p in processes:
                if not p.is_alive():
                    print(f"[警告] {p.name} 已退出")
    except KeyboardInterrupt:
        print("\n[停止] 正在关闭所有 Mock 服务...")
        for p in processes:
            p.terminate()
        for p in processes:
            p.join(timeout=3)
        print("[完成] 所有服务已停止")


if __name__ == "__main__":
    multiprocessing.set_start_method("spawn", force=True)
    main()
