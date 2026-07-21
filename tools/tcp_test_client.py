"""从 Windows 向 AUBO PE 发送一组 Base 坐标。"""

import argparse
import socket


# ============================================================
# 模块1：通信参数配置
# ============================================================

# AUBO PE 虚拟机在 VMware NAT 网络中的 IP 地址。
PE_IP = "192.168.247.128"

# 必须与 PE 脚本 tcp.server.listen(port) 中的端口一致。
PE_PORT = 6666

# 连接或等待回复超过该时间后停止，避免程序无限等待。
TIMEOUT_SECONDS = 10


def parse_args() -> argparse.Namespace:
    """读取命令行中的坐标和可选网络参数。"""

    parser = argparse.ArgumentParser(
        description="向 AUBO PE 发送 Base 坐标系 XYZ（单位：米）"
    )
    parser.add_argument("x", type=float, help="Base 坐标 X，单位 m")
    parser.add_argument("y", type=float, help="Base 坐标 Y，单位 m")
    parser.add_argument("z", type=float, help="物体表面 Z，单位 m")
    parser.add_argument("--ip", default=PE_IP, help="AUBO PE IP 地址")
    parser.add_argument("--port", type=int, default=PE_PORT, help="TCP 端口")
    return parser.parse_args()


def main() -> None:
    """连接 PE、发送测试坐标并打印 PE 的回复。"""

    args = parse_args()
    message = f"{args.x:.6f},{args.y:.6f},{args.z:.6f}"

    # ========================================================
    # 模块2：创建 TCP 客户端
    # ========================================================
    print(f"准备连接 AUBO PE：{args.ip}:{args.port}")

    # with 代码块结束时会自动关闭网络连接。
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client:
        client.settimeout(TIMEOUT_SECONDS)

        # ====================================================
        # 模块3：连接 PE 服务器
        # ====================================================
        client.connect((args.ip, args.port))
        print("已连接 AUBO PE")

        # ====================================================
        # 模块4：发送测试坐标
        # ====================================================
        client.sendall(message.encode("utf-8"))
        print(f"已发送：{message}")

        # ====================================================
        # 模块5：接收 PE 的确认回复
        # ====================================================
        reply_bytes = client.recv(1024)
        reply_text = reply_bytes.decode("utf-8")
        print(f"PE 回复：{reply_text}")

    # ========================================================
    # 模块6：连接已自动关闭
    # ========================================================
    print("通信测试结束")


if __name__ == "__main__":
    try:
        main()
    except ConnectionRefusedError:
        print("连接被拒绝：请先在 PE 中启动 TCP_Test 工程。")
    except TimeoutError:
        print("连接超时：请检查 PE 工程是否正在运行，以及 IP 和端口是否一致。")
    except OSError as error:
        print(f"通信失败：{error}")
