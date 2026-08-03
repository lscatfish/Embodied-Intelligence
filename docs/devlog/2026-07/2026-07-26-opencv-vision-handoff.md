# Handoff: OpenCV 视觉检测后端实现

**日期**: 2026-07-26
**分支**: `vison`（注意拼写，已是远程分支名）
**PR**: https://github.com/lscatfish/Embodied-Intelligence/pull/42
**Spec**: GitHub Issue #34

## 当前状态

所有 7 个 ticket（#35-#41）+ 2 个追加 ticket（#43-#44）已完成并推送。365 tests passed, 8 skipped, 零回归。

## 本次会话完成的工作

1. **Grilling 需求确认** → Spec #34（19 个决策点逐一确认）
2. **TDD 实现 7 个垂直切片**（#35-#41）：detector / homography / backend / VisionService 集成 / GUI API / 冒烟测试
3. **Code Review 修复**：标定真实检测、asyncio.to_thread、位移补偿接入
4. **VM 断线重连 bug 修复**：VmClient.send_raw 锁内惰性重连
5. **冒烟服务增强**（#43）：OpenCV 模式 + HTTP 场景切换 + Web 控制页 + CLI 同步
6. **前端下拉菜单**（#44）：VISION_BACKEND select + 重启提醒
7. **补漏**（#28-#33 细节）：生产接线、VmClient CAPTURE、高斯模糊、阈值文件、前端按钮、集成测试骨架

## 关键架构决策

- `VISION_BACKEND=vm|opencv`（.env 配置，切换需重启）
- OpenCV 路径：CAPTURE(VM TCP) → imread → HSV+GaussianBlur → 轮廓 → homography → 世界坐标
- 每个观察位一套 HomographyModel（标定时记录 calibration_pose，运行时位移补偿）
- K 点采样：同一 homography + 位移补偿 + 取平均
- 角度从世界坐标角点反算（不用像素空间角度）
- tools/ 不得侵入 src/（AGENTS.md 已加规则）

## 待完成（下一步）

- [ ] 用户提供真实 9 点标定照片 → 跑 `tests/vision/test_integration_real.py` 验证精度
- [ ] 上机联调：`VISION_BACKEND=opencv` + 真实相机 3072×2048
- [ ] 冒烟服务图像池填充（`data/smoke_images/{scene}/` 放真实照片）
- [ ] 前端「查看标定点」按钮（显示已采集的点对数据）— 低优先级
- [ ] 3 点采样路径（source_area_left/right）的 OpenCV 适配 — 位移补偿已支持，任务层调用待接

## 文件结构

```
src/embodied_agent/vision/
├── backend.py              # DetectBackend Protocol
├── opencv/
│   ├── detector.py         # HSV 检测管线（6 色复用）
│   ├── homography.py       # HomographyModel（标定+映射+持久化）
│   ├── backend.py          # OpenCVDetectBackend（组合 detector+homography+VmClient）
│   └── color_thresholds.json
├── service.py              # VisionService（backend 注入，world_frame 分支）
└── vm_client.py            # VmClient（已加惰性重连）

tools/vm_smoke_server/
├── main.py                 # CLI 入口
├── server.py               # TCP 冒烟服务
├── scene.py                # 场景数据
├── capture.py              # 拍照逻辑
├── control.py              # HTTP 控制服务
└── static/index.html       # 场景切换页面
```

## 用户偏好/约束

- 所有输出、注释、commit 使用中文
- 只用 `uv` 管理依赖，禁止 pip/conda
- `uv sync --extra speech --extra dev --extra vision`（禁止裸 sync）
- 分支操作（rebase/reset/merge）必须先问用户
- 按阶段 git commit
- 每次开发会话写 devlog（`docs/devlog/`）
- 相机分辨率 3072×2048
- 物块 30mm 正方体，6 色，吸盘 Ø20-30mm

## Suggested Skills

- `/mattpocock-skills:tdd` — 后续集成测试和上机适配
- `/mattpocock-skills:verify` — 上机联调时验证 OpenCV 检测精度
- `/mattpocock-skills:code-review` — PR 合并前最终审查
- `/mattpocock-skills:diagnosing-bugs` — 上机遇到问题时
