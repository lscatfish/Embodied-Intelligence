# SPDX-License-Identifier: Apache-2.0
"""大模型客户端（asyncio 原生）。通过 OpenAI 协议连接 LM Studio。"""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Literal

from openai import AsyncOpenAI

from embodied_agent.ai.models import (
    DEFAULT_ASSEMBLY_RULE_PROFILE,
    AssemblyResult,
    AssemblyRuleProfile,
    AssemblyTask,
    IntentResult,
    SceneResult,
    UnresolvedAssemblyStep,
)
from embodied_agent.ai.prompts import (
    ASSEMBLY_IMAGE_SYSTEM,
    ASSEMBLY_TEXT_SYSTEM,
    INTENT_SYSTEM,
    SCENE_SYSTEM,
)
from embodied_agent.logging_utils import logged
from embodied_agent.net.http import new_async_client, new_client
from robot_protocol.colors import VALID_COLORS_ZH, to_zh

# 旧模型结构键：出现即按新契约整体拒绝，不读取/转换（issue #1338 §一.7）
_OLD_STRUCTURE_KEYS = ("tray_tasks", "stack_tasks", "groups")

# target_kind 等价词：tray/block 及 Prompt 明确规定的中英文等价表达（issue #1338 §一.4）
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


def _extract_assembly_payload(content: str) -> tuple[object, str]:
    """从模型响应中提取一个 JSON 对象（无 I/O 纯函数）。

    容忍外层 Markdown 代码块、空白与少量包裹文字（issue #1338 §一.6）；
    提取失败时返回 (None, 错误信息)，成功时错误信息为空。
    """
    text = content.strip()
    start = text.find("{")
    end = text.rfind("}") + 1
    if start < 0 or end <= start:
        return None, "无有效 JSON"
    try:
        return json.loads(text[start:end]), ""
    except json.JSONDecodeError as exc:
        return None, f"JSON 解析失败: {exc}"


