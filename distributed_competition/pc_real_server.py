"""
PC 端服务端 — Socket 通信和 API 调用

功能：
1. Socket 服务端，接收 AI 盒子指令
2. API 调用（Qwen-VL 和 Qwen-Plus）
3. 图片处理和识别
4. 发送结果给 AI 盒子

使用：
    python pc_real_server.py --host 0.0.0.0 --port 8765
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict

# 项目路径
_SCRIPT_DIR = Path(__file__).resolve().parent
_IMAGE_TEST_DIR = _SCRIPT_DIR / "image_test"
_API_KEY_FILE = _SCRIPT_DIR / "qwen_apikey.txt"

# 图片格式
MIME_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
}

# 颜色映射
CUBE_COLORS_CN = ["红色", "橙色", "黄色", "绿色", "蓝色", "紫色"]
CUBE_COLORS_EN = ["red", "orange", "yellow", "green", "blue", "purple"]
_COLOR_MAP_CN2EN = dict(zip(CUBE_COLORS_CN, CUBE_COLORS_EN))
_COLOR_MAP_EN2CN = dict(zip(CUBE_COLORS_EN, CUBE_COLORS_CN))

# 装配指令正则
_STEP_REGEX = re.compile(
    r'(?:把|将)\s*(红[色]?|橙[色]?|黄[色]?|绿[色]?|蓝[色]?|紫[色]?)\s*方?块\s*'
    r'(?:放到|放入|放进|放置|摆到|摆放到|移到|移动到|拿到|送到)\s*'
    r'(红[色]?|橙[色]?|黄[色]?|绿[色]?|蓝[色]?|紫[色]?)\s*托?盘',
    re.IGNORECASE
)


class PcRealServer:
    """PC 端服务端"""

    def __init__(self, host: str, port: int):
        self.host = host
        self.port = port
        self.ai_box_socket = None
        self.running = False
        self.state = {"taskcard1_done": False, "taskcard2_done": False}
        
        # 日志文件路径（带时间戳，避免冲突）
        timestamp = time.strftime("%Y%m%d_%H%M%S")
        # PC端日志放在用户目录下，避免权限问题
        log_dir = Path.home() / "pc_logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        self.log_file = log_dir / f"pc_real_{timestamp}.txt"
        # 打印日志文件路径，方便调试
        print(f"[系统] PC端日志文件: {self.log_file}")
        
        self._write_log(f"PC 端真实服务端初始化，日志文件: {self.log_file}")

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

    def start_server(self) -> None:
        """启动 PC 服务端"""
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((self.host, self.port))
        server.listen(1)
        
        self._write_log(f"PC 服务端启动: {self.host}:{self.port}")
        self._write_log("等待 AI 盒子连接...")
        
        self.running = True
        
        try:
            while self.running:
                # 等待 AI 盒子连接
                ai_box_socket, addr = server.accept()
                self._write_log(f"AI 盒子连接: {addr}")
                self.ai_box_socket = ai_box_socket
                
                # 处理 AI 盒子连接
                self._handle_ai_box_connection(ai_box_socket)
                
        except KeyboardInterrupt:
            self._write_log("PC 服务端关闭")
        finally:
            self.running = False
            server.close()

    def _handle_ai_box_connection(self, ai_box_socket: socket.socket) -> None:
        """处理 AI 盒子连接"""
        try:
            # 发送欢迎消息
            welcome_msg = {
                "type": "speak_text",
                "text": "PC 端已连接，等待语音指令",
                "timestamp": time.time()
            }
            ai_box_socket.sendall((json.dumps(welcome_msg, ensure_ascii=False) + "\n").encode("utf-8"))
            
            while self.running:
                # 接收 AI 盒子消息
                data = ai_box_socket.recv(4096).decode("utf-8").strip()
                if not data:
                    break
                
                for line in data.split("\n"):
                    if not line:
                        continue
                        
                    try:
                        message = json.loads(line)
                        self._handle_ai_box_message(message, ai_box_socket)
                    except json.JSONDecodeError:
                        self._write_log(f"收到非 JSON 消息: {line}")
                        
        except Exception as e:
            self._write_log(f"AI 盒子连接错误: {e}")
        finally:
            ai_box_socket.close()
            self.ai_box_socket = None

    def _handle_ai_box_message(self, message: Dict[str, Any], ai_box_socket: socket.socket) -> None:
        """处理 AI 盒子消息"""
        msg_type = message.get("type")
        
        if msg_type == "voice_command":
            command = message.get("command", "")
            self._write_log(f"收到语音指令: {command}")
            
            # 处理语音指令
            self._process_voice_command(command, ai_box_socket)

    def _process_voice_command(self, command: str, ai_box_socket: socket.socket) -> None:
        """处理语音指令"""
        # 意图分类
        intent = self._classify_intent(command)
        self._write_log(f"意图分类: {intent}")
        
        if intent == "clarify":
            response = {
                "type": "speak_text",
                "text": "请确认要执行任务卡1还是任务卡2",
                "timestamp": time.time()
            }
            ai_box_socket.sendall((json.dumps(response, ensure_ascii=False) + "\n").encode("utf-8"))
            return
        
        # 检查任务是否已完成
        if intent == "taskcard1" and self.state["taskcard1_done"]:
            response = {
                "type": "speak_text",
                "text": "任务卡1已完成，请执行任务卡2",
                "timestamp": time.time()
            }
            ai_box_socket.sendall((json.dumps(response, ensure_ascii=False) + "\n").encode("utf-8"))
            return
            
        if intent == "taskcard2" and self.state["taskcard2_done"]:
            response = {
                "type": "speak_text",
                "text": "任务卡2已完成，请执行任务卡1",
                "timestamp": time.time()
            }
            ai_box_socket.sendall((json.dumps(response, ensure_ascii=False) + "\n").encode("utf-8"))
            return
        
        # 执行任务
        if intent == "taskcard1":
            result = self._execute_taskcard1()
        elif intent == "taskcard2":
            result = self._execute_taskcard2()
        else:
            result = {"success": False, "error": "未识别的指令", "tts": "未识别的指令"}
        
        # 发送结果给 AI 盒子
        response = {
            "type": "task_result",
            "task_type": intent,
            "success": result.get("success", False),
            "result": result,
            "tts_text": result.get("tts", ""),
            "timestamp": time.time()
        }
        ai_box_socket.sendall((json.dumps(response, ensure_ascii=False) + "\n").encode("utf-8"))
        
        # 更新状态
        if result.get("success") and intent in ["taskcard1", "taskcard2"]:
            self.state[f"{intent}_done"] = True
            
            # 检查是否全部完成
            if self.state["taskcard1_done"] and self.state["taskcard2_done"]:
                complete_msg = {
                    "type": "speak_text",
                    "text": "两个任务均已完成！",
                    "timestamp": time.time()
                }
                ai_box_socket.sendall((json.dumps(complete_msg, ensure_ascii=False) + "\n").encode("utf-8"))
                
                # 重置状态
                self.state["taskcard1_done"] = False
                self.state["taskcard2_done"] = False

    def _classify_intent(self, text: str) -> str:
        """意图分类"""
        normalized = text.replace(" ", "").replace("的", "").lower()
        normalized = normalized.replace("一", "1").replace("二", "2")

        tc1_score = 0
        tc2_score = 0

        # 任务卡1 关键词
        tc1_keywords = [
            "任务卡1", "任务卡一", "taskcard1", "场景识别", "场景理解", "识别场景",
            "第1张", "第一张", "任务1", "任务一", "卡片1", "卡1",
            "执行任务1", "执行任务一", "做任务1", "做任务一",
            "场景描述", "描述场景", "看看场景", "识别物体", "物体识别",
        ]
        for kw in tc1_keywords:
            if kw in normalized:
                tc1_score += 10

        # 任务卡2 关键词
        tc2_keywords = [
            "任务卡2", "任务卡二", "taskcard2", "装配指令", "执行装配", "装配流程",
            "第2张", "第二张", "任务2", "任务二", "卡片2", "卡2",
            "执行任务2", "执行任务二", "做任务2", "做任务二",
            "抓取放置", "自动装配",
        ]
        for kw in tc2_keywords:
            if kw in normalized:
                tc2_score += 10

        # "请执行" / "请做" + 任务 → 强信号
        if re.search(r'(请执行|请做|执行|做).{0,4}(任务|任务卡)', normalized):
            if "1" in normalized or "一" in normalized:
                tc1_score += 15
            if "2" in normalized or "二" in normalized:
                tc2_score += 15

        # 颜色 + 动作词 → 强 taskcard2 信号
        colors = ["红", "橙", "黄", "绿", "蓝", "紫"]
        actions = ["放到", "放入", "放进", "放置", "摆到", "移到", "拿到", "送到"]
        has_color = any(c in normalized for c in colors)
        has_action = any(a in normalized for a in actions)
        if has_color and has_action:
            tc2_score += 20

        if tc1_score > tc2_score and tc1_score >= 5:
            return "taskcard1"
        elif tc2_score > tc1_score and tc2_score >= 5:
            return "taskcard2"
        elif tc1_score == tc2_score and tc1_score > 0:
            return "clarify"
        else:
            return "clarify"

    def _execute_taskcard1(self) -> Dict[str, Any]:
        """执行任务卡1：场景识别"""
        self._write_log("执行任务卡1：场景识别")
        
        # 查找任务卡1图片
        image_path = _IMAGE_TEST_DIR / "taskcard1.png"
        if not image_path.exists():
            return {"success": False, "error": "未找到任务卡1图片", "tts": "任务卡识别失败，请确认任务卡位置"}
            
        self._write_log(f"找到图片: {image_path}")
        
        # 调用 API 识别
        prompt = """请仔细观察这张机器人竞赛任务卡图片，用自然语言描述场景内容。

