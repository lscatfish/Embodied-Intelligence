# 首页任务图片实时预览规格

**状态：已对齐，待实施。**

## 背景与现状

首页当前的 `ImagePreview.vue` 只把 `images` 中前五个元素渲染为文件名标签，不显示图像。`HomeView.vue` 在挂载时调用 `GET /api/images`，并在收到 Socket.IO `image.new` 后再次调用该接口；该事件的处理器不读取 payload。

`gui/api/media.py` 的 `GET /api/images` 只枚举 `config.image_dir` 中不以 `_` 开头的 `.jpeg`/`.jpg` 文件，按文件名倒序返回最近 20 个文件名。`GET /api/images/{filename}` 才返回图片文件。`GuiServer.push_image(path)` 会发出 `image.new`，但截至本规格编写时，仓库中只有该方法及 `GuiProtocol` 声明，没有生产调用点。因此，不能以目录扫描或现有 `image.new` 作为本功能的任务图片历史来源。

九点标定页 `HomographyView.vue` 已以 `img + canvas` 显示单张图片及一个检测框：按 `naturalWidth/naturalHeight` 和实际显示尺寸缩放 `corners_px`。该实现证明浏览器叠加层可行，但其绘制公式和单框交互不得复制到首页形成第二份实现。

OpenCV 侧的 `OpenCVDetectionBatch` 已携带同次拍照的 `image_path`、`detections` 与世界坐标对象；检测器的像素结果含 `center_u`、`center_v`、`angle_deg`、`area`、`corners_px`。`VisionSelectionResult` 及其 `SelectionCandidate` 还保留最终选择、未选中候选和排除结论。另一方面，多色检测、三站位建图、整板观测及放置复检会在不同层级消费这些信息，最终可能只留下对象列表或布尔结论。展示不能等到任务结束再倒推证据。

`VmClient.capture_task_card()` 可取得任务卡原图路径；VM 检测接口本身没有与像素检测框等价的展示证据。VM 模式必须保持该事实，不能由浏览器或 GUI 重新运行颜色检测。

## 目标

在首页提供“当前任务照片流”：任务执行中的每张可取得照片即时进入历史，最新照片在大图区域展示；OpenCV 已有检测证据可用时，原样显示同次结果对应的候选框。该功能只服务人工观察和排障，不参与任务决策。

具体体验如下：

- 图片预览在首页独占一行；文本指令保留为单独一行。
- 桌面端图片区域内部为左约 70% 的大图、右约 30% 的本轮历史与详情；窄屏改为上下布局。
- 任务一的任务卡和任务二开头的任务卡只展示原图，不执行色块检测，也不画框。
- 任务二任务卡之后，三点或多站位建图采样、方块定位、托盘定位、整板观测、放置复检及空检重试帧都应进入历史。零检出与检测失败也必须保留原图。
- 默认自动跟随最新照片。用户点选历史项后暂停跟随；新照片仍入列并给出“有新照片”提示；“回到最新”恢复自动跟随。
- 当前任务结束后保留其历史，直到下一次 `task1` 或 `task2` 正式启动才清空。页面刷新或 Socket.IO 重连后能恢复当前任务的历史；`serve` 重启后的跨进程恢复不在目标内。

## 非目标

- 不为 GUI 新增或重复运行 OpenCV、HSV、单应性、候选选择、消歧、放置确认或任何视觉计算。
- 不改变任务一、任务二、视觉服务、选择、异常、取消、放置确认及任务返回值的既有业务语义。
- 不修改 JPEG，不落地标注图，不把展示缓存写入证据、标定或运行配置。
- 不扫描目录来填充初始首页，也不展示标定、调试、预览或上一场任务遗留图片。
- 不让 `src/` 静态 import `tools/`，不把 GUI 展示需求变成工具依赖。
- 不承诺 VM 模式具备像素检测框；不得在前端推算或识别框。

## 术语与边界

| 术语 | 定义 |
| --- | --- |
| 任务展示会话 | 内存中的单个 `task1` 或 `task2` 图片历史。开始新任务即替换旧会话。 |
| 展示记录 | 会话内一张原图的一次展示实体；同一张 OpenCV 原图被多色检测消费时仍只对应一条记录。 |
| 两阶段展示 | 图片路径可取得时先建“识别中”记录；同次已有检测完成后更新该记录的终态与框。 |
| 检测证据 | 当前业务调用已经产生的 `detections`、`SelectionCandidate`、`VisionSelectionResult` 等结果，不包含额外计算。 |
| 展示旁路 | 失败可忽略、单向写入 GUI 缓存的观察通道；其异常绝不得向任务业务路径传播。 |