def _normalize_seq(value: object, array_index: int) -> tuple[int | None, int | str | None, str | None]:
    """归一化单步序号。

    返回 (规范序号, 原始序号, 问题)。序号缺失/重复/跳号/不递增时规范序号取数组
    顺序，原值写入 ``raw_seq`` 并记录问题到 ``issues``；序号本身非法（非整数或
    非数字字符串）时规范序号为 None，该步进入 unresolved（issue #1338 §三.2）。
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
    return raw, value, None


def _normalize_target_kind(value: object) -> Literal["tray", "block"] | None:
    """归一化 ``target_kind``：只接受 tray/block 及 Prompt 规定等价词，不接受缺省推断。"""
    if not isinstance(value, str):
        return None
    return _TARGET_KIND_EQUIV.get(value.strip().lower())


def _normalize_color(value: object) -> str | None:
    """归一化颜色：复用 ``robot_protocol.colors.to_zh`` 转中文标准色；未知颜色不猜近似。"""
    if not isinstance(value, str):
        return None
    color = to_zh(value.strip())
    return color if color in VALID_COLORS_ZH else None


def _normalize_task_item(item: object, array_index: int) -> tuple[AssemblyTask | UnresolvedAssemblyStep, str | None]:
    """归一化单条任务项，返回 (步骤, 序号问题)。

    缺字段/颜色未知/``target_kind`` 非法/序号无法处理 → UnresolvedAssemblyStep
    （保留原始字段与原因）；序号缺失/重复/跳号等可修复问题 → AssemblyTask，
    序号问题交回调用方并入 ``issues``。
    """
    if not isinstance(item, dict):
        return UnresolvedAssemblyStep(array_index=array_index, raw=item, reason="任务项不是 JSON 对象"), None

    seq, raw_seq, seq_issue = _normalize_seq(item.get("seq"), array_index)
    if seq is None:
        return (
            UnresolvedAssemblyStep(array_index=array_index, raw=item, reason=seq_issue, raw_seq=raw_seq),
            None,
        )

    block_color = _normalize_color(item.get("block_color"))
    target_kind = _normalize_target_kind(item.get("target_kind"))
    target_color = _normalize_color(item.get("target_color"))

    problems: list[str] = []
    missing = [name for name in _REQUIRED_TASK_FIELDS if name not in item]
    if missing:
        problems.append(f"缺字段 {'、'.join(missing)}")
    if "block_color" in item and block_color is None:
        problems.append(f"颜色无效 block_color={item.get('block_color')!r}")
    if "target_color" in item and target_color is None:
        problems.append(f"颜色无效 target_color={item.get('target_color')!r}")
    if "target_kind" in item and target_kind is None:
        problems.append(f"target_kind 非法 {item.get('target_kind')!r}")
    if problems:
        return (
            UnresolvedAssemblyStep(array_index=array_index, raw=item, reason="；".join(problems), raw_seq=raw_seq),
            seq_issue,
        )
    return (
        AssemblyTask(
            seq=seq, block_color=block_color, target_kind=target_kind, target_color=target_color, raw_seq=raw_seq
        ),
        seq_issue,
    )


def _build_assembly_result(
    *,
    payload: object,
    raw: str,
    profile: AssemblyRuleProfile = DEFAULT_ASSEMBLY_RULE_PROFILE,
) -> AssemblyResult:
    """按 10 步契约把提取出的 JSON 载荷归一化为 AssemblyResult（无 I/O 纯函数）。

    - 顶层必须对象且含 ``tasks`` 数组，否则整体失败；
    - 旧结构（tray_tasks/stack_tasks/groups）直接按新契约不匹配整体拒绝；
    - 至少一个完整 AssemblyTask 才允许部分成功，零完整步骤整体失败；
    - 规则组合校验（``profile``，#1338 §二/W5）：成功路径按归一化步骤的
      (入槽,叠放) 计数校验现行赛制组合，未命中只追加 ``issues`` 告警证据，
      不拒绝、不改计数、不推断目标类型。
    """
    if not isinstance(payload, dict):
        return AssemblyResult(success=False, error="顶层不是 JSON 对象", raw=raw)
    if any(key in payload for key in _OLD_STRUCTURE_KEYS):
        return AssemblyResult(
            success=False,
            error="响应含旧结构字段（tray_tasks/stack_tasks/groups），按新契约拒绝",
            raw=raw,
        )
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
            unresolved_steps=tuple(unresolved),
            issues=tuple(issues),
            card_total=card_total,
            executable_total=executable_total,
            unresolved_total=unresolved_total,
            rule_profile=profile.name,
        )
    # 规则组合校验（#1338 §二/W5）：只作校验证据进 issues，不拒绝/不改计数
    tray_total = sum(1 for task in tasks if task.target_kind == "tray")
    block_total = executable_total - tray_total
    combo_issue = profile.validate(tray_total=tray_total, block_total=block_total)
    if combo_issue is not None:
        issues.append(combo_issue)
    return AssemblyResult(
        tasks=tasks,
        unresolved_steps=tuple(unresolved),
        issues=tuple(issues),
        card_total=card_total,
        executable_total=executable_total,
        unresolved_total=unresolved_total,
        success=True,
        raw=raw,
        rule_profile=profile.name,
    )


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
        timeout_s: float = 120.0,
        api_key: str = "not-needed",
        logger=None,
        *,
        inference_client: AsyncOpenAI | None = None,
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
                resp = self._probe_client.get(f"{self._base_url}/models", timeout=2.0)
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
        """任务卡1：图片 → 场景描述（TTS 播报用）。"""
        content = await self._chat_with_image(SCENE_SYSTEM, image_path, "请描述这张图片中的场景。")
        if not content:
            return SceneResult(success=False)
        desc = content.strip().strip('"').strip("'")
        # 不截断长文本（issue #213）：模型超出 Prompt 目标字数时仍完整保留，
        # 由 Piper TTS 整段合成播报，与任务二复述行为一致
        return SceneResult(description=desc, objects=[], success=True, raw=content)

    @logged("ai")
    async def parse_assembly(self, image_path: str) -> AssemblyResult:
        """任务卡2：图片 → 结构化装配指令。"""
        content = await self._chat_with_image(ASSEMBLY_IMAGE_SYSTEM, image_path, "请解析图片中的装配指令。")
        return self.parse_assembly_json(content)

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

    async def _chat(self, messages: list[dict]) -> str:
        """发送纯文本请求，返回 content 字段。"""
        resp = await self._client.chat.completions.create(
            model=self._model,
            messages=messages,
            max_tokens=self._max_tokens,
            temperature=self._temperature,
        )
        return self._extract_content(resp)

    async def _chat_with_image(self, system: str, image_path: str, user_text: str) -> str:
        """发送多模态请求（图片+文本），返回 content 字段。"""
        b64 = self._encode_image(image_path)
        resp = await self._client.chat.completions.create(
            model=self._model,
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
            max_tokens=self._max_tokens,
            temperature=self._temperature,
        )
        return self._extract_content(resp)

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
        """读取图片并 base64 编码。"""
        data = Path(path).read_bytes()
        return base64.b64encode(data).decode("ascii")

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
    def parse_assembly_json(
        content: str,
        *,
        profile: AssemblyRuleProfile = DEFAULT_ASSEMBLY_RULE_PROFILE,
    ) -> AssemblyResult:
        """解析装配指令 JSON（任务卡2 扁平四字段新契约，issue #1338）。

        按规格顺序执行：提取 JSON 对象 → 顶层对象含 tasks 数组 → 逐项归一化 →
        校验四字段 → target_kind 白名单 → 颜色归一化 → 序号修正入 raw_seq/issues
        → 三计数 → 至少一个完整步骤才部分成功 → 拒绝旧结构 → 按 ``profile``
        （默认现行赛制）校验 (入槽,叠放) 组合，未命中追加 issues 告警（#1368，
        不拒绝、只作校验证据）。细节见模块级纯函数。
        """
        payload, extract_error = _extract_assembly_payload(content)
        if extract_error:
            return AssemblyResult(success=False, error=extract_error, raw=content, rule_profile=profile.name)
        return _build_assembly_result(payload=payload, raw=content, profile=profile)
