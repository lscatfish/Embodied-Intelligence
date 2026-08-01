"""
WebSocket 服务器

提供实时唤醒词检测的 WebSocket 服务。
"""

import asyncio
import json
import pickle
from pathlib import Path
from typing import Optional

import numpy as np
import websockets
from websockets.server import WebSocketServerProtocol

from detector.enhanced_detector import EnhancedWakeWordDetector
from models.neural_classifier import WakeWordClassifier


class WakeWordWebSocketServer:
    """唤醒词检测 WebSocket 服务器"""

    def __init__(
        self,
        melspec_path: Path,
        embedding_path: Path,
        classifier_path: Path,
        host: str = "0.0.0.0",
        port: int = 8765,
        model_type: str = "mlp",
        device: str = "cpu",
    ):
        """
        初始化 WebSocket 服务器

        Args:
            melspec_path: melspectrogram 模型路径
            embedding_path: embedding 模型路径
            classifier_path: 分类器模型路径
            host: 监听地址
            port: 监听端口
            model_type: 模型类型
            device: 计算设备
        """
        self.host = host
        self.port = port
        self.model_type = model_type
        self.device = device

        # 加载分类器
        self.classifier = self._load_classifier(classifier_path)

        # 创建检测器
        self.detector = EnhancedWakeWordDetector(
            melspec_path=melspec_path,
            embedding_path=embedding_path,
            classifier=self.classifier,
            n_feature_frames=16,
            vad_threshold=0.5,
            detection_threshold=0.6,
            cooldown_seconds=2.0,
            use_vad=True,
            use_noise_suppression=True,
            device=device,
        )

        # 连接的客户端
        self.clients = set()

    def _load_classifier(self, classifier_path: Path):
        """加载分类器"""
        if self.model_type in ["mlp", "cnn1d"]:
            return WakeWordClassifier.load(classifier_path, device=self.device)
        else:
            with open(classifier_path, "rb") as f:
                data = pickle.load(f)
            return data["model"]

    async def register(self, websocket: WebSocketServerProtocol):
        """注册客户端"""
        self.clients.add(websocket)
        print(f"客户端已连接: {websocket.remote_address}")

    async def unregister(self, websocket: WebSocketServerProtocol):
        """注销客户端"""
        self.clients.remove(websocket)
        print(f"客户端已断开: {websocket.remote_address}")

    async def handle_audio(self, websocket: WebSocketServerProtocol, audio_data: bytes):
        """
        处理音频数据

        Args:
            websocket: WebSocket 连接
            audio_data: 音频数据 (bytes)
        """
        try:
            # 转换为 numpy 数组
            audio_int16 = np.frombuffer(audio_data, dtype=np.int16)

            # 处理音频块
            result = self.detector.process_audio_chunk(audio_int16)

            if result is not None:
                # 发送结果
                await websocket.send(json.dumps(result))

        except Exception as e:
            print(f"处理音频时出错: {e}")
            await websocket.send(json.dumps({"error": str(e)}))

    async def handle_message(self, websocket: WebSocketServerProtocol, message: str):
        """
        处理文本消息

        Args:
            websocket: WebSocket 连接
            message: 消息内容
        """
        try:
            data = json.loads(message)
            command = data.get("command")

            if command == "reset":
                # 重置检测器
                self.detector.reset()
                await websocket.send(json.dumps({"status": "reset"}))

            elif command == "get_stats":
                # 获取统计信息
                stats = self.detector.get_stats()
                await websocket.send(json.dumps({"stats": stats}))

            elif command == "set_threshold":
                # 设置检测阈值
                threshold = data.get("threshold")
                if threshold is not None:
                    self.detector.detection_threshold = threshold
                    await websocket.send(json.dumps({"status": "threshold_set", "threshold": threshold}))

            elif command == "set_vad_threshold":
                # 设置 VAD 阈值
                vad_threshold = data.get("vad_threshold")
                if vad_threshold is not None and self.detector.vad is not None:
                    self.detector.vad.threshold = vad_threshold
                    await websocket.send(json.dumps({"status": "vad_threshold_set", "vad_threshold": vad_threshold}))

            else:
                await websocket.send(json.dumps({"error": "未知命令"}))

        except Exception as e:
            print(f"处理消息时出错: {e}")
            await websocket.send(json.dumps({"error": str(e)}))

    async def handler(self, websocket: WebSocketServerProtocol, path: str):
        """
        WebSocket 连接处理器

        Args:
            websocket: WebSocket 连接
            path: 请求路径
        """
        # 注册客户端
        await self.register(websocket)

        try:
            async for message in websocket:
                if isinstance(message, bytes):
                    # 二进制消息（音频数据）
                    await self.handle_audio(websocket, message)
                else:
                    # 文本消息（控制命令）
                    await self.handle_message(websocket, message)

        except websockets.exceptions.ConnectionClosed:
            pass
        finally:
            # 注销客户端
            await self.unregister(websocket)

    async def start(self):
        """启动服务器"""
        print(f"启动 WebSocket 服务器: ws://{self.host}:{self.port}")
        async with websockets.serve(self.handler, self.host, self.port):
            await asyncio.Future()  # 永远运行

    def run(self):
        """运行服务器"""
        asyncio.run(self.start())


def main():
    """主函数"""
    import argparse

    parser = argparse.ArgumentParser(description="唤醒词检测 WebSocket 服务器")
    parser.add_argument("--host", type=str, default="0.0.0.0", help="监听地址")
    parser.add_argument("--port", type=int, default=8765, help="监听端口")
    parser.add_argument("--model-type", type=str, default="mlp", choices=["mlp", "cnn1d", "sgd"], help="模型类型")
    parser.add_argument("--device", type=str, default="cpu", choices=["cpu", "cuda"], help="计算设备")
    args = parser.parse_args()

    # 模型路径
    MODELS_DIR = Path(__file__).parent.parent.parent / "models"
    OUTPUT_DIR = Path(__file__).parent.parent / "output"

    melspec_path = MODELS_DIR / "melspectrogram.onnx"
    embedding_path = MODELS_DIR / "embedding_model.onnx"

    if args.model_type in ["mlp", "cnn1d"]:
        classifier_path = OUTPUT_DIR / f"xiaoju_wakeword_{args.model_type}.pkl"
    else:
        classifier_path = OUTPUT_DIR / "xiaoju_wakeword.pkl"

    if not classifier_path.exists():
        print(f"错误: 模型文件不存在: {classifier_path}")
        print(f"请先运行: uv run python train_neural.py --model-type {args.model_type}")
        return

    # 创建并启动服务器
    server = WakeWordWebSocketServer(
        melspec_path=melspec_path,
        embedding_path=embedding_path,
        classifier_path=classifier_path,
        host=args.host,
        port=args.port,
        model_type=args.model_type,
        device=args.device,
    )

    server.run()


if __name__ == "__main__":
    main()
