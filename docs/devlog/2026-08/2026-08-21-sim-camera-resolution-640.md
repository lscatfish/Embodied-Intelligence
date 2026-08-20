# 2026-08-21 仿真相机对齐真机分辨率 3072×2048（issue #640）

## 修改文件

- `src/simulator/render/camera.py`：CAMERA_WIDTH/HEIGHT 1280×960 → **3072×2048**（对齐真机 VM 出图，tests/embodied_agent/data 真机照片 56/56 实测该分辨率）；HFOV 保持 60°（真机未实测，注释声明假设）；fx=fy 1108.5 → **2660.4px**；docstring 声明焦距与 AppConfig.camera_focal_px 成对
- `src/embodied_agent/config.py`：`camera_focal_px` 默认 1108.5 → 2660.4（与新内参成对，注释注明改一处必须同改另一处）
- `src/simulator/net/vision_server.py`：并发模型注释更新渲染耗时（3072×2048 实测一帧 ~425ms、含 JPEG ~434ms，旧 <100ms 失效）
- `src/simulator/AGENTS.md`：camera.py 条目同步（3072×2048、#640、焦距成对关系）
- `tests/simulator/`：5 处形状断言 (960,1280)→(2048,3072)；检出中心断言 (640,480)→(1536,1024)——检出中心实测精确命中 1536.0

## 测试结果

- worktree（sim 基线）全量：`uv run pytest tests/ -q` → 1738 passed, 19 skipped
- ruff check / format 通过
- 单帧渲染实测：render ~425ms / render+jpeg ~434ms（写入 vision_server docstring）

## 注意事项 / 遗留

- **存量运行时存档全部过期**：runtime_config 的相机模型与颜色档案均在 1280×960 下产出，升级后仿真联调需重跑一次九点标定与颜色标定（颜色档案像素面积窗失配期间检测走无窗比例回退档，块占比 ~0.003 落在 0.0005~0.12 档内，检出仍可用）
- 真机 HFOV 仍未实测：60° 为假设值，实测后 camera.py 与 config.py 两处同改
- `homography_sweep.py:556` 的 `getattr(..., 1108.5)` 兜底未动（该文件在 building 侧已演进，保持本 PR 零冲突；config 恒有该字段，兜底为死路径）
- 面板视频流单帧数据量 ×4.9，视觉观察流畅度可能下降
