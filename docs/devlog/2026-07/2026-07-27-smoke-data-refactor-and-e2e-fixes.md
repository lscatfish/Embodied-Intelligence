# 2026-07-27 冒烟服务数据目录重构 + 前后端联调修复

## 修改文件

| 文件 | 变更 |
|------|------|
| `.gitignore` | 添加 `!tools/vm_smoke_server/data/` 例外 |
| `tools/vm_smoke_server/main.py` | 默认路径改为基于工具自身目录；删除 `--image-pool`；新增 `--initial-scene` |
| `tools/vm_smoke_server/server.py` | 删除 `image_pool` 参数和 `_default_pool` 回退；照片池后缀加 `.png` |
| `tools/vm_smoke_server/README.md` | 同步照片来源说明 |
| `tools/vm_smoke_server/data/` | 新建 `smoke_images/{5场景}/`，删除 `image_pool/`、`images/` |
| `src/embodied_agent/cli.py` | 删除 `_single_image_pool`；`--capture-image` 映射为 `--initial-scene`；传 `config.image_dir` 给冒烟服务；`create_router` 传 `robot`/`image_dir` |
| `src/embodied_agent/gui/routes.py` | `update_config` 对比旧值只传真正变化的 key；`calib_detect` 传 waypoint；`homography_collect` 先 CAPTURE；`homography_finish` 捕获退化异常；九点标定 5 端点加日志 |
| `src/embodied_agent/gui/debug_routes.py` | OpenCV 模式：CAPTURE → 本地 ColorDetector（不发 VM 颜色命令） |
| `src/embodied_agent/gui/frontend/src/api.js` | `request()` 处理非 JSON 响应（不再 SyntaxError 崩溃） |
| `src/embodied_agent/gui/frontend/src/views/DebugView.vue` | 颜色按钮传英文值（RED 等），不再传中文 |
| `tests/gui/test_routes.py` | 新增：config restart 变更检测、calib_detect、zones、speech、logs、eai_box env |
| `tests/gui/test_debug_routes.py` | 重写：VM + OpenCV 双模式检测联调 |
| `tests/vision/test_calibration_api.py` | 适配 CAPTURE mock；新增退化点对 400 测试 |
| `tests/vision/test_review_fixes.py` | 适配 `homography_collect` 需要 `capture_task_card` |
| `tests/agent/test_debug_vm_cli.py` | 适配 `_CAPTURE_SCENE_MAP` 替代 `_single_image_pool` |
| `tests/agent/test_vm_client.py`、`tests/vision/test_vm_reconnect.py` | 删除已废弃的 `image_pool=` 参数 |
| `docs/调试指南.md` | 全面同步新路径、照片机制、场景控制页使用说明 |

## 功能变更

1. **冒烟服务数据目录**：照片池从项目根 `data/` 迁移到 `tools/vm_smoke_server/data/smoke_images/{场景}/`，git 跟踪。
2. **`image_pool` 删除**：不再有回退池概念，照片源统一且唯一 = 当前场景目录。
3. **`--capture-image` 语义变更**：从"单文件池复制"改为"指定初始场景"（taskcard1→scene_obs，taskcard2→task_card_obs）。
4. **拍照输出**：由 `.env` 的 `IMAGE_DIR` 决定，CLI 启动时自动传入冒烟服务。
5. **配置热更新修复**：只有真正变化的字段才触发 restart 提示（之前全量发送导致每次都弹）。
6. **九点标定修复**：collect 前触发 CAPTURE 获取新照片；confirm 获取真实机器人位姿；finish 退化点对返回 400 而非 500。
7. **Debug 页 OpenCV 模式**：检测走本地 ColorDetector，不发 VM 颜色命令。
8. **前端 API 契约**：颜色名统一英文；`request()` 容错非 JSON 响应。
9. **九点标定日志**：5 个端点全部输出 `[calibration]` 模块日志到 Web 面板。

## 测试结果

- 352 passed, 8 skipped, 0 failed
- 新增联调测试覆盖：debug 页（VM/OpenCV）、校核页识别、zones、speech、logs、eai_box env、九点标定全流程 + 退化

## 遗留 / 下一步

- [ ] EAI_BOX SSH 端点（test/deploy/start/stop/status）需要 paramiko mock 测试
- [ ] 上机联调：真实 9 点标定（9 张不同位置照片）
- [ ] Playwright E2E 完整前端流程（可选）