要求：
1. 只描述图片中的实体物品（如电脑、齿轮、茶杯、工具等）
2. 描述这些物品的方位关系（如"电脑在左上角"、"螺丝刀在右下角"）
3. 不要描述背景、水印、文字标识等非实体内容
4. 不要描述"任务卡1"等标题文字
5. 用中文回答，语言简洁自然，适合语音播报

示例回答格式：
"场景中有6个物品。笔记本电脑位于左上角；金属齿轮位于中央偏上；黑色雨伞位于右上角；白色茶杯位于右下角；六角螺母位于下方中央；螺丝刀位于左下角。"

请直接返回描述文本，不要添加额外解释。"""

        text = self._call_vlm(str(image_path), prompt)
        
        if "错误" in text or "失败" in text:
            return {"success": False, "error": text, "tts": "任务卡识别失败，请确认任务卡位置"}
            
        tts_text = f"场景识别完成。{text}"
        
        return {
            "success": True,
            "description": text,
            "tts": tts_text,
            "image": str(image_path),
        }

    def _execute_taskcard2(self) -> Dict[str, Any]:
        """执行任务卡2：装配指令解析"""
        self._write_log("执行任务卡2：装配指令解析")
        
        # 查找任务卡2图片
        image_path = _IMAGE_TEST_DIR / "taskcard2.png"
        if not image_path.exists():
            return {"success": False, "error": "未找到任务卡2图片", "tts": "任务卡识别失败，请确认任务卡位置"}
            
        self._write_log(f"找到图片: {image_path}")
        
        # Step 1: OCR 识别任务卡文字
        ocr_prompt = (
            "请精确识别这张任务卡上的所有文字内容。"
            "特别注意装配指令部分，完整提取指令文字，不要遗漏任何步骤。"
            "直接返回任务卡上的文字，不要添加额外说明。"
        )
        ocr_text = self._call_vlm(str(image_path), ocr_prompt)
        
        if "错误" in ocr_text or "失败" in ocr_text:
            return {"success": False, "error": f"OCR失败: {ocr_text}", "tts": "任务卡识别失败，请确认任务卡位置"}
            
        # Step 2: 解析装配指令
        parse_result = self._parse_assembly_regex(ocr_text)
        if not parse_result["success"]:
            parse_result = self._parse_assembly_llm(ocr_text)
            
        # Step 3: 构建 TTS
        if parse_result["success"]:
            steps_tts = "；".join(
                f"第{a['order']}步把{a['cube_cn']}方块放到{a['tray_cn']}托盘"
                for a in parse_result["assignments"]
            )
            tts_text = f"装配指令解析完成，共6步。" + steps_tts
        else:
            tts_text = f"装配指令解析失败：{'; '.join(parse_result.get('errors', ['未知错误']))}"
            
        return {
            **parse_result,
            "ocr_text": ocr_text,
            "tts": tts_text,
            "image": str(image_path),
        }

    def _parse_assembly_regex(self, text: str) -> Dict[str, Any]:
        """正则解析装配指令"""
        matches = _STEP_REGEX.findall(text)
        result: Dict[str, Any] = {"success": False, "assignments": [], "errors": [], "raw": text, "method": "regex"}

        if not matches:
            result["errors"].append("未匹配到装配步骤格式")
            return result

        seen = set()
        for i, (cube_raw, tray_raw) in enumerate(matches):
            cube = cube_raw.rstrip("色")
            tray = tray_raw.rstrip("色")
            cube_en = _COLOR_MAP_CN2EN.get(cube, "")
            tray_en = _COLOR_MAP_CN2EN.get(tray, "")

            if cube in seen:
                result["errors"].append(f"第{i+1}步方块颜色重复: {cube}")
            seen.add(cube)

            result["assignments"].append({
                "order": i + 1,
                "cube_cn": cube, "cube_en": cube_en,
                "tray_cn": tray, "tray_en": tray_en,
            })

        if len(result["assignments"]) != 6:
            result["errors"].append(f"步骤数={len(result['assignments'])}，预期6")

        expected = set(CUBE_COLORS_CN)
        missing = expected - seen
        if missing:
            result["errors"].append(f"缺少: {', '.join(missing)}")

        result["success"] = len(result["errors"]) == 0
        return result

    def _parse_assembly_llm(self, text: str) -> Dict[str, Any]:
        """LLM 解析装配指令"""
        prompt = f"""你是装配指令解析器。请解析以下指令，提取每一步的方块颜色和托盘颜色。

