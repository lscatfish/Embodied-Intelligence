# SPDX-License-Identifier: Apache-2.0
"""常驻 headless Edge（playwright channel="msedge"）出图浏览器（issue #752）。

同步 playwright API 不能与 asyncio 事件循环同线程 → 本类用**专属工作线程**持有
playwright，对外暴露线程安全的阻塞式 `capture()`（把出图请求入队提交工作线程并
等待结果）。playwright 缺失时构造抛 SimulatorError（指引 `uv sync --extra webgl`），
不静默降级。浏览器拉起失败/出图超时**原样抛错**，不重试不降级软渲染（#752 架构
约束，禁过度兜底）。注：PyPI 无 "playwright-core"（那是 npm 包名），Python 侧对应
包为 playwright（channel="msedge" 用系统 Edge，零浏览器下载）。

#960 任务卡纹理增量：`capture(payload, updates)` 把「应用纹理更新 + 校验 refs +
渲染」作为队列中的**一个任务**提交——一次 `page.evaluate` 传
`{payload, texture_updates}`，出图页 `window.__capture` 在同一 JS 调用内先更新
持久纹理缓存再出图（禁止先 evaluate(update) 再排队 capture，否则并发帧交叉污染）。
"""

from __future__ import annotations

import base64
import queue
import threading
from collections.abc import Callable, Sequence

from simulator.render.webgl.protocol import CapturePayload, CardTextureUpdate, SurfaceTextureUpdate
from simulator.world.errors import SimulatorError

# playwright 延迟 import：未装 webgl extra 时构造抛 SimulatorError（指引同步命令）
try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - 未安装 webgl extra 的环境
    sync_playwright = None  # type: ignore[assignment]

# 工作线程轮询停止标志的间隔（秒）：不影响出图吞吐，仅决定 close() 的响应延迟
_POLL_INTERVAL_S = 0.2


