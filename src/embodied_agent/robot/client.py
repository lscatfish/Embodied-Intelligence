"""AUBO 机械臂 TCP 控制客户端。PC 作为 TCP 服务端，等待 AUBO 连接。"""

from __future__ import annotations

import socket
import threading

from embodied_agent.robot.pose import RobotPose


class RobotClient:
    """AUBO 机械臂 TCP 控制客户端。

    PC 作为 TCP 服务端监听，AUBO Lua 脚本作为客户端连接。
    每个方法 = 一个原子命令，发送后等待响应。
    """

    def __init__(self, host: str = "0.0.0.0", port: int = 8888, timeout: float = 30.0):
        self._host = host
        self._port = port
        self._timeout = timeout
        self._server_sock: socket.socket | None = None
        self._conn: socket.socket | None = None
        self._lock = threading.Lock()
        self._recv_buf = ""

    # ─── 连接管理 ───

    def start_server(self, accept_timeout: float = 60.0) -> bool:
        """启动 TCP 服务端，等待 AUBO 连接。"""
        if self._conn is not None:
            return True
        try:
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind((self._host, self._port))
            srv.listen(1)
            srv.settimeout(accept_timeout)
            self._server_sock = srv
            conn, _ = srv.accept()
            conn.settimeout(self._timeout)
            self._conn = conn
            return True
        except OSError:
            self._cleanup()
            return False

    def disconnect(self) -> None:
        """断开连接并关闭服务端。"""
        self._cleanup()

    def _cleanup(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except OSError:
                pass
            self._conn = None
        if self._server_sock is not None:
            try:
                self._server_sock.close()
            except OSError:
                pass
            self._server_sock = None
        self._recv_buf = ""

    @property
    def is_connected(self) -> bool:
        """AUBO 是否已连接。"""
        return self._conn is not None

    # ─── 底层收发 ───

    def _send_command(self, cmd: str) -> str:
        """发送命令（自动追加 LF），等待响应行。"""
        if self._conn is None:
            raise ConnectionError("AUBO 未连接")
        with self._lock:
            try:
                self._conn.sendall((cmd + "\n").encode("ascii"))
                return self._recv_line()
            except OSError as exc:
                self._cleanup()
                raise ConnectionError(f"AUBO 通信失败: {exc}") from exc

    def _recv_line(self) -> str:
        """接收一行响应（LF 结尾）。"""
        assert self._conn is not None
        while "\n" not in self._recv_buf:
            chunk = self._conn.recv(4096)
            if not chunk:
                self._cleanup()
                raise ConnectionError("AUBO 断开连接")
            self._recv_buf += chunk.decode("ascii", errors="replace")
        line, self._recv_buf = self._recv_buf.split("\n", 1)
        return line.rstrip("\r")

    def _send_and_expect_ok(self, cmd: str) -> bool:
        """发送命令，期望返回 OK。"""
        resp = self._send_command(cmd)
        return resp == "OK"

    # ─── 绝对运动 ───

    def move_joint(self, x: float, y: float, z: float, qw: float, qx: float, qy: float, qz: float) -> bool:
        """关节运动到绝对位姿。"""
        return self._send_and_expect_ok(f"MOVEJ,{x},{y},{z},{qw},{qx},{qy},{qz}")

    def move_line(self, x: float, y: float, z: float, qw: float, qx: float, qy: float, qz: float) -> bool:
        """直线运动到绝对位姿。"""
        return self._send_and_expect_ok(f"MOVEL,{x},{y},{z},{qw},{qx},{qy},{qz}")

    # ─── 相对运动 ───

    def move_rel(self, dx: float, dy: float, dz: float) -> bool:
        """相对当前位置平移（米）。"""
        return self._send_and_expect_ok(f"MOVE_REL,{dx},{dy},{dz}")

    def rotate_rel(self, droll: float, dpitch: float, dyaw: float) -> bool:
        """相对当前姿态旋转（弧度）。"""
        return self._send_and_expect_ok(f"ROTATE_REL,{droll},{dpitch},{dyaw}")

    def descend(self, distance: float) -> bool:
        """从当前位置直线下降 N 米。"""
        return self._send_and_expect_ok(f"DESCEND,{distance}")

    def ascend(self, distance: float) -> bool:
        """从当前位置直线上升 N 米。"""
        return self._send_and_expect_ok(f"ASCEND,{distance}")

    # ─── 快捷运动 ───

    def go_home(self) -> bool:
        """关节运动回原点（拍照位）。"""
        return self._send_and_expect_ok("HOME")

    # ─── I/O 控制 ───

    def grip(self) -> bool:
        """吸盘吸取。"""
        return self._send_and_expect_ok("GRIP")

    def release(self) -> bool:
        """吸盘释放。"""
        return self._send_and_expect_ok("RELEASE")

    def light_on(self) -> bool:
        """开启光源。"""
        return self._send_and_expect_ok("LIGHT_ON")

    def light_off(self) -> bool:
        """关闭光源。"""
        return self._send_and_expect_ok("LIGHT_OFF")

    # ─── 查询 ───

    def get_pose(self) -> RobotPose:
        """获取当前末端位姿。"""
        resp = self._send_command("GETPOSE")
        return RobotPose.from_command_string(resp)

    # ─── 控制 ───

    def set_speed(self, speed: float) -> bool:
        """设置末端速度 (m/s)。"""
        return self._send_and_expect_ok(f"SPEED,{speed}")

    def stop(self) -> bool:
        """急停。"""
        return self._send_and_expect_ok("STOP")
