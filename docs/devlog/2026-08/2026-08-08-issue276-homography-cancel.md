# 2026-08-08 N 点标定安全取消（issue #276）

## 修改文件

- `src/embodied_agent/calibration/homography_sweep.py`
- `src/embodied_agent/gui/api/homography.py`
- `src/embodied_agent/gui/frontend/src/api.js`
- `src/embodied_agent/gui/frontend/src/views/HomographyView.vue`
- `src/embodied_agent/gui/frontend/src/locales/zh.json`
- `src/embodied_agent/gui/frontend/src/locales/en.json`
- `tests/gui/test_homography_frontend_contract.py`
- `tests/gui/test_route_contract.py`
- `tests/vision/test_calibration_api.py`
- `tests/vision/test_homography_cancel.py`
- `src/embodied_agent/gui/AGENTS.md`
- `docs/design/08-gui.md`
- `docs/calibration/nine-point-calibration-guide.md`

## 功能变更

- N 点标定进行态提供真正的“取消标定”操作，不再只收起前端面板并保留后端会话。
- 新增 `POST /api/calibration/homography/cancel`，取消后清空未发布会话并释放机械臂独占锁。
- 自动扫点采用协作式取消：在途单点作为原子操作执行完毕后停止，不再调度下一点，避免中途打断机械臂 TCP 命令。
- 前端增加取消确认、正在取消和取消完成反馈，中英文文案同步。

## 测试结果

- issue #276 定向回归：5 passed。
- `uv run ruff check ...`：通过。
- `uv run pytest tests/gui tests/vision -q`：423 passed，8 warnings（FastAPI TestClient 的既有弃用警告）。
- `npm run build`：通过，Vite 生产构建完成（113 modules transformed）。

## 遗留问题与下一步

- 仍需现场确认在真实机械臂单点移动期间点击取消时，页面等待反馈符合操作员预期。
