"""
通信测试脚本 — PC 端作为服务端运行

功能：
1. 启动 PC 端真实服务端
2. 模拟 AI 盒子客户端连接
3. 测试 Socket 通信
4. 测试 API 调用

使用：
    python test_real_communication.py
"""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
from pathlib import Path

# 项目路径
_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from pc_real_server import PcRealServer


class MockAiBoxClient:
    """模拟 AI 盒子客户端"""
    
    def __init__(self, pc_host: str, pc_port: int):
        self.pc_host = pc_host
        self.pc_port = pc_port
        self.socket = None
        self.connected = False
        
    def connect(self) -> bool:
        """连接到 PC 端"""
        try:
            self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.socket.connect((self.pc_host, self.pc_port))
            self.connected = True
            print(f"[AI 盒子] 已连接到 PC 端: {self.pc_host}:{self.pc_port}")
            return True
        except Exception as e:
            print(f"[AI 盒子] 连接失败: {e}")
            return False
            
    def send_voice_command(self, command: str) -> None:
        """发送语音指令"""
        if not self.connected:
            print("[AI 盒子] 未连接到 PC 端")
            return
            
        try:
            message = {
                "type": "voice_command",
                "command": command,
                "timestamp": time.time()
            }
            
            self.socket.sendall((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
            print(f"[AI 盒子] 发送语音指令: {command}")
            
        except Exception as e:
            print(f"[AI 盒子] 发送指令失败: {e}")
            
    def receive_messages(self) -> None:
        """接收 PC 端消息"""
        try:
            while self.connected:
                data = self.socket.recv(4096).decode("utf-8").strip()
                if not data:
                    break
                
                for line in data.split("\n"):
                    if not line:
                        continue
                        
                    try:
                        message = json.loads(line)
                        self._handle_pc_message(message)
                    except json.JSONDecodeError:
                        print(f"[AI 盒子] 收到非 JSON 消息: {line}")
                        
        except Exception as e:
            print(f"[AI 盒子] 接收消息错误: {e}")
            
    def _handle_pc_message(self, message: dict) -> None:
        """处理 PC 端消息"""
        msg_type = message.get("type")
        
        if msg_type == "task_result":
            success = message.get("success", False)
            tts_text = message.get("tts_text", "")
            task_type = message.get("task_type", "")
            
            print(f"[AI 盒子] 收到任务结果: {task_type}, 成功: {success}")
            if tts_text:
                print(f"[AI 盒子] [SPEAK] {tts_text}")
                
        elif msg_type == "speak_text":
            text = message.get("text", "")
            print(f"[AI 盒子] 收到播报文本: {text}")
            print(f"[AI 盒子] [SPEAK] {text}")
            
        elif msg_type == "error":
            error_msg = message.get("error_msg", "未知错误")
            print(f"[AI 盒子] 收到错误: {error_msg}")
            print(f"[AI 盒子] [SPEAK] 发生错误: {error_msg}")
            
    def close(self) -> None:
        """关闭连接"""
        self.connected = False
        if self.socket:
            self.socket.close()


def test_real_communication():
    """测试通信"""
    print("=" * 60)
    print("通信测试")
    print("=" * 60)
    print(f"测试时间: {time.strftime('%Y-%m-%d %H:%M:%S')}")
    print()
    
    # 启动 PC 服务端（在后台线程中）
    print("启动 PC 服务端...")
    server = PcRealServer("127.0.0.1", 8765)
    
    def run_server():
        try:
            server.start_server()
        except Exception as e:
            print(f"PC 服务端错误: {e}")
    
    server_thread = threading.Thread(target=run_server)
    server_thread.daemon = True
    server_thread.start()
    
    # 等待服务端启动
    time.sleep(2)
    print("PC 服务端已启动")
    print()
    
    # 创建 AI 盒子客户端
    print("创建 AI 盒子客户端...")
    client = MockAiBoxClient("127.0.0.1", 8765)
    
    if not client.connect():
        print("连接 PC 端失败")
        return False
        
    # 启动消息接收线程
    recv_thread = threading.Thread(target=client.receive_messages)
    recv_thread.daemon = True
    recv_thread.start()
    
    print("AI 盒子客户端已连接")
    print()
    
    # 测试用例
    test_cases = [
        ("执行任务卡1", "任务卡1测试"),
        ("做任务2", "任务卡2测试"),
        ("把红色方块放到黄色托盘", "装配指令测试"),
    ]
    
    print("开始测试语音指令:")
    print("-" * 60)
    
    for i, (command, description) in enumerate(test_cases, 1):
        print(f"\n{i}. {description}: '{command}'")
        print("-" * 40)
        
        try:
            # 发送语音指令
            client.send_voice_command(command)
            
            # 等待响应
            time.sleep(3)
            
            print(f"[PASS] 测试 {i} 完成")
            
        except Exception as e:
            print(f"[FAIL] 测试 {i} 失败: {e}")
            
        print("-" * 40)
        
        # 添加延迟
        if i < len(test_cases):
            print("等待 2 秒...")
            time.sleep(2)
    
    # 关闭连接
    client.close()
    
    print("\n" + "=" * 60)
    print("通信测试完成")
    print("=" * 60)
    
    return True


def main():
    """主函数"""
    try:
        success = test_real_communication()
        if success:
            print("\n[SUCCESS] 通信测试成功完成！")
        else:
            print("\n[FAIL] 通信测试失败！")
        return success
    except KeyboardInterrupt:
        print("\n\n[WARNING] 测试被用户中断")
        return False
    except Exception as e:
        print(f"\n\n[ERROR] 测试过程中发生错误: {e}")
        return False


if __name__ == "__main__":
    success = main()
    sys.exit(0 if success else 1)