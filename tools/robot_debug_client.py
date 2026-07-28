"""最小 TCP 客户端：连接机器人，等待接收一条消息后退出。"""

import socket
import sys

host = sys.argv[1] if len(sys.argv) > 1 else "192.168.0.210"
port = int(sys.argv[2]) if len(sys.argv) > 2 else 8000

print(f"连接 {host}:{port} ...")
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
s.settimeout(30)
s.connect((host, port))
print("已连接，等待对端发送...")

data = s.recv(1024)
print(f"收到: {data!r}")
s.close()
