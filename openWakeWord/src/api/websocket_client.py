"""
WebSocket 客户端示例

演示如何连接到唤醒词检测 WebSocket 服务。
"""

import asyncio
import json
import numpy as np
import sounddevice as sd
import websockets


class WakeWordWebSocketClient:
    """唤醒词检测 WebSocket 客户端"""

    def __init__(self, uri: str = "ws://localhost:8765"):
        """
        初始化客户端

        Args:
            uri: WebSocket 服务器地址
        """
        self.uri = uri
        self.sample_rate = 16000
        self.chunk_size = 1280  # 80ms

    async def send_audio(self, websocket):
        """发送音频数据"""
        print("开始发送音频数据...")

        def audio_callback(indata, frames, time_info, status):
            if status:
                print(f"音频状态: {status}")

            # 转换为 int16
            audio_int16 = (indata[:, 0] * 32767).astype(np.int16)

            # 发送到服务器
            asyncio.create_task(websocket.send(audio_int16.tobytes()))

        # 启动音频流
        with sd.InputStream(
            samplerate=self.sample_rate,
            channels=1,
            dtype="float32",
            blocksize=self.chunk_size,
            callback=audio_callback,
        ):
            while True:
                await asyncio.sleep(0.1)

    async def receive_results(self, websocket):
        """接收检测结果"""
        print("开始接收检测结果...")

        async for message in websocket:
            try:
                result = json.loads(message)

                if "error" in result:
                    print(f"错误: {result['error']}")
                elif "detected" in result:
                    if result["detected"]:
                        print(f"\n>>> 检测到唤醒词! 置信度: {result['probability']:.3f}, 第 {result['count']} 次 <<<")
                    elif result.get("is_speech", False) and result["probability"] >= 0.4:
                        # 接近阈值时显示指示
                        prob = result["probability"]
                        bar = "█" * int(prob * 20) + "░" * (20 - int(prob * 20))
                        print(f"\r[{bar}] {prob:.3f}", end="", flush=True)
                elif "stats" in result:
                    print(f"\n统计信息: {result['stats']}")
                elif "status" in result:
                    print(f"\n状态: {result['status']}")

            except Exception as e:
                print(f"解析结果时出错: {e}")

    async def run(self):
        """运行客户端"""
        print(f"连接到服务器: {self.uri}")

        async with websockets.connect(self.uri) as websocket:
            # 创建任务
            send_task = asyncio.create_task(self.send_audio(websocket))
            receive_task = asyncio.create_task(self.receive_results(websocket))

            # 等待任务完成
            await asyncio.gather(send_task, receive_task)


def main():
    """主函数"""
    import argparse

    parser = argparse.ArgumentParser(description="唤醒词检测 WebSocket 客户端")
    parser.add_argument("--uri", type=str, default="ws://localhost:8765", help="WebSocket 服务器地址")
    args = parser.parse_args()

    client = WakeWordWebSocketClient(uri=args.uri)

    try:
        asyncio.run(client.run())
    except KeyboardInterrupt:
        print("\n客户端已停止")


if __name__ == "__main__":
    main()
