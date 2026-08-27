# SPDX-License-Identifier: Apache-2.0
"""VisionMaster TCP 协议全面测试。

测试内容：六色命令、边界输入、同连接连续请求、非法后恢复。

用法：
    python tools/vm_tcp_test/main.py [--host 192.168.0.200] [--port 8000]
"""

import argparse
import socket

parser = argparse.ArgumentParser(description="VM TCP 协议测试")
parser.add_argument("--host", default="192.168.0.200")
parser.add_argument("--port", type=int, default=8000)
args = parser.parse_args()

H, P = args.host, args.port


def req(raw, t=4):
    try:
        c = socket.create_connection((H, P), timeout=t)
        c.settimeout(t)
        c.sendall(raw)
        r = c.recv(4096)
        c.close()
        return r
    except Exception as e:
        return f"<{type(e).__name__}>".encode()


print("== 六色 ==")
for x in ["RED", "ORANGE", "YELLOW", "GREEN", "BLUE", "PURPLE"]:
    print(f"  {x:7}-> {req(x.encode() + b'\r\n')!r}")
print("== 边界 ==")
for raw, label in [
    (b"\r\n", "空CRLF"),
    (b"", "完全空"),
    (b"PINK\r\n", "非法"),
    (b"B_RED\r\n", "旧B_RED"),
    (b"red\r\n", "小写"),
    (b"  RED  \r\n", "带空格"),
    (b"RED", "无CRLF"),
]:
    print(f"  {label:8}{raw!r:18}-> {req(raw)!r}")
print("== 同连接连续 ==")
c = socket.create_connection((H, P), timeout=4)
c.settimeout(4)
for x in [b"RED\r\n", b"YELLOW\r\n", b"PURPLE\r\n"]:
    c.sendall(x)
    try:
        print(f"  {x.strip().decode():7}-> {c.recv(4096)!r}")
    except Exception as e:
        print(f"  {x.strip().decode():7}-> <{type(e).__name__}>")
        break
c.close()
print("== 非法后恢复 ==")
c = socket.create_connection((H, P), timeout=4)
c.settimeout(4)
c.sendall(b"PINK\r\n")
try:
    print("  PINK ->", c.recv(4096))
except Exception as e:
    print("  PINK ->", f"<{type(e).__name__}>")
c.sendall(b"RED\r\n")
try:
    print("  RED  ->", c.recv(4096))
except Exception as e:
    print("  RED  ->", f"<{type(e).__name__}>")
c.close()