展示会话只覆盖正式 `task1`、`task2`。手动 `/api/camera/snapshot`、九点标定、颜色标定、放置校正、调试及预览图片仍使用各自现有页面和链路，不进入首页任务会话。

## 建议架构

### 单一拥有者与依赖方向

新增 GUI 侧的 `TaskImagePresentationService`（名称为拟议），作为当前展示会话、记录递增 revision、快照和 Socket.IO 发送的单一拥有者。它由 `GuiServer` 组合并以窄协议注入业务组合根；业务层只依赖一个可选的展示端口，不依赖 `gui` 的 FastAPI 路由、Vue 或 Socket.IO 实现。

视觉服务和 OpenCV 后端仅在已有拍照/检测路径的适当边界调用这个端口：图片生成后通知“原图已取得”，业务调用已完成的检测/选择证据可用后通知“补充结果”。该端口没有返回值，必须吞掉并记录自身错误。任务、检测、消歧和确认的控制流不得等待展示成功，不得因 GUI 断连、缓存错误或序列化错误失败。

为避免任务代码散落“阶段/颜色/路径/框”的宽字典，使用不可变的阶段值对象和任务作用域：

- `TaskImageStage`：阶段种类及可选 `color`、`block_color`、`tray_color`，负责生成面向用户的阶段标签。
- `TaskImageSession`：`session_id`、任务类型、开始时间、单调 `revision`、有序记录。
- `TaskImageRecord`：图片、阶段、状态、框、后端能力说明和记录 revision 的唯一结构化事实源。
- `TaskImageDetection`：像素几何、颜色、候选展示状态和可选业务排除原因。

任务启动处只创建会话。需要区分阶段的既有业务段使用类型化的短生命周期展示上下文（例如任务卡、源区建图、托盘定位、整板观测），而不是改变既有视觉方法的业务含义或在多处手工拼 payload。视觉服务将当前上下文与原有方法参数合成展示事件；OpenCV 后端只在已拍照后和已检测后作通知。多色同帧按规范 `image_path` 合并为同一记录。

### 旁路时序

```text
任务对象启动 → 展示服务 begin_session(task1/task2) → 快照/事件
任务卡 capture_task_card → 原图记录（raw_only）→ AI 既有解析
OpenCV 任务检测 → 取得 image_path → 原图记录（detecting）
                 → 既有检测/消歧/确认完成 → 同 record_id 补检测证据（终态）
GUI 缓存 → Socket.IO upsert → 首页更新；刷新/重连 → REST 快照恢复
```

上述通知只能观察已有数据。特别是检测失败时，业务原始异常照常传播；展示服务仅把已知的“识别失败”状态写入缓存后不干预异常。若原图路径尚不可取得，则不伪造记录。

## 状态模型与展示契约

以下是拟实施的稳定 API/事件契约，字段名在后端 Pydantic 模型、前端 `api.js`、Vue props 和 Socket.IO payload 中必须一致。其不是现有接口的描述。

### REST 快照

新增 `GET /api/task-image-preview`，返回：

```json
{
  "session": {
    "session_id": "uuid",
    "task_kind": "task2",
    "revision": 17,
    "started_at": "2026-08-08T10:00:00.000+08:00",
    "records": []
  }
}
```

无活动或已保留会话时，`session` 分别为 `null` 或完整的最后会话；接口绝不回读图片目录。每条 `records` 项的拟议结构如下：

```json
{
  "record_id": "uuid",
  "sequence": 4,
  "revision": 17,
  "captured_at": "2026-08-08T10:00:04.321+08:00",
  "image_url": "/api/images/00_20260808100004321.jpeg",
  "stage": {
    "kind": "tray_locate",
    "color": "红",
    "block_color": null,
    "tray_color": null,
    "label": "托盘定位·红色"
  },
  "status": "detected",
  "backend": "opencv",
  "overlay_available": true,
  "detection_count": 2,
  "detections": [],
  "notice": null
}
```