class HeadlessBrowser:
    """常驻 headless Edge 生命周期（工作线程持有 playwright sync API）。

    - start()：幂等；启动工作线程 → launch(channel="msedge", headless=True,
      args=launch_args) → page.goto(page_url()) → 等 window.__ready === true
      （出图页场景就绪）。
    - capture(payload, updates=())：队列提交工作线程 → 一次 page.evaluate 调
      `window.__capture({payload, texture_updates})`（#960：应用任务卡纹理更新 +
      校验 refs + 渲染是页面内的一个原子调用）→ base64 解码 bytes。线程安全
      （阻塞等待，调用方线程不跑 playwright）。
    - evaluate(expression)：队列提交工作线程执行任意 JS 表达式（如
      "() => window.__renderCapabilities"，能力探测消费），返回序列化结果。
    - close()：幂等；线程内 browser.close() 后 join。

    launch_args（#925）为浏览器启动参数：硬件渲染路径缺省空列表；SwiftShader
    软件渲染探测经 `["--use-angle=swiftshader", "--enable-unsafe-swiftshader"]`
    显式注入（只读属性，构造后不可变）。

    page_url 为回调（懒求值）：headless 出图页 URL 依赖面板端口，面板服务就绪后
    回调才返回可用地址（runner 里 services 起来后赋值，首次 render 时才 start）。
    **回调须返回出图页完整 URL（含 /capture.html）**——goto 到面板根会加载面板页
    index.html（不置 window.__ready），导致启动超时。
    """

    def __init__(
        self,
        page_url: Callable[[], str],
        timeout_ms: int = 10_000,
        launch_args: Sequence[str] | None = None,
    ) -> None:
        if sync_playwright is None:
            raise SimulatorError(
                "缺少 playwright：WebGL 渲染需要带 extras 同步依赖"
                "（uv sync --extra speech --extra dev --extra vision --extra webgl）"
            )
        self._page_url = page_url
        self._timeout_ms = timeout_ms
        self._launch_args: list[str] = list(launch_args) if launch_args else []
        self._thread: threading.Thread | None = None
        # 出图请求队列：任务（("capture", (payload, updates)) / ("evaluate", 表达式)）
        # + 结果回传队列（结果可为载荷或异常）
        self._requests: queue.Queue[tuple] = queue.Queue()
        # 工作线程就绪/启动失败信号（None = 就绪；异常 = 启动失败）
        self._ready: queue.Queue[Exception | None] = queue.Queue()
        # 浏览器启动失败的错误（供在途请求回传；启动成功后恒 None）
        self._fatal: Exception | None = None
        self._stop = threading.Event()
        self._started = False
        self._closed = False
        # 懒启动互斥锁（线程域，非协程域）：render 走 asyncio.to_thread 后，CAPTURE
        # 与 frame.jpeg 可能在两个线程池线程并发首次触发 start()——无锁时双双通过
        # _started 检查，拉起两个浏览器/状态错乱（评审修复：临界区须串行化）
        self._start_lock = threading.Lock()

    @property
    def launch_args(self) -> list[str]:
        """浏览器启动参数（只读副本；硬件路径为空列表，SwiftShader 探测注入）。"""
        return list(self._launch_args)

    def start(self) -> None:
        """幂等启动工作线程并等出图页就绪；浏览器拉起失败原样抛出。

        线程安全：「检查-启动-等就绪」临界区经 _start_lock 串行化；持锁等就绪是
        有意的——后到者等先到者完成启动，start() 返回即出图页就绪（契约不变）。
        """
        with self._start_lock:
            if self._started:
                return
            thread = threading.Thread(target=self._run, name="headless-edge", daemon=True)
            self._thread = thread
            thread.start()
            try:
                error = self._ready.get(timeout=self._timeout_ms / 1000.0)
            except queue.Empty as exc:
                raise SimulatorError("headless Edge 启动超时：出图页未在限时内就绪") from exc
            if error is not None:
                raise error
            self._started = True

    def capture(
        self, payload: CapturePayload, updates: Sequence[CardTextureUpdate | SurfaceTextureUpdate] = ()
    ) -> bytes:
        """阻塞式出图：提交工作线程执行并等待结果（线程安全）。

        updates（#960）为任务卡纹理增量（fingerprint 变化的槽），与 payload 在
        同一次 page.evaluate 内原子应用（页面入口 window.__capture({payload,
        texture_updates})）；内容不变的帧传空序列——零像素传输。

        启动失败后同样走队列，工作线程立即回传已记录的错误（不静默重试）。
        """
        return self._submit("capture", (payload, list(updates)))

    def evaluate(self, expression: str):
        """阻塞式执行 JS 表达式并返回序列化结果（线程安全；能力探测消费）。"""
        return self._submit("evaluate", expression)

    def _submit(self, kind: str, payload):
        result_q: queue.Queue = queue.Queue()
        self._requests.put((kind, payload, result_q))
        try:
            result = result_q.get(timeout=self._timeout_ms / 1000.0)
        except queue.Empty as exc:
            label = "WebGL 出图" if kind == "capture" else "JS 表达式执行"
            raise SimulatorError(f"{label}超时：headless Edge 未在限时内返回结果") from exc
        if isinstance(result, Exception):
            raise result
        return result

    def close(self) -> None:
        """幂等关闭：通知工作线程退出并 join。浏览器已退出/未启动均安全。"""
        if self._closed:
            return
        self._closed = True
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=self._timeout_ms / 1000.0)

    # ---------- 工作线程 ----------

    def _run(self) -> None:
        """工作线程主体：持有 playwright 并串行处理出图请求（同步 API 只在本文内）。"""
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(channel="msedge", headless=True, args=list(self._launch_args))
                page = browser.new_page()
                page.goto(self._page_url(), wait_until="load", timeout=self._timeout_ms)
                # 等出图页场景建完（capture.js 置 window.__ready）
                page.wait_for_function("() => window.__ready === true", timeout=self._timeout_ms)
                self._ready.put(None)
                self._serve_requests(page)
                browser.close()
        except Exception as exc:  # noqa: BLE001 - 启动失败/运行异常统一回传，不兜底
            self._fatal = exc
            self._ready.put(exc)
            self._serve_requests(None)

    def _serve_requests(self, page) -> None:
        """循环处理出图请求直到 stop；page=None 表示浏览器启动失败，回传已记录错误。"""
        while not self._stop.is_set():
            try:
                kind, payload, result_q = self._requests.get(timeout=_POLL_INTERVAL_S)
            except queue.Empty:
                continue
            try:
                if page is None:
                    # 浏览器启动失败：把启动异常回传给在途请求（由 capture 原样抛出）
                    result_q.put(self._fatal)
                    continue
                if kind == "evaluate":
                    result_q.put(page.evaluate(payload))
                else:
                    # #960：纹理更新与出图是同一次 evaluate 的原子任务（页面入口
                    # window.__capture({payload, texture_updates})，单实参对象）
                    capture_payload, updates = payload
                    args = {
                        "payload": capture_payload.as_evaluate_args(),
                        "texture_updates": [u.as_dict() for u in updates],
                    }
                    base64_str = page.evaluate("(req) => window.__capture(req)", args)
                    result_q.put(base64.b64decode(base64_str))
            except Exception as exc:  # noqa: BLE001 - 出图异常原样回传，不兜底
                result_q.put(exc)
