"""模拟总控电脑，供 AUBO 机械臂 TCP 协议和运动流程调试使用。"""

import socket
from collections.abc import Callable
from dataclasses import dataclass


# ============================================================
# 用户配置区：通常只需要修改下面六个坐标
# ============================================================

LISTEN_IP = "0.0.0.0"
LISTEN_PORT = 8888
TASK_COUNT = 6

# Base 坐标系，X/Y 单位为米，Rz 单位为弧度。
PICK_X = 0.300
PICK_Y = -0.200
PICK_RZ = 0.000

PLACE_X = 0.400
PLACE_Y = -0.100
PLACE_RZ = 0.000


@dataclass(frozen=True)
class MockTaskConfig:
    """模拟总控的监听参数和固定测试坐标。"""

    listen_ip: str = LISTEN_IP
    listen_port: int = LISTEN_PORT
    task_count: int = TASK_COUNT
    pick_x: float = PICK_X
    pick_y: float = PICK_Y
    pick_rz: float = PICK_RZ
    place_x: float = PLACE_X
    place_y: float = PLACE_Y
    place_rz: float = PLACE_RZ

    def task_message(self, task_id: int) -> str:
        """生成不含换行符的 TASK 报文。"""

        return (
            f"TASK,{task_id},"
            f"{self.pick_x:.6f},{self.pick_y:.6f},{self.pick_rz:.6f},"
            f"{self.place_x:.6f},{self.place_y:.6f},{self.place_rz:.6f}"
        )


def handle_message(
    message: str,
    config: MockTaskConfig,
) -> tuple[str | None, bool]:
    """处理一条完整报文，返回回复内容和是否结束服务端。"""

    if message == "ALL_DONE":
        print("AUBO 已报告：全部任务完成")
        return None, True

    fields = message.split(",")
    command = fields[0] if fields else ""

    if command == "CAPTURE" and len(fields) == 2:
        try:
            task_id = int(fields[1])
        except ValueError:
            print(f"协议警告：CAPTURE 任务编号不是整数：{message}")
            return None, False

        if not 1 <= task_id <= config.task_count:
            print(f"协议警告：任务编号超出 1..{config.task_count}：{task_id}")
            return None, False

        return config.task_message(task_id), False

    if command == "DONE" and len(fields) == 2:
        print(f"第 {fields[1]} 轮任务已完成")
        return None, False

    if command == "ERROR" and len(fields) >= 3:
        print(
            f"第 {fields[1]} 轮发生错误：{','.join(fields[2:])}；"
            "等待机械臂重新发送同一编号的 CAPTURE"
        )
        return None, False

    print(f"协议警告：无法识别的报文：{message}")
    return None, False


def run_server(
    config: MockTaskConfig,
    ready_callback: Callable[[int], None] | None = None,
) -> None:
    """监听一个 AUBO 客户端，按 LF 分帧处理到 ALL_DONE 或断连。"""

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((config.listen_ip, config.listen_port))
        listener.listen(1)

        actual_port = listener.getsockname()[1]
        print(f"模拟总控正在监听 {config.listen_ip}:{actual_port}")
        print("等待 AUBO 连接……")

        if ready_callback is not None:
            ready_callback(actual_port)

        connection, address = listener.accept()
        with connection:
            print(f"AUBO 已连接：{address[0]}:{address[1]}")
            receive_buffer = ""

            while True:
                chunk = connection.recv(4096)

                if not chunk:
                    print("AUBO 已断开连接")
                    return

                try:
                    receive_buffer += chunk.decode("ascii")
                except UnicodeDecodeError as error:
                    print(f"协议错误：收到非 ASCII 数据：{error}")
                    return

                while "\n" in receive_buffer:
                    message, receive_buffer = receive_buffer.split("\n", 1)
                    if message.endswith("\r"):
                        message = message[:-1]

                    print(f"AUBO -> PC: {message}")
                    reply, should_stop = handle_message(message, config)

                    if reply is not None:
                        connection.sendall((reply + "\n").encode("ascii"))
                        print(f"PC -> AUBO: {reply}")

                    if should_stop:
                        print("测试完成，正在关闭模拟总控")
                        return


def main() -> None:
    """使用文件顶部配置启动模拟总控。"""

    config = MockTaskConfig()
    print("AUBO 模拟总控（仅用于调试，不连接 VisionMaster）")
    print(
        "固定抓取点："
        f"({config.pick_x:.6f}, {config.pick_y:.6f}, {config.pick_rz:.6f})"
    )
    print(
        "固定放置点："
        f"({config.place_x:.6f}, {config.place_y:.6f}, {config.place_rz:.6f})"
    )
    run_server(config)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n用户停止了模拟总控")
    except OSError as error:
        print(f"网络错误：{error}")
