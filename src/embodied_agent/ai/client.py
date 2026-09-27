# SPDX-License-Identifier: Apache-2.0
"""大模型客户端（asyncio 原生）。通过 OpenAI 协议连接 LM Studio。"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import cv2
from openai import AsyncOpenAI

from embodied_agent.ai.models import (
    AssemblyResult,
    AssemblyTask,
    IntentResult,
    SceneResult,
    UnresolvedAssemblyStep,
)
from embodied_agent.ai.prompts import (
    ASSEMBLY_IMAGE_SYSTEM,
    ASSEMBLY_QUADRANT_SYSTEM,
    ASSEMBLY_TEXT_SYSTEM,
    CARD_ORIENTATION_SYSTEM,
    INTENT_SYSTEM,
    SCENE_QUADRANT_SYSTEM,
    SCENE_SYSTEM,
)
from embodied_agent.logging_utils import logged
from embodied_agent.net.http import new_async_client, new_client
from robot_protocol.colors import BLOCK_COLORS_ZH, TRAY_COLORS_ZH, to_zh

# target_kind 等价词：tray/block 及 Prompt 明确规定的中英文等价表达（issue #1809）
_TARGET_KIND_EQUIV: dict[str, str] = {
    "tray": "tray",
    "托盘": "tray",
    "托盘槽": "tray",
    "入槽": "tray",
    "block": "block",
    "方块": "block",
    "叠放": "block",
    "承载方块": "block",
}
# 单步必填字段（缺失即进 UnresolvedAssemblyStep，不补缺省值）
_REQUIRED_TASK_FIELDS = ("block_color", "target_kind", "target_color")

# 完整 Markdown 围栏（``` 或 ~~~，可带语言标记）：只剥这种整体合法围栏
_MARKDOWN_FENCE_RE = re.compile(r"^\s*(```|~~~)[a-zA-Z0-9_+-]*\s*\n(.*?)\n\s*\1\s*$", re.DOTALL)


def _extract_assembly_payload(content: str) -> tuple[object | None, str]:
    """从模型响应中提取一个 JSON 对象（无 I/O 纯函数，issue #1809）。

    只用 json.loads（整体 / 完整 Markdown 围栏内 / 现有可解释外包文字经标准解码器
    raw_decode 定位），不手写 JSON 字符串切割器；提取失败返回 (None, 错误信息)。

    可解释外包文字边界（评审修复，S-01/SP-01）：raw_decode 拿到对象与精确 ``end``
    偏移后允许任意尾随文字——前言 / 尾注 / 前言+围栏外壳 均为真实模型常见输出形态
    （如「好的，以下是解析结果：\\n```json\\n{...}\\n```\\n」），定位由标准解码器
    完成，接受尾随文字不构成手写切割器。
    """
    text = content.strip()
    if not text:
        return None, "无有效 JSON"
    try:
        return json.loads(text), ""
    except json.JSONDecodeError:
        pass
    fence = _MARKDOWN_FENCE_RE.match(text)
    if fence is not None:
        try:
            return json.loads(fence.group(2)), ""
        except json.JSONDecodeError as exc:
            return None, f"JSON 解析失败: {exc}"
    # 现有可解释外包文字：定位首个 `{` 起，经标准解码器 raw_decode 解析对象
    # （嵌套/字符串内花括号由解码器正确处理）；拿到精确 end 后允许任意尾随文字
    # （前言/尾注/围栏外壳均属可解释外包文字）
    start = text.find("{")
    if start >= 0:
        try:
            obj, _end = json.JSONDecoder().raw_decode(text[start:])
        except json.JSONDecodeError:
            return None, "JSON 解析失败: 内容不是有效 JSON"
        return obj, ""
    return None, "无有效 JSON"


def _normalize_seq(value: object, array_index: int) -> tuple[int | None, int | str | None, str | None]:
    """归一化单步序号（无 I/O 纯函数）。

    返回 (规范序号, 原始序号, 问题)。序号缺失/重复/跳号时规范序号取数组顺序，原值
    写入 ``raw_seq`` 并记录问题到 ``issues``；序号本身非法（非整数或非数字字符串）
    时规范序号为 None，该步进入 unresolved。

    缺失与「seq 与数组一致」的 raw_seq 均为默认 None（缺失无原值可记），二者区分
    靠 ``issues``（缺失项必有一条 issue），评审修复 S-05。
    """
    expected = array_index + 1
    if value is None:
        return expected, None, f"第{expected}项缺失 seq，改用数组序号 {expected}"
    if isinstance(value, bool):
        return None, value, f"第{expected}项 seq 非法（{value!r}），无法处理"
    if isinstance(value, int):
        raw = value
    elif isinstance(value, str):
        text = value.strip()
        if text and text.isdecimal():
            raw = int(text)
        else:
            return None, value, f"第{expected}项 seq 非法（{value!r}），无法处理"
    else:
        return None, value, f"第{expected}项 seq 非法（{value!r}），无法处理"
    if raw != expected:
        return expected, value, f"第{expected}项 seq 为 {raw}，与数组顺序不符，改用数组序号 {expected}"
    # 序号与数组顺序一致：无修复，raw_seq 不记录（保持默认 None）
    return raw, None, None


def _normalize_target_kind(value: object) -> Literal["tray", "block"] | None:
    """归一化 ``target_kind``：只接受 tray/block 及 Prompt 规定等价词，不做缺省推断。"""
    if not isinstance(value, str):
        return None
    return _TARGET_KIND_EQUIV.get(value.strip().lower())


def _normalize_color(value: object) -> str | None:
    """归一化颜色（source 域）：复用 ``robot_protocol.colors.to_zh`` 转中文标准色；
    未知颜色不猜近似。"""
    if not isinstance(value, str):
        return None
    color = to_zh(value.strip())
    return color if color in BLOCK_COLORS_ZH else None


def _normalize_target_color(value: object) -> str | None:
    """归一化目标颜色（tray/block 目标域，issue #1809）：只允许托盘六色；
    青/粉/棕无槽位属不支持语义。"""
    if not isinstance(value, str):
        return None
    color = to_zh(value.strip())
    return color if color in TRAY_COLORS_ZH else None


def _normalize_task_item(item: object, array_index: int) -> tuple[AssemblyTask | UnresolvedAssemblyStep, str | None]:
    """归一化单条任务项（无 I/O 纯函数），返回 (步骤, 序号问题)。

    缺字段/颜色未知或不支持/``target_kind`` 非法/序号无法处理 → UnresolvedAssemblyStep
    （保留原始字段与原因）；序号缺失/重复/跳号等可修复问题 → AssemblyTask，序号问题
    交回调用方并入 ``issues``。旧 3 键输出（缺 ``target_kind``）不做兼容转换，直接
    进 unresolved——整卡全缺时整体不可执行。
    """
    if not isinstance(item, dict):
        return UnresolvedAssemblyStep(seq=array_index + 1, raw=item, reason="任务项不是 JSON 对象"), None

    seq, raw_seq, seq_issue = _normalize_seq(item.get("seq"), array_index)
    if seq is None:
        return UnresolvedAssemblyStep(seq=array_index + 1, raw=item, reason=seq_issue), None

    block_color = _normalize_color(item.get("block_color"))
    target_kind = _normalize_target_kind(item.get("target_kind"))
    target_color = _normalize_target_color(item.get("target_color"))

    problems: list[str] = []
    missing = [name for name in _REQUIRED_TASK_FIELDS if name not in item]
    if missing:
        problems.append(f"缺字段 {'、'.join(missing)}")
    if "block_color" in item and block_color is None:
        problems.append(f"颜色无效 block_color={item.get('block_color')!r}")
    if "target_color" in item and target_color is None:
        problems.append(f"目标颜色无效 target_color={item.get('target_color')!r}（目标只能六色托盘/底层块）")
    if "target_kind" in item and target_kind is None:
        problems.append(f"target_kind 非法 {item.get('target_kind')!r}")
    if problems:
        return (
            UnresolvedAssemblyStep(seq=array_index + 1, raw=item, reason="；".join(problems)),
            seq_issue,
        )
    return (
        AssemblyTask(
            seq=seq,
            block_color=block_color,
            target_kind=target_kind,
            target_color=target_color,
            raw_seq=raw_seq,
        ),
        seq_issue,
    )


def _build_assembly_result(*, payload: object, raw: str) -> AssemblyResult:
    """把提取出的 JSON 载荷归一化为 AssemblyResult（无 I/O 纯函数，issue #1809）。

    - 顶层必须对象且含 ``tasks`` 数组，否则整体失败；
    - 逐项归一化：可修复问题进 ``issues``，无法归一化步骤进 ``unresolved_steps``；
    - ``card_total`` = 数组步数（unresolved 也占步骤位），成功 = 至少一个完整步骤；
    - 旧 3 键输出（全缺 target_kind）自然全部 unresolved → 整体拒绝，证据保留。
    """
    if not isinstance(payload, dict):
        return AssemblyResult(success=False, error="顶层不是 JSON 对象", raw=raw)
    model_error = payload.get("error")
    if isinstance(model_error, str) and model_error.strip():
        return AssemblyResult(success=False, error=model_error, raw=raw)
    tasks_raw = payload.get("tasks")
    if not isinstance(tasks_raw, list):
        return AssemblyResult(success=False, error="缺少 tasks 数组", raw=raw)

    tasks: list[AssemblyTask] = []
    unresolved: list[UnresolvedAssemblyStep] = []
    issues: list[str] = []
    for index, item in enumerate(tasks_raw):
        step, seq_issue = _normalize_task_item(item, index)
        if seq_issue:
            issues.append(seq_issue)
        if isinstance(step, UnresolvedAssemblyStep):
            unresolved.append(step)
        else:
            tasks.append(step)

    card_total = len(tasks_raw)
    executable_total = len(tasks)
    unresolved_total = len(unresolved)
    if executable_total == 0:
        return AssemblyResult(
            success=False,
            error=f"无任何可执行步骤（未解析 {unresolved_total} 步）" if unresolved_total else "无任何可执行步骤",
            raw=raw,
            unresolved_steps=unresolved,
            issues=issues,
            card_total=card_total,
        )
    return AssemblyResult(
        tasks=tasks,
        unresolved_steps=unresolved,
        issues=issues,
        card_total=card_total,
        success=True,
        raw=raw,
    )


def _downscale_to_1080p(image):
    """超出 1920×1080 盒的帧等比缩小（INTER_AREA）；不超原样返回（同一对象，调用方可判同一性）。"""
    height, width = image.shape[:2]
    scale = min(1920 / width, 1080 / height)
    if scale >= 1.0:
        return image
    return cv2.resize(image, (round(width * scale), round(height * scale)), interpolation=cv2.INTER_AREA)


class AIIncompleteError(RuntimeError):
    """模型思考未完成，content 为空。"""


class AIClient:
    """大模型客户端（全异步）。通过 OpenAI 协议连接 LM Studio。"""

    def __init__(
        self,
        base_url: str,
        model: str,
        max_tokens: int = 5000,
        temperature: float = 0.0,
        timeout_s: float = 25.0,
        api_key: str = "not-needed",
        logger=None,
        *,
        inference_client: AsyncOpenAI | None = None,
        card_mode: Literal["upright", "quadrant"] = "upright",
        thinking_disabled: bool = True,
    ):
        # 兼容裸主机写法："localhost:1234/v1" / "127.0.0.1:1234" → 自动补 http://
        if "://" not in base_url:
            base_url = "http://" + base_url
        # max_retries=0：视觉推理数十秒级，SDK 默认 2 次重试会把一次超时放大成
        # 3 倍计算量（issue #206）；失败一次即抛，重试与否由业务层决定
        # http_client 走共享 SSLContext 工厂（issue #355）：SDK 注入 client 后 timeout
        # 由 client 接管，故 timeout 搬到工厂构造上，对外 timeout_s 效果不变
        # inference_client 注入缝：测试替身经构造注入（None = 自建 AsyncOpenAI）
        if inference_client is not None:
            self._client = inference_client
        else:
            self._client = AsyncOpenAI(
                base_url=base_url,
                api_key=api_key,
                max_retries=0,
                http_client=new_async_client(timeout=timeout_s),
            )
        self._base_url = base_url
        self._api_key = api_key
        self._timeout_s = timeout_s
        self._model = model
        self._max_tokens = max_tokens
        self._temperature = temperature
        self._logger = logger  # AgentLogger | None
        # 任务卡识别模式（部署级，GUI 不编辑，AppConfig.ai_card_mode 注入）：
        # upright = 判断+180°转正+单图识别（本地小模型 8/8）；quadrant = 四旋转
        # 同图一次直读（云端强模型 deepseek-flash 实测 20/20，本地 2B 不适用）
        self._card_mode = card_mode
        # 思考关闭：deepseek-flash 默认开思考须显式 disabled；LM Studio 忽略该参数
        self._thinking_disabled = thinking_disabled
        # 底层 client 重建代数（apply_config 连接参数变化时递增，供测试观测"是否重建"）
        self._client_generation = 0
        # 探活专用同步 httpx.Client（lazy 复用）：Client 线程安全且 URL/超时逐请求
        # 指定，一个够用；构造经 new_client 工厂共享 SSLContext（issue #355），
        # 不再每次新建重跑 create_default_context 枚举 Windows 证书存储（#148 根因）
        self._probe_client = None  # httpx.Client | None

    @property
    def base_url(self) -> str:
        """当前服务地址（只读；探活/证据等场景用）。"""
        return self._base_url

    @property
    def api_key(self) -> str:
        """当前鉴权 key（只读；对冲层热更新保备端点身份用）。"""
        return self._api_key

    @property
    def max_tokens(self) -> int:
        """当前请求最大 token 数（只读）。"""
        return self._max_tokens

    @property
    def temperature(self) -> float:
        """当前请求温度（只读）。"""
        return self._temperature

    @property
    def client_generation(self) -> int:
        """底层 client 重建代数（只读）：apply_config 连接参数变化触发重建时递增。"""
        return self._client_generation

    def apply_config(
        self, *, base_url: str, model: str, max_tokens: int, temperature: float, timeout_s: float, api_key: str
    ) -> None:
        """热更新配置（Web 保存后调用）：标量直接换；连接参数变化时重建底层 client。"""
        if "://" not in base_url:
            base_url = "http://" + base_url
        self._model = model
        self._max_tokens = max_tokens
        self._temperature = temperature
        if (base_url, api_key, timeout_s) != (self._base_url, self._api_key, self._timeout_s):
            # max_retries=0 同 __init__（issue #206）：不在 SDK 层隐式重试放大计算量
            # http_client 工厂注入同 __init__（issue #355）：timeout 由 client 承载
            self._client = AsyncOpenAI(
                base_url=base_url,
                api_key=api_key,
                max_retries=0,
                http_client=new_async_client(timeout=timeout_s),
            )
            self._base_url, self._api_key, self._timeout_s = base_url, api_key, timeout_s
            self._client_generation += 1

    @property
    def model_name(self) -> str:
        """当前使用的模型名（证据保存等场景用）。"""
        return self._model

    async def probe(self) -> bool:
        """轻量连通探活：GET {base_url}/models（OpenAI 协议模型列表端点），超时 2s。

        只验证推理服务活着，不校验模型是否已加载——加载态由真实调用兜底。
        状态条 5s 轮询调用，刻意不打业务日志（避免刷屏）。

        同步 httpx 经 asyncio.to_thread 在工作线程执行：异步 httpx 打到不可达/拒连
        端口会阻塞事件循环约 2~3s（Windows 实测），与机器人/视觉 TCP 探活并发 gather
        时饿死其 readline 造成假离线（首页状态条红、预检绿的根因）；挪到线程只阻塞
        线程本身，事件循环与 TCP 探活不受影响。
        """

        def _sync_probe() -> bool:
            try:
                if self._probe_client is None:
                    self._probe_client = new_client()
                # 带鉴权头：云端服务（deepseek）全端点要求 Bearer，无头 /models 401
                # →状态条假离线；LM Studio 忽略该头，两栖安全
                resp = self._probe_client.get(
                    f"{self._base_url}/models",
                    timeout=2.0,
                    headers={"Authorization": f"Bearer {self._api_key}"},
                )
                return resp.status_code == 200
            except Exception:  # noqa: BLE001 - 探活只关心连通与否，异常即离线
                return False

        return await asyncio.to_thread(_sync_probe)

    async def close(self) -> None:
        """关闭推理与探活客户端，打断退出时仍挂起的连接。"""
        await self._client.close()
        if self._probe_client is not None:
            client, self._probe_client = self._probe_client, None
            await asyncio.to_thread(client.close)

    # ─── 核心方法 ───

    @logged("ai")
    async def recognize_intent(self, text: str) -> IntentResult:
        """语音文本 → 结构化意图。思考模式由推理服务配置决定。"""
        content = await self._chat(
            [
                {"role": "system", "content": INTENT_SYSTEM},
                {"role": "user", "content": f"用户输入: {text}"},
            ]
        )
        intent = self.parse_intent(content)
        return IntentResult(intent=intent, confidence=0.9 if intent != "unknown" else 0.0, raw_text=text)

    @logged("ai")
    async def analyze_scene(self, image_path: str) -> SceneResult:
        """任务卡1：图片 → 场景描述（TTS 播报用）。按 card_mode 分流方向处理。"""
        if self._card_mode == "quadrant":
            content = await self._chat_with_images(SCENE_QUADRANT_SYSTEM, image_path, "请描述这张图片中的场景。")
        else:
            async with self._upright_card_image(image_path) as upright_path:
                content = await self._chat_with_image(SCENE_SYSTEM, upright_path, "请描述这张图片中的场景。")
        if not content:
            return SceneResult(success=False)
        desc = content.strip().strip('"').strip("'")
        # 不截断长文本（issue #213）：模型超出 Prompt 目标字数时仍完整保留，
        # 由 Piper TTS 整段合成播报，与任务二复述行为一致
        return SceneResult(description=desc, objects=[], success=True, raw=content)

    @logged("ai")
    async def parse_assembly(self, image_path: str) -> AssemblyResult:
        """任务卡2：图片 → 结构化装配指令。按 card_mode 分流方向处理。"""
        if self._card_mode == "quadrant":
            content = await self._chat_with_images(ASSEMBLY_QUADRANT_SYSTEM, image_path, "请解析图片中的装配指令。")
        else:
            async with self._upright_card_image(image_path) as upright_path:
                content = await self._chat_with_image(ASSEMBLY_IMAGE_SYSTEM, upright_path, "请解析图片中的装配指令。")
        return self.parse_assembly_json(content)

    @logged("ai")
    async def detect_card_orientation(self, image_path: str) -> bool:
        """任务卡倒置检测：卡片相对阅读方向是否旋转了 180°（True = 倒置）。

        方向与内容分开两次调用（一次同时输出方向+识别对小模型不可靠）；倒置
        由识别入口 ``_upright_card_image`` 自动转正，本方法独立公开供诊断与
        测试。输出解析取最后一个 0/1（与 ``parse_intent`` 同风格），无有效
        数字按正立（保守不旋转）。
        """
        content = await self._chat_with_image(CARD_ORIENTATION_SYSTEM, image_path, "请判断这张任务卡是否倒置。")
        return self.parse_orientation(content)

    @staticmethod
    def parse_orientation(content: str) -> bool:
        """解析方向判断输出：取最后一个 0/1，无有效数字按正立（False）。"""
        for char in reversed(content.strip()):
            if char == "1":
                return True
            if char == "0":
                return False
        return False

    @asynccontextmanager
    async def _upright_card_image(self, image_path: str):
        """识别入口的倒置检测与转正前置：yield 识别用图片路径，退出清理临时文件。

        倒置 → 旋转 180° 写临时 jpeg；正立 → 原路径（行为与无本功能时逐位一致）。
        方向判断调用失败按正立继续（单层降级：增强功能不阻断原有识别链），
        失败明细已由 ``detect_card_orientation`` 的 @logged 异常日志记录。
        """
        try:
            inverted = await self.detect_card_orientation(image_path)
        except Exception as exc:  # noqa: BLE001 - 判断失败按正立继续，不阻断识别
            if self._logger is not None:
                self._logger.log("ai", "card_orientation_fallback", f"方向判断失败按正立继续: {exc}", "warning")
            inverted = False
        if not inverted:
            yield image_path
            return
        if self._logger is not None:
            self._logger.log("ai", "card_orientation_upright", "任务卡倒置，旋转 180° 后再识别")
        temporary = await asyncio.to_thread(self._rotate_180_file, image_path)
        try:
            yield temporary
        finally:
            await asyncio.to_thread(os.unlink, temporary)

    @staticmethod
    def _rotate_180_file(image_path: str) -> str:
        """图片旋转 180° 写临时 jpeg（cv2 同步重编码），返回临时路径（调用方负责删除）。"""
        image = cv2.imread(image_path)
        if image is None:
            raise RuntimeError(f"图片读取失败，无法转正: {image_path}")
        fd, temporary = tempfile.mkstemp(suffix=".jpeg")
        os.close(fd)
        cv2.imwrite(temporary, cv2.rotate(image, cv2.ROTATE_180))
        return temporary

    @logged("ai")
    async def parse_assembly_text(self, text: str) -> AssemblyResult:
        """任务卡2 备选：语音/文本 → 结构化装配指令。"""
        content = await self._chat(
            [
                {"role": "system", "content": ASSEMBLY_TEXT_SYSTEM},
                {"role": "user", "content": f"用户输入: {text}"},
            ]
        )
        return self.parse_assembly_json(content)

    # ─── 底层调用 ───

    def _chat_create_kwargs(self) -> dict:
        """chat 请求公共参数。思考关闭开关（deepseek-flash 默认开思考须显式
        disabled；LM Studio 实测忽略该参数，两栖安全）。"""
        kwargs: dict = {"model": self._model, "max_tokens": self._max_tokens, "temperature": self._temperature}
        if self._thinking_disabled:
            kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
        return kwargs

    async def _chat(self, messages: list[dict]) -> str:
        """发送纯文本请求，返回 content 字段。"""
        resp = await self._client.chat.completions.create(
            messages=messages,
            **self._chat_create_kwargs(),
        )
        return self._extract_content(resp)

    async def _chat_with_image(self, system: str, image_path: str, user_text: str) -> str:
        """发送多模态请求（图片+文本），返回 content 字段。"""
        b64 = self._encode_image(image_path)
        resp = await self._client.chat.completions.create(
            messages=[
                {"role": "system", "content": system},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": user_text},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                    ],
                },
            ],
            **self._chat_create_kwargs(),
        )
        return self._extract_content(resp)

    async def _chat_with_images(self, system: str, image_path: str, user_text: str) -> str:
        """四图直读请求（quadrant 模式）：同一张卡 0/90/180/270 正交旋转版本一次发出。

        四份正交旋转必含一份正立版本，模型天然读可读的那张（实测 deepseek-flash
        20/20），彻底绕开方向判断；旋转版本内存编码，无临时文件。
        """
        parts = await asyncio.to_thread(self._quadrant_parts, image_path)
        resp = await self._client.chat.completions.create(
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": [{"type": "text", "text": user_text}, *parts]},
            ],
            **self._chat_create_kwargs(),
        )
        return self._extract_content(resp)

    @staticmethod
    def _quadrant_parts(image_path: str) -> list[dict]:
        """同一张图生成 0/90/180/270 旋转版本的 image_url 消息块（cv2 同步编码）。

        先统一压到 1080P 再旋转：VM 原帧 3072×2048 直发四图 base64 实测 7.4MB/
        请求，压后 ~1.8MB（先缩再转保证四个版本内容分辨率一致，竖版不会被
        盒约束二次压到 720 宽伤 OCR）。
        """
        image = cv2.imread(image_path)
        if image is None:
            raise RuntimeError(f"图片读取失败，无法生成旋转版本: {image_path}")
        image = _downscale_to_1080p(image)
        parts = []
        for rotated in (
            image,
            cv2.rotate(image, cv2.ROTATE_90_CLOCKWISE),
            cv2.rotate(image, cv2.ROTATE_180),
            cv2.rotate(image, cv2.ROTATE_90_COUNTERCLOCKWISE),
        ):
            encoded, buffer = cv2.imencode(".jpeg", rotated)
            if not encoded:
                raise RuntimeError(f"图片编码失败（旋转版本）: {image_path}")
            b64 = base64.b64encode(buffer.tobytes()).decode("ascii")
            parts.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
        return parts

    @staticmethod
    def _extract_content(response) -> str:
        """从响应中提取有效 content。思考未跑完时 content 为空。"""
        message = response.choices[0].message
        content = message.content or ""
        if not content:
            raise AIIncompleteError("模型思考未完成，content 为空")
        return content.strip()

    @staticmethod
    def _encode_image(path: str) -> str:
        """读取图片并 base64 编码；超 1080P 盒的帧压后再编（云端带宽口径同四图）。"""
        image = cv2.imread(path)
        downscaled = None if image is None else _downscale_to_1080p(image)
        if downscaled is None or downscaled is image:
            # 非 cv2 可解码内容（测试替身字节流）或已在 1080P 盒内：原字节直传
            return base64.b64encode(Path(path).read_bytes()).decode("ascii")
        encoded, buffer = cv2.imencode(".jpeg", downscaled)
        if not encoded:
            raise RuntimeError(f"图片编码失败: {path}")
        return base64.b64encode(buffer.tobytes()).decode("ascii")

    @staticmethod
    def parse_intent(content: str) -> str:
        """解析意图输出：取最后一个 0/1/2/3/4（3 = 其他，4 = 复位）。"""
        for char in reversed(content.strip()):
            if char == "0":
                return "stop"
            if char == "1":
                return "task1"
            if char == "2":
                return "task2"
            if char == "3":
                return "unknown"
            if char == "4":
                return "reset"
        return "unknown"

    @staticmethod
    def parse_assembly_json(content: str) -> AssemblyResult:
        """解析装配指令 JSON（任务卡2 扁平四字段契约，issue #1809）。

        按规格顺序执行：提取 JSON 对象 → 顶层对象含 tasks 数组 → 逐项归一化 →
        校验四字段 → target_kind 白名单 → 颜色分域归一化 → 序号修正入 raw_seq/issues
        → card_total 计数 → 至少一个完整步骤才部分成功 → 旧 3 键输出整体拒绝。
        细节见模块级纯函数；``raw`` 恒保留未经剥离的原输出。
        """
        payload, extract_error = _extract_assembly_payload(content)
        if extract_error:
            return AssemblyResult(success=False, error=extract_error, raw=content)
        return _build_assembly_result(payload=payload, raw=content)
