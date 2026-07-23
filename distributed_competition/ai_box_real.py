"""
AI 盒子客户端 — 语音采集和 Socket 通信

功能：
1. 语音唤醒和识别
2. Socket 通信与 PC 端
3. 本地处理 chat 功能
4. 接收 PC 端结果并播报

使用：
    python ai_box_real.py --pc-host 192.168.1.100 --pc-port 8765
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict

# 项目路径
_SCRIPT_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _SCRIPT_DIR.parent / "aubo_dev"
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from ai_box_voice import VoiceController, TtsSpeaker


class AiBoxRealClient:
    """AI 盒子客户端"""

    def __init__(self, pc_host: str, pc_port: int):
        self.pc_host = pc_host
        self.pc_port = pc_port
        self.pc_socket = None
        self.voice_ctrl = None
        self.tts = None
        self.running = False
        self.woken_up = False
        self.processing_task = False  # 添加任务处理状态标志
        
        # 日志文件路径（带时间戳，避免冲突）
        timestamp = time.strftime("%Y%m%d_%H%M%S")
        # AI盒子日志放在用户目录下，避免权限问题
        log_dir = Path.home() / "ai_box_logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        self.log_file = log_dir / f"ai_box_real_{timestamp}.txt"
        # 打印日志文件路径，方便调试
        print(f"[系统] AI盒子日志文件: {self.log_file}")
        
        self._write_log(f"AI 盒子客户端初始化，日志文件: {self.log_file}")

    def _write_log(self, message: str) -> None:
        """写入日志"""
        try:
            timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
            log_line = f"[{timestamp}] {message}\n"
            with open(self.log_file, "a", encoding="utf-8") as f:
                f.write(log_line)
            print(message)
        except Exception as e:
            print(f"日志写入失败: {e}")

    def initialize_voice(self) -> bool:
        """初始化语音模块"""
        self._write_log("初始化语音模块...")
        
        try:
            self.voice_ctrl = VoiceController()
            if not self.voice_ctrl.ensure_ready():
                self._write_log("语音识别初始化失败")
                return False
                
            self.tts = TtsSpeaker()
            if not self.tts.ensure_ready():
                self._write_log("语音播报初始化失败")
                return False
                
            self._write_log("语音模块初始化完成")
            return True
            
        except Exception as e:
            self._write_log(f"语音模块初始化错误: {e}")
            return False

    def connect_to_pc(self) -> bool:
        """连接到 PC 端"""
        try:
            self.pc_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.pc_socket.connect((self.pc_host, self.pc_port))
            self._write_log(f"已连接到 PC 端: {self.pc_host}:{self.pc_port}")
            return True
        except Exception as e:
            self._write_log(f"连接 PC 端失败: {e}")
            return False

    def start_voice_interaction(self) -> None:
        """开始语音交互"""
        if not self.initialize_voice():
            return
            
        if not self.connect_to_pc():
            return

        self.running = True
        self._write_log("开始语音交互...")
        self._write_log("请说「小具同学」唤醒")

        # 启动消息接收线程
        recv_thread = threading.Thread(target=self._receive_messages)
        recv_thread.daemon = True
        recv_thread.start()

        try:
            while self.running:
                # 如果正在处理任务，跳过录音
                if self.processing_task:
                    time.sleep(0.1)
                    continue
                    
                if not self.woken_up:
                    # 等待唤醒词
                    wakeup_text = self.voice_ctrl.listen_for_wakeup()
                    if wakeup_text is None:
                        continue
                        
                    if any(kw in wakeup_text for kw in self.voice_ctrl.EXIT_KEYWORDS):
                        self._write_log("收到退出指令")
                        self.tts.speak("已退出，再见")
                        self.running = False
                        break
                        
                    self._write_log("检测到唤醒词!")
                    self.tts.speak("我已就绪，请下达指令")
                    self.woken_up = True

                # 听取指令
                self._write_log("请下达指令...")
                instruction = self.voice_ctrl.listen_for_command()
                if instruction is None:
                    continue

                if any(kw in instruction for kw in self.voice_ctrl.EXIT_KEYWORDS):
                    self._write_log("收到退出指令")
                    self.tts.speak("已退出，再见")
                    self.running = False
                    break

                self._write_log(f"识别指令: {instruction}")
                
                # 处理指令
                self._process_instruction(instruction)

        except KeyboardInterrupt:
            self._write_log("语音交互停止")
        finally:
            self.running = False
            if self.pc_socket:
                self.pc_socket.close()

    def _process_instruction(self, instruction: str) -> None:
        """处理语音指令"""
        # 判断是否为 chat 功能
        if self._is_chat_command(instruction):
            # 本地处理 chat
            response = self._get_chat_response(instruction)
            self._write_log(f"本地 chat 回复: {response}")
            self.tts.speak(response)
        else:
            # 设置任务处理状态，停止录音
            self.processing_task = True
            self._write_log("开始处理任务，停止录音")
            
            try:
                # 发送到 PC 端处理
                self._send_to_pc(instruction)
            finally:
                # 任务处理完成后恢复录音
                self.processing_task = False
                self._write_log("任务处理完成，恢复录音")

    def _is_chat_command(self, text: str) -> bool:
        """判断是否为 chat 指令"""
        normalized = text.replace(" ", "").replace("的", "").lower()
        
        chat_keywords = [
            "你好", "您好", "hi", "hello", "嗨",
            "谢谢", "感谢", "多谢",
            "再见", "拜拜", "bye",
            "你叫什么", "名字", "你是谁",
        ]
        
        return any(kw in normalized for kw in chat_keywords)

    def _get_chat_response(self, instruction: str) -> str:
        """获取对话回复"""
        text = instruction.lower().replace(" ", "")

        if any(kw in text for kw in ["你好", "您好", "hi", "hello", "嗨"]):
            import random
            responses = [
                "你好！我是小具同学，很高兴见到你！",
                "你好呀！有什么我可以帮你的吗？",
            ]
            return random.choice(responses)

        if any(kw in text for kw in ["谢谢", "感谢", "多谢"]):
            import random
            responses = [
                "不客气！这是我应该做的。",
                "不用谢，随时为你服务！",
            ]
            return random.choice(responses)

        if any(kw in text for kw in ["再见", "拜拜", "bye"]):
            import random
            responses = [
                "再见！期待下次和你见面！",
                "拜拜，祝你今天愉快！",
            ]
            return random.choice(responses)

        if any(kw in text for kw in ["你叫什么", "名字", "你是谁"]):
            return "我叫小具同学，是你的智能助手！"

        return "我在呢，有什么可以帮你的吗？"

    def _send_to_pc(self, instruction: str) -> None:
        """发送指令到 PC 端"""
        try:
            # 发送语音指令
            message = {
                "type": "voice_command",
                "command": instruction,
                "timestamp": time.time()
            }
            
            self.pc_socket.sendall((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
            self._write_log(f"发送指令到 PC: {instruction}")
            
        except Exception as e:
            self._write_log(f"发送指令失败: {e}")
            self.tts.speak("发送指令失败")

    def _receive_messages(self) -> None:
        """接收 PC 端消息"""
        try:
            while self.running:
                data = self.pc_socket.recv(4096).decode("utf-8").strip()
                if not data:
                    break
                
                for line in data.split("\n"):
                    if not line:
                        continue
                        
                    try:
                        message = json.loads(line)
                        self._handle_pc_message(message)
                    except json.JSONDecodeError:
                        self._write_log(f"收到非 JSON 消息: {line}")
                        
        except Exception as e:
            self._write_log(f"接收消息错误: {e}")

    def _handle_pc_message(self, message: Dict[str, Any]) -> None:
        """处理 PC 端消息"""
        msg_type = message.get("type")
        
        if msg_type == "task_result":
            # 任务结果
            success = message.get("success", False)
            tts_text = message.get("tts_text", "")
            task_type = message.get("task_type", "")
            
            self._write_log(f"收到任务结果: {task_type}, 成功: {success}")
            
            if tts_text:
                self.tts.speak(tts_text)
                
            # 任务结果播报完成后恢复录音
            self.processing_task = False
            self._write_log("任务结果播报完成，恢复录音")
                
        elif msg_type == "speak_text":
            # 播报文本
            text = message.get("text", "")
            self._write_log(f"收到播报文本: {text}")
            self.tts.speak(text)
            
        elif msg_type == "error":
            # 错误消息
            error_msg = message.get("error_msg", "未知错误")
            self._write_log(f"收到错误: {error_msg}")
            self.tts.speak(f"发生错误: {error_msg}")
            
            # 错误播报完成后恢复录音
            self.processing_task = False
            self._write_log("错误播报完成，恢复录音")

    def run(self) -> None:
        """运行 AI 盒子客户端"""
        self.start_voice_interaction()


# ─── 主程序 ───────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="AI 盒子真实客户端")
    parser.add_argument("--pc-host", default="192.168.1.100", help="PC 主机地址")
    parser.add_argument("--pc-port", type=int, default=8765, help="PC 端口")
    args = parser.parse_args()

    client = AiBoxRealClient(args.pc_host, args.pc_port)
    client.run()


if __name__ == "__main__":
    main()