`image_url` 是经服务端校验后生成的可访问 URL，不向浏览器暴露本机绝对路径、`image_path` 或内部文件名。`status` 只能是 `raw_only`、`detecting`、`detected`、`no_detections`、`detection_failed`。任务卡终态为 `raw_only`；`detection_failed` 仍含原图，`notice` 只使用面向操作者的短语，不回传内部堆栈。

`detections` 的每项拟议结构为：

```json
{
  "candidate_id": "record-local-stable-id",
  "color": "红",
  "center_u": 643.1,
  "center_v": 351.2,
  "corners_px": [[600.0, 310.0], [680.0, 310.0], [680.0, 390.0], [600.0, 390.0]],
  "area": 6400.0,
  "angle_deg": -2.0,
  "selection": "selected",
  "reason": "nearest_mapped_hint"
}
```

`selection` 为 `selected`、`candidate`、`excluded`。在没有选择步骤的多色建图/整板观测/复检帧中，已有检测统一标为 `candidate`；不得凭展示层重新判断。若 `SelectionCandidate.pixel` 缺失，则该候选没有框而非虚构几何。多色同帧的所有已有检测合并进该记录，`detection_count` 为展示数组数量。

### Socket.IO

新增以下后端到前端事件：

- `task_image.snapshot`：payload 与 REST 响应相同，在客户端连接后发送一次，并可在 `begin_session` 后发送，作为完整重同步基线。
- `task_image.upsert`：`{"session_id", "revision", "record"}`，其中 `record` 是该记录的完整当前值。

每次会话创建、原图插入或记录更新都使会话 `revision` 严格递增。前端按 `session_id` 切换会话，并仅接收 `revision` 大于本地会话 revision 的 upsert；相同或更小 revision 丢弃。REST 快照到达时以其 `session_id/revision` 覆盖同会话较旧本地状态；新会话总是替换旧会话。这样处理 Socket.IO 重放、REST 与事件交错及检测完成晚于下一张照片的乱序问题。

连接回调必须发送该快照，页面挂载和 Socket.IO `connect` 也必须请求 REST 快照，二者以相同 revision 规则归并。缓存只存于进程内；服务重启后的返回值为 `{"session": null}`，这符合边界。

### 图片分类与生命周期

| 场景 | `stage.kind` | 检测/框规则 |
| --- | --- | --- |
| 任务一任务卡 | `task_card` | 只显示原图，`raw_only`。 |
| 任务二开头任务卡 | `task_card` | 只显示原图，`raw_only`。 |
| 源区三点/多站位采样 | `source_mapping` | 复用同帧多色 OpenCV 结果；无结果仍入历史。 |
| 托盘区三点/多站位采样 | `tray_mapping` | 同上。 |
| 单步方块定位 | `block_locate` | 复用 `VisionSelectionResult` 的候选和选择证据。 |
| 单步托盘定位 | `tray_locate` | 复用 `VisionSelectionResult` 的候选和选择证据。 |
| 板位姿全板观测 | `board_observation` | 复用多色检测结果，未选择的框均为普通候选。 |
| 放置后复检 | `placement_check` | 复用该帧检测；空检重试每一帧各自成记录。 |

阶段显示标签依次为“任务卡”“源区建图”“托盘定位·颜色”“方块定位·颜色”“放置复检·方块→托盘”“整板观测”。建图的详细标签可显示“源区建图”或“托盘区建图”，但不显示内部路径。每项历史显示顺序号、拍摄时间、阶段标签和检出数。

`AgentOrchestrator._start_task()` 在正式创建 `task1`/`task2` 后开启会话；其余意图、预检和等待状态不清空图片。任务成功、失败、停止、复位只结束会话的“活动”状态，不清除记录；下一次任务启动时才原子地创建新 session 并替换缓存。展示的开始/结束通知不得改变 Agent 状态机的迁移。

## 检测证据适配规则

1. `capture_task_card()` 的返回路径直接形成任务卡原图记录，后续仅交给 AI 既有解析，不调用颜色检测。
2. OpenCV `detect_with_evidence` 和 `detect_colors` 已产生图片后立即发布 `detecting`。在同一次检测返回后，使用该批次已有 `detections` 更新；不再读图或调用检测器。
3. 单色详细定位使用 `VisionSelectionResult.candidates` 对应的 `pixel`，将 `selected`、`excluded` 和未选中候选转换为展示状态；`reason` 只作为详情辅助信息，不产生新选择。
4. 多色批次将每色已有 `OpenCVDetectionBatch.detections` 合并到规范化图片路径的同一记录。建图和整板观测可以消费世界坐标对象，但展示旁路保留像素检测副本。
5. 放置复检的两次空检各自必须在已拍照时生成记录；成功/失败仍只由既有 `_confirm_block_in_slot` 或 VM 旧口径决定。展示状态不能将零检出解释为放置成功或失败。
6. VM 模式仅展示现有调用可取得的原图。没有像素检测框时设 `overlay_available=false`，页面明确显示“当前后端不提供检测框”；前端不读 OpenCV、不调用额外 REST 检测，也不根据世界坐标自行构造框。

## 前端布局与交互

`ImagePreview` 应演进为任务图片工作区，而不是文件名列表。建议将其置于首页独占行，文本指令面板单列保留；不要把图片工作区嵌套在另一个装饰性卡片中。

- 左侧使用有稳定比例约束的媒体区，`img` 保持原图比例，`canvas` 覆盖层与实际图片可视区域同尺寸。窗口变化、图片 load、全屏状态变化时重新绘制。
- 右侧为可滚动历史列表和当前项详情。列表仅显示序号、时间、阶段、检出数及状态，不显示路径或文件名。详情显示选中记录中每个框的颜色、选择状态、像素坐标、面积和角度。
- 框只由 canvas 覆盖层绘制：`selected` 加粗高亮，`candidate` 为常规框，`excluded` 为灰色虚线；标签仅为“颜色·已选”“颜色·候选”“颜色·已排除”。详细数值不得压在图片上。
- 点击大图进入全屏查看，按 `Esc` 退出。全屏仍使用同一图片与同一画布绘制能力。
- 默认 `followLatest=true`。历史列表点击后设为 false；收到新记录时保留当前浏览记录并显示提示。点击“回到最新”选择最新记录并恢复 true。
- 没有当前会话时显示“等待任务拍照”。这不是目录扫描的空态。

九点标定页的现有单图/单框行为保持不变。实现时应抽取或复用一个共享的 canvas 几何绘制能力（以 `corners_px` 和图片显示矩形为输入），首页调用它支持多框；不得在首页复制 `HomographyView.vue` 中的比例、路径与标签计算公式。

## 错误与竞态处理

- 展示缓存、序列化、REST 发射和 Socket.IO 发射均为可选旁路。任何异常只记 GUI 侧日志，不中断任务，不替换业务异常，也不重试检测。
- 同一图片可能先有 `detecting` 后有多个颜色/选择更新；服务端按 `record_id` 原子 upsert，而不是新增重复缩略图。
- 检测抛错且图片已取得时，服务端尽力将原记录设为 `detection_failed`，然后让原异常按既有路径继续；若该展示更新失败也不改变异常。
- 图片文件在用户点击时被外部清理或 VM 轮转，`/api/images/{filename}` 的既有 404 只使该项显示“图片已不可用”，不能删除其他历史或影响任务。
- 前端图像 load 失败、canvas 绘制异常或某条畸形框数据必须局部降级为无框/不可用提示，不能使整个照片流不可用。
- `record_id` 不能仅由文件名推导；同名覆盖或未来采集器改变命名时仍须保持会话内唯一。图片合并可以使用服务端规范化路径，但应只发生在同一次捕获上下文内。

## 测试策略

后续实施至少覆盖以下可观察边界：

- `TaskImagePresentationService`：任务启动清空旧会话、结束保留、同图多色合并、revision 单调递增、快照、无会话、旁路异常隔离。
- GUI REST/Socket 契约：`GET /api/task-image-preview` 的 schema、连接快照、`task_image.upsert` 字段、旧 revision 丢弃和新 session 替换。
- 视觉旁路：任务卡仅原图且不调用检测；OpenCV 单色选择的已选/候选/已排除映射；多色建图和整板同帧合并；复检零检出/第二帧/检测失败均留原图；VM 无框说明。
- 任务回归：旁路端口抛错时，任务原有成功、失败、取消、放置确认和异常语义不变；禁止测试 fake 重写生产选择或框几何。
- 前端单元或组件测试：REST+Socket 合并、自动跟随暂停/恢复、空态、状态标签、不同候选样式、详情数值、图片不可用降级。
- 前端构建与浏览器验证：桌面 70/30、移动上下布局、缩放/全屏/Esc、连拍乱序、刷新和重连恢复、canvas 与图片边界对齐。以真实或固定图片像素检查确认画布非空且不偏移。

