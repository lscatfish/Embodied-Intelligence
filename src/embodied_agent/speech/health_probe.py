"""HTTP 语音服务 `/health` 就绪探针（issue #410）：判定逻辑一处实现，四处消费。

四个调用点各传各的参数（超时/重试是合法场景差异，不统一）：
- `health.py::SystemHealthMonitor._speech_status`（2.0s；WS 优先捷径保留在调用点——
  「已连接就不发 HTTP」是优化不是分叉）；
- `gui/ops/speech_service.py` 本地服务 start 轮询与 status（2.0s）；
- `gui/api/speech.py::_box_health` 切换前置探测（3.0s，async）；
- `gui/ops/speech_box_deploy.py` 部署后验证（2.5s × 12 轮）。

msg 措辞按场景预设集中在本模块（`WORDING_*`）：前端直接展示这些文案
（PrecheckPanel/ServiceStatusBar/SpeechServicePanel/EaiBoxPanel），措辞不变。
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

import httpx

from embodied_agent.net.http import new_async_client


@dataclass(frozen=True)
class SpeechProbeWording:
    """探针 msg 文案模板；按场景实例化。占位符：{status} / {error} / {missing}。"""

    ready: str
    not_ready: str
    http_error: str  # {status}：非 200 响应
    unreachable: str  # httpx.ConnectError（连接被拒/主机不可达）
    check_error: str  # {error}：其他异常
    not_ready_detail: str | None = None  # 非空且 checks 有未通过项时列出 {missing}


# 健康监控（health.py）：前端 PrecheckPanel/ServiceStatusBar 直接展示
WORDING_HEALTH_MONITOR = SpeechProbeWording(
    ready="已就绪",
    not_ready="未就绪",
    not_ready_detail="未就绪: {missing}",
    http_error="HTTP {status}",
    unreachable="未连接",
    check_error="检查异常: {error}",
)
# 本地语音服务管理器（speech_service.py）：/api/speech/status PC 模式
WORDING_LOCAL_SERVICE = SpeechProbeWording(
    ready="已就绪",
    not_ready="服务未就绪（模型检查失败）",
    http_error="HTTP {status}",
    unreachable="端口占用但 /health 不可达",
    check_error="健康检查异常: {error}",
)
# 盒子服务切换探测（gui/api/speech.py）：所有异常统一为不可达；
# 切换被拒时该 msg 嵌入 POST 响应由前端直接展示
WORDING_BOX_SERVICE = SpeechProbeWording(
    ready="已就绪",
    not_ready="服务未就绪（模型检查失败）",
    http_error="HTTP {status}",
    unreachable="盒子语音服务不可达: {error}",
    check_error="盒子语音服务不可达: {error}",
)


@dataclass(frozen=True)
class SpeechHealth:
    """一次 /health 探测的结构化结果（reachable/ready/msg + 明细）。"""

    reachable: bool  # 拿到 HTTP 响应（任意状态码）
    ready: bool  # 200 且 ready 字段为真
    msg: str
    status_code: int | None = None
    checks: dict[str, bool] | None = None  # 原始 checks（部署验证等需要明细的场景用）
    error: str | None = None  # 异常描述（不可达/解析失败）

    @property
    def missing(self) -> tuple[str, ...]:
        """checks 中未通过的检查项。"""
        if not self.checks:
            return ()
        return tuple(key for key, ok in self.checks.items() if not ok)


def _from_response(resp: httpx.Response, wording: SpeechProbeWording) -> SpeechHealth:
    """统一解析 `{ready, checks}` 并按场景措辞生成 msg。"""
    if resp.status_code != 200:
        return SpeechHealth(
            reachable=True,
            ready=False,
            msg=wording.http_error.format(status=resp.status_code),
            status_code=resp.status_code,
        )
    data = resp.json()
    checks = data.get("checks")
    ready = bool(data.get("ready"))
    missing = tuple(key for key, ok in checks.items() if not ok) if checks else ()
    if ready:
        msg = wording.ready
    elif wording.not_ready_detail is not None and missing:
        msg = wording.not_ready_detail.format(missing=", ".join(missing))
    else:
        msg = wording.not_ready
    return SpeechHealth(reachable=True, ready=ready, msg=msg, status_code=200, checks=checks)


def _from_exception(exc: Exception, wording: SpeechProbeWording) -> SpeechHealth:
    """连接错误与其他异常按场景措辞区分（ConnectError = 不可达）。"""
    template = wording.unreachable if isinstance(exc, httpx.ConnectError) else wording.check_error
    return SpeechHealth(reachable=False, ready=False, msg=template.format(error=exc), error=str(exc))


def probe_speech_health_sync(
    url: str,
    *,
    timeout: float = 2.0,
    retries: int = 1,
    retry_interval_s: float = 0.0,
    wording: SpeechProbeWording,
    client: httpx.Client | None = None,
) -> SpeechHealth:
    """同步探测 `{url}/health`。

    `retries` 为总尝试次数（≥1），未 ready 时按 `retry_interval_s` 间隔重试，
    ready 提前返回。`client` 复用调用方持有的常驻 client（健康监控共享
    SSLContext，issue #355）；缺省每次新建短连接。阻塞 I/O，事件循环内须
    经 `asyncio.to_thread` 调用。`wording` 必填：msg 文案是场景契约
    （前端直接展示），调用方必须显式选择措辞预设，不继承他场景默认值。
    """
    attempts = max(1, retries)
    for attempt in range(attempts):
        try:
            if client is not None:
                resp = client.get(f"{url}/health", timeout=timeout)
            else:
                resp = httpx.get(f"{url}/health", timeout=timeout)
            result = _from_response(resp, wording)
        except Exception as exc:  # noqa: BLE001 - 探测结果以结构化形式承载，异常即不可达
            result = _from_exception(exc, wording)
        if result.ready or attempt == attempts - 1:
            return result
        if retry_interval_s > 0:
            time.sleep(retry_interval_s)
    return result  # pragma: no cover - 循环内必有返回


async def probe_speech_health(
    url: str,
    *,
    timeout: float = 3.0,
    retries: int = 1,
    retry_interval_s: float = 0.0,
    wording: SpeechProbeWording,
) -> SpeechHealth:
    """async 版探测 `{url}/health`（不阻塞事件循环），语义同 sync 版。

    `wording` 必填：msg 文案是场景契约（前端直接展示），调用方必须显式
    选择措辞预设，不继承他场景默认值。
    """
    attempts = max(1, retries)
    for attempt in range(attempts):
        try:
            # 共享 SSLContext 工厂：每次新建 client 不再重复初始化证书（issue #355）
            async with new_async_client(timeout=timeout) as client:
                resp = await client.get(f"{url}/health")
            result = _from_response(resp, wording)
        except Exception as exc:  # noqa: BLE001 - 探测结果以结构化形式承载，异常即不可达
            result = _from_exception(exc, wording)
        if result.ready or attempt == attempts - 1:
            return result
        if retry_interval_s > 0:
            await asyncio.sleep(retry_interval_s)
    return result  # pragma: no cover - 循环内必有返回
