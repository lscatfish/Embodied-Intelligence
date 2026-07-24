"""模拟 AUBO 机械臂 TCP 客户端。

AUBO 机械臂是 TCP 客户端，连接 Agent（PC 服务端）。
本脚本模拟机械臂行为：发送 CAPTURE 请求，等待 TASK 回复，执行后发 DONE。

用法：
    python tools/mock/aubo_client.py [--server 127.0.0.1] [--port 8888]
"""

import argparse
import socket
import time


def run_client(server_ip: str, server_port: int, task_count: int = 6) -> None:
    """模拟 AUBO 机械臂的完整任务流程。"""
    print(f"[AUBO Mock] 连接 Agent 服务端 {server_ip}:{server_port}...")

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.connect((server_ip, server_port))
        print("[AUBO Mock] 已连接")

        receive_buffer = ""

        for task_id in range(1, task_count + 1):
            # 发送 CAPTURE 请求
            msg = f"CAPTURE,{task_id}\n"
            sock.sendall(msg.encode("ascii"))
            print(f"[AUBO Mock] -> Agent: {msg.strip()}")

            # 等待 TASK 回复
            while "\n" not in receive_buffer:
                data = sock.recv(4096)
                if not data:
                    print("[AUBO Mock] Agent 断开连接")
                    return
                receive_buffer += data.decode("ascii")

            line, receive_buffer = receive_buffer.split("\n", 1)
            if line.endswith("\r"):
                line = line[:-1]
            print(f"[AUBO Mock] <- Agent: {line}")

            # 解析 TASK 回复
            fields = line.split(",")
            if fields[0] != "TASK":
                print(f"[AUBO Mock] 非预期回复: {line}")
                continue

            # 模拟运动执行（等待 1 秒）
            print(f"[AUBO Mock] 执行第 {task_id} 个任务（模拟运动 1s）...")
            time.sleep(1.0)

            # 发送 DONE
            done_msg = f"DONE,{task_id}\n"
            sock.sendall(done_msg.encode("ascii"))
            print(f"[AUBO Mock] -> Agent: {done_msg.strip()}")

        # 全部完成
        time.sleep(0.5)
        sock.sendall(b"ALL_DONE\n")
        print("[AUBO Mock] -> Agent: ALL_DONE")
        print("[AUBO Mock] 全部任务完成")


def main() -> None:
    parser = argparse.ArgumentParser(description="模拟 AUBO 机械臂 TCP 客户端")
    parser.add_argument("--server", default="127.0.0.1", help="Agent 服务端 IP")
    parser.add_argument("--port", type=int, default=8888, help="Agent 服务端端口")
    parser.add_argument("--tasks", type=int, default=6, help="任务数量")
    args = parser.parse_args()
    try:
        run_client(args.server, args.port, args.tasks)
    except KeyboardInterrupt:
        print("\n[AUBO Mock] 已停止")
    except ConnectionRefusedError:
        print(f"[AUBO Mock] 无法连接 {args.server}:{args.port}，Agent 是否已启动？")


if __name__ == "__main__":
    main()
