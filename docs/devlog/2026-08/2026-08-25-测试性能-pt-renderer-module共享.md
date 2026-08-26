# 2026-08-25 测试性能：pathtrace 渲染器 fixture 提为 module 级共享

## 背景

全量测试（32 核，`-n auto`，2040 用例）墙钟 194.25s，slowest durations 显示
`test_pathtrace_renderer.py` 5 个用例**每个 setup 各 ~22-23s，合计 ~115s**——
占全量墙钟约 60%。根因：`pt_renderer` fixture 未写 scope（默认 function），
5 个用例各自 `default_world() + start_panel_server() + WebGLRenderer(engine="pathtrace")
+ render_jpeg 预热`。`HeadlessBrowser`（`src/simulator/render/webgl/browser.py`）
每个实例独立 launch 全新 headless Edge，PT 引擎首帧含 ~20s 着色器编译 +
双变体预热。webgl_gpu 组收敛到单 worker 串行，该段成为墙钟关键路径。
docstring 声称「~20s 一次性」与实现不一致。issue #889。

## 变更（测试侧，不动生产）

`tests/simulator/render/webgl/test_pathtrace_renderer.py`：

1. `pt_renderer` 提为 **同步 `@pytest.fixture(scope="module")`**：一个 Edge + 一次
   PT 着色器编译共享 5 用例；fixture docstring 登记共享理由与状态隔离纪律。
2. 三个默认渲染用例（shape/dtype、世界状态只读、六色顶面色域）渲染前显式
   `set_lighting("default")` + `set_wrist_light(True)`——共享渲染器有状态，
   用例不依赖新实例默认值，自描述且顺序无关（ambient/腕部光两用例本就显式 set）。

**方案转折（重要）**：初版尝试 `@pytest_asyncio.fixture(scope="module")`，
实测第一个用例 **worker 崩死**（`[gw0] node down: Not properly terminated`）——
pytest-asyncio 1.4 的 function 级测试 loop 无法承载 async module fixture
（该版本 `asyncio_default_test_loop_scope=function`，非 function 级 async
fixture 与其消费方 loop scope 不匹配）。改为同步 fixture 内一次 `asyncio.run`
装配：预热必须发生在面板存活期间（浏览器启动时 page.goto 面板托管页），故
装配与预热同在一个 `asyncio.run` 内；装配 loop 关闭后面板任务随之中止，此后
渲染只走 `browser.capture`（工作线程 + `page.evaluate`，不再访问面板），
无需单独 stop 面板。渲染路径经 `browser.py` 确认：`page.goto` 仅在浏览器
启动时一次。

## 测试结果

- 单文件 `-n 1`：**5 passed in 53.92s**（旧实现该文件仅 setup 合计 ~115s
  串行，未计用例耗时；新实现整文件含 uv/启动开销，setup 只付一次）。
- webgl 全集（render/webgl + test_e2e_assembly + e2e，`-n auto` 组内串行）：
  **30 passed in 101.06s**——pathtrace setup 只出现一次（25.56s），其余 4 用例
  零 setup；旧实现该组仅 pathtrace 就 ~115s setup，组内链从 ~165s+ 降到 101s。
- 全量并发（worktree，`-n auto`）：**2019 passed / 21 skipped in 133.55s**，
  墙钟比改动前（194.25s，2033 passed / 7 skipped）**省 ~61s（-31%）**，
  pathtrace setup 在全量负载形态下只付一次（32.39s）。skip 数 7→21 为
  worktree 全新 checkout 缺本地 gitignore 资产（`speech_models/`，模型文件类
  在线性守卫，已注释登记），非本改动回归。

## 遗留

- `test_webgl_renderer.py` 的 `webgl_renderer` 同型函数级，但光栅启动便宜
  （setup 未进 slowest 30），暂不动；若日后要提，同样走同步 module fixture。
- e2e rig 每用例全栈重建（浏览器+双服务端），主体耗时在语义流程本身，不动。
- 远期：HeadlessBrowser 会话级共享（browser pool），webgl 用例增多时再评估。
- #733 遗留「task2 ALL_DONE wait 条件拆细」未落地，本轮全量不再挂，预算充足。