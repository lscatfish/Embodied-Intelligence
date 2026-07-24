"""模拟 VisionMaster TCP 服务端。

Agent 作为 TCP 客户端连接本服务。
协议：CRLF 分隔，命令如 B_RED\r\n，返回多物体坐标。

用法：
    python tools/mock/vm_server.py [--port 8000]
"""

import argparse
import socket
import threading

# 模拟检测数据：每个命令返回的物体列表 [(x_mm, y_mm, w, h, angle), ...]
MOCK_DETECTIONS: dict[str, list[tuple[float, float, float, float, float]]] = {
    "B_RED": [(40.2, -15.3, 30.0, 30.0, 2.1)],
    "B_ORANGE": [(65.8, 10.1, 30.0, 30.0, -1.5)],
    "B_YELLOW": [(-20.4, 35.7, 30.0, 30.0, 0.8)],
    "B_GREEN": [(-55.1, -40.2, 30.0, 30.0, 3.2)],
    "B_BLUE": [(10.0, 55.6, 30.0, 30.0, -0.5)],
    "B_PURPLE": [(-35.9, -60.8, 30.0, 30.0, 1.0)],
    "T_RED": [
        (10.5, 30.2, 30.0, 30.0, 0.0),
        (-45.0, 12.3, 30.0, 30.0, 0.0),
    ],
    "T_ORANGE": [(-15.3, 30.2, 30.0, 30.0, 0.0)],
    "T_YELLOW": [(-41.1, 30.2, 30.0, 30.0, 0.0)],
    "T_GREEN": [(10.5, 0.8, 30.0, 30.0, 0.0)],
    "T_BLUE": [(-15.3, 0.8, 30.0, 30.0, 0.0)],
    "T_PURPLE": [(-41.1, 0.8, 30.0, 30.0, 0.0)],
    "CAPTURE": [],
}


def build_response(command: str) -> str:
    """根据命令构建多物体响应。

    格式与 VmResponseParser 一致：每行一个物体，CRLF 分隔，
    行格式 BRANCH;<CMD>;<X>;<Y>;<W>;<H>;<ANGLE>;（无数量字段）。
    无检测结果时返回一个解析器会跳过的占位行。
    """
    objects = MOCK_DETECTIONS.get(command, [])
    if not objects:
        return f"BRANCH;{command};EMPTY;\r\n"
    lines = [
        f"BRANCH;{command};{x:.3f};{y:.3f};{w:.3f};{h:.3f};{angle:.3f};"
        for x, y, w, h, angle in objects
    ]
    return "\r\n".join(lines) + "\r\n"


def handle_client(conn: socket.socket, addr: tuple[str, int]) -> None:
    """处理单个客户端连接。"""
    print(f"[VM Mock] 客户端已连接: {addr[0]}:{addr[1]}")
    buffer = ""
    try:
        while True:
            data = conn.recv(4096)
            if not data:
                break
            buffer += data.decode("ascii")
            while "\r\n" in buffer:
                line, buffer = buffer.split("\r\n", 1)
                command = line.strip()
                if not command:
                    continue
                print(f"[VM Mock] 收到命令: {command}")
                response = build_response(command)
                conn.sendall(response.encode("ascii"))
                print(f"[VM Mock] 响应: {response.strip()}")
    except (ConnectionResetError, BrokenPipeError):
        pass
    finally:
        conn.close()
        print(f"[VM Mock] 客户端断开: {addr[0]}:{addr[1]}")


def run_server(host: str = "0.0.0.0", port: int = 8000) -> None:
    """启动模拟 VM TCP 服务端。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((host, port))
        srv.listen(4)
        print(f"[VM Mock] VisionMaster 模拟服务监听 {host}:{port}")
        print("[VM Mock] 等待 Agent 连接...")
        while True:
            conn, addr = srv.accept()
            t = threading.Thread(target=handle_client, args=(conn, addr), daemon=True)
            t.start()


def main() -> None:
    parser = argparse.ArgumentParser(description="模拟 VisionMaster TCP 服务端")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    try:
        run_server(args.host, args.port)
    except KeyboardInterrupt:
        print("\n[VM Mock] 已停止")


if __name__ == "__main__":
    main()