指令: {text}

六种可选颜色(英文): red, orange, yellow, green, blue, purple

严格按 JSON 格式返回:
{{"assignments":[{{"order":1,"cube_color":"red","tray_color":"yellow"}},...]}}

要求: 恰好6步，每种方块颜色恰好一次，按原文顺序。"""

        llm_text = self._call_llm(prompt)
        if "错误" in llm_text or "失败" in llm_text:
            return {"success": False, "errors": [f"LLM调用失败: {llm_text}"], "raw": text, "method": "llm_failed"}

        parsed = self._try_parse_json(llm_text)
        raw_assignments = parsed.get("assignments", [])

        result: Dict[str, Any] = {"success": False, "assignments": [], "errors": [], "raw": text, "method": "llm", "llm_output": llm_text}
        seen = set()

        for item in raw_assignments:
            order = item.get("order", len(result["assignments"]) + 1)
            cube_en = str(item.get("cube_color", "")).strip().lower()
            tray_en = str(item.get("tray_color", "")).strip().lower()
            cube_cn = _COLOR_MAP_EN2CN.get(cube_en, cube_en)
            tray_cn = _COLOR_MAP_EN2CN.get(tray_en, tray_en)

            if cube_en in seen:
                result["errors"].append(f"方块颜色重复: {cube_en}")
            seen.add(cube_en)

            result["assignments"].append({
                "order": order,
                "cube_cn": cube_cn, "cube_en": cube_en,
                "tray_cn": tray_cn, "tray_en": tray_en,
            })

        if len(result["assignments"]) != 6:
            result["errors"].append(f"步骤数={len(result['assignments'])}，预期6")

        expected = set(CUBE_COLORS_EN)
        missing = expected - seen
        if missing:
            result["errors"].append(f"缺少: {', '.join(missing)}")

        result["success"] = len(result["errors"]) == 0
        return result

    def _try_parse_json(self, text: str) -> Dict[str, Any]:
        """尝试从文本中提取 JSON"""
        text = text.strip()
        if text.startswith("```"):
            text = re.sub(r'^```\w*\n?', '', text)
            text = re.sub(r'\n?```$', '', text)
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            m = re.search(r'\{[\s\S]*\}', text)
            if m:
                try:
                    return json.loads(m.group(0))
                except json.JSONDecodeError:
                    pass
            return {"raw_output": text}

    def _get_api_key(self) -> str:
        """获取 API 密钥"""
        # 从环境变量获取
        api_key = os.environ.get("DASHSCOPE_API_KEY", "")
        if api_key:
            return api_key
            
        # 从文件获取
        if _API_KEY_FILE.exists():
            with open(_API_KEY_FILE, "r", encoding="utf-8") as f:
                content = f.read().strip()
                # 提取 sk- 开头的密钥
                if "sk-" in content:
                    # 处理 PowerShell 环境变量格式
                    if "$env:" in content:
                        # 提取引号内的内容
                        match = re.search(r'"([^"]*sk-[^"]*)"', content)
                        if match:
                            return match.group(1)
                    # 处理其他格式
                    if '"' in content:
                        return content.split('"')[1]
                    else:
                        return content.split()[-1]
        return ""

    def _encode_image(self, image_path: str) -> str:
        """图片转 base64 data URI"""
        ext = Path(image_path).suffix.lower()
        mime = MIME_TYPES.get(ext, "image/png")
        with open(image_path, "rb") as f:
            data = base64.standard_b64encode(f.read()).decode("utf-8")
        return f"data:{mime};base64,{data}"

    def _call_vlm(self, image_path: str, question: str) -> str:
        """调用视觉语言模型"""
        api_key = self._get_api_key()
        if not api_key:
            return "错误：未设置 DASHSCOPE_API_KEY"
            
        try:
            from openai import OpenAI
        except ImportError:
            return "错误：未安装 openai 库，请运行 pip install openai"
            
        try:
            data_uri = self._encode_image(image_path)
            client = OpenAI(api_key=api_key, base_url="https://dashscope.aliyuncs.com/compatible-mode/v1")
            
            self._write_log(f"调用 Qwen-VL 识别图片...")
            resp = client.chat.completions.create(
                model="qwen-vl-plus",
                max_tokens=2048,
                messages=[{"role": "user", "content": [
                    {"type": "image_url", "image_url": {"url": data_uri}},
                    {"type": "text", "text": question},
                ]}],
            )
            content = resp.choices[0].message.content
            return content if content else "识别结果为空"
        except Exception as e:
            return f"识别失败：{e}"

    def _call_llm(self, prompt: str) -> str:
        """调用文本大模型"""
        api_key = self._get_api_key()
        if not api_key:
            return "错误：未设置 DASHSCOPE_API_KEY"
            
        try:
            from openai import OpenAI
        except ImportError:
            return "错误：未安装 openai 库"
            
        try:
            client = OpenAI(api_key=api_key, base_url="https://dashscope.aliyuncs.com/compatible-mode/v1")
            
            self._write_log(f"调用 Qwen-Plus 解析文本...")
            resp = client.chat.completions.create(
                model="qwen-plus",
                max_tokens=1024,
                temperature=0.0,
                messages=[{"role": "user", "content": prompt}],
            )
            content = resp.choices[0].message.content
            return content if content else "解析结果为空"
        except Exception as e:
            return f"解析失败：{e}"


# ─── 主程序 ───────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="PC 端真实服务端")
    parser.add_argument("--host", default="0.0.0.0", help="主机地址")
    parser.add_argument("--port", type=int, default=8765, help="端口")
    args = parser.parse_args()

    server = PcRealServer(args.host, args.port)
    server.start_server()


if __name__ == "__main__":
    main()