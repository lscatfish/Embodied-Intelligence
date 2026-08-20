# 2026-08-21 面板预览专用低分辨率渲染器（issue #642）

## 修改文件

- `src/simulator/runner.py`：新增 `PANEL_PREVIEW_WIDTH/HEIGHT = 768/512`；`run_sim` 构造面板预览专用 `PinholeRenderer`（同 HFOV/同畸变、仅分辨率低）注入 `create_panel_app`；CAPTURE 渲染器（全分辨率 3072×2048）不变
- `src/simulator/web/app.py`：`/api/frame.jpeg` 渲染改 `asyncio.to_thread`（软渲染一帧随分辨率走数百毫秒，同步调用把视图轮询/点动/TCP 全堵在同一事件循环上）
- `src/simulator/AGENTS.md`：runner 条目同步（panel_renderer、预览分辨率、与 CAPTURE 渲染器分工）
- `tests/simulator/test_mount_config.py`：畸变接线测试改用预览分辨率相机投影；新增 `test_run_sim_panel_frame_uses_preview_resolution`（run_sim 三件套下面板帧 768×512）

## 性能

- 全分辨率 3072×2048 渲染一帧 ~425ms（render+jpeg ~434ms）→ 预览 768×512（像素量 1/16）实测 **~30ms/帧**
- 前端 frame.jpeg 2Hz 轮询：占单核 ~6%（原 ~85% 且阻塞事件循环），面板点动不再被渲染卡死
- CAPTURE 权威渲染不受影响（检测链分辨率不变）

## 测试结果

- worktree（building 基线）全量：`uv run pytest tests/ -q` → 1768 passed, 19 skipped
- ruff check / format 通过

## 遗留

- WebGL 客户端出图（SceneRenderer 抽象预留的长期项）另议——预览走浏览器 GPU 渲染，服务端只发场景状态