## 验收标准

1. 空闲首页不展示历史目录、标定或调试图，只显示“等待任务拍照”。
2. 每次启动 `task1` 或 `task2` 后，上一会话被清除；任务结束、异常、停止或复位后本轮仍可回看，下一次任务才清除。
3. 任务一和任务二任务卡实时可见，均没有色块框，也没有为 GUI 触发检测。
4. OpenCV 任务二中所有已产生照片均按阶段进入列表；建图、定位、整板、复检、空检重试、零检出和检测失败均不漏图。
5. 对已有像素证据，框与原图等比例对齐；已选、候选、排除的样式和标签正确，详情显示像素坐标、面积和角度。
6. 同帧多色不会产生多条重复照片；已有候选均可见，不新增任何展示层选择逻辑。
7. 页面刷新或 Socket.IO 重连可恢复同一服务进程内的完整当前会话；过期事件不会覆盖新快照。
8. VM 无像素框时页面明确说明限制且不自行识别；可取得原图仍正常显示。
9. 模拟 GUI 缓存/推送失败不会改变业务检测次数、任务结果、异常或取消行为。
10. 前后端事件、REST 字段、`api.js` 与组件实现一致；`src` 未引入对 `tools` 的静态依赖。

## 预计文件清单

以下为实施阶段的预计触点，不表示本规格已经修改它们：

| 位置 | 拟议职责 |
| --- | --- |
| `src/embodied_agent/gui/task_image_presentation.py` | 新的结构化展示状态、缓存与旁路服务对象。 |
| `src/embodied_agent/gui/server.py` | 组合服务、连接快照与新的 Socket.IO 推送。 |
| `src/embodied_agent/gui/api/media.py` 或新的 GUI API adapter | `GET /api/task-image-preview`。 |
| `src/embodied_agent/gui/api/router.py`、`routes.py` | 注册 REST adapter，保持 `create_router` 公开入口。 |
| `src/embodied_agent/gui/frontend/src/api.js` | 快照 API 封装。 |
| `src/embodied_agent/gui/frontend/src/views/HomeView.vue` | 会话快照、Socket 同步与首页独占布局。 |
| `src/embodied_agent/gui/frontend/src/components/ImagePreview.vue` | 大图、历史、详情、跟随和全屏交互。 |
| GUI 前端共享 canvas 组件/工具模块及 `HomographyView.vue` | 抽取或复用框几何绘制能力，不改变标定页行为。 |
| `src/embodied_agent/vision/service.py`、`vision/opencv/backend.py` | 可选展示端口通知与已有证据适配，不改业务返回语义。 |
| `src/embodied_agent/agent/tasks/`、`agent/orchestrator.py`、组合根 | 生命周期和类型化阶段上下文的最小接线。 |
| `tests/gui/`、`tests/vision/`、`tests/agent/` | 缓存/契约/适配/失败隔离与现有任务回归测试。 |
| `src/embodied_agent/gui/AGENTS.md`、根 `AGENTS.md` | 实施时按实际 API、事件和模块结构同步更新。 |

## 风险与权衡

- 当前许多视觉路径不是以“图像证据”为公开返回值设计。若只在任务结果层收集，建图和复检会漏图或丢失像素数据；因此需要在已有捕获/检测边界做旁路适配。这增加接线，但保持业务真相只有一份。
- 立即显示“识别中”要求能在 OpenCV 检测完成前取得 `image_path`。实现应在同一既有捕获流程中通知，不能通过另一轮 `CAPTURE` 或目录轮询补拍。
- 当前图片服务按 `config.image_dir` 文件名提供资源，且 VM 可能轮转文件；进程内展示缓存并不保证文件永久可读。保留不可用提示比复制图片到新目录更符合“不增加副本/不修改证据”的范围。
- 提取共享 canvas 几何会触及标定页，但目标是消除公式重复；必须用该页现有行为回归验证，不得以首页需求改变其坐标、交互或 API。
- 仅保留当前会话降低内存和隐私暴露，但服务重启后无法恢复历史，这是明确接受的权衡。

本文件是待实施契约；除“背景与现状”所列已核验事实外，所有新增类、接口、事件与文件均为建议，尚未实现。
