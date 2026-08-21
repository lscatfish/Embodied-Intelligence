# 2026-08-21 畸变开关 + 可辨识性闸（issue #670 期 1）

## 修改文件

- `src/embodied_agent/config.py` — 新增 `camera_distortion_solve`（标定求解是否解畸变，finish 活读）与 `camera_distortion_apply`（运行时是否启用存档畸变，仅 .env 重启生效，不进 GUI 白名单）。
- `src/embodied_agent/config_committer.py` — 登记 `camera_distortion_solve`（live 组，与 focal 同组）、`camera_distortion_apply`（restart 组，构造期捕获不伪装热生效）。
- `src/embodied_agent/vision/opencv/camera_model.py` — `GlobalCameraModel.calibrate` 增 `solve_distortion: bool = True`；False 时跳过 Nelder-Mead 直接零畸变结构求解。
- `src/embodied_agent/calibration/camera_model_store.py` — 新增模块级 `effective_camera_model(stored, *, distortion_apply)` 单一实现（apply=True 原样返回；apply=False 返回零畸变 replace 副本 + 等效指纹 sha256({"base":原指纹,"distortion_apply":False})，content_sha256 不动）。
- `src/embodied_agent/vision/opencv/backend.py` — 构造/`load_all` 增 `distortion_apply: bool = True`；两处 `store.load()`（load_all/reload）改走 `effective_camera_model`。
- `src/embodied_agent/calibration/placement.py` — `resolve_calibration_fingerprints` 增 `distortion_apply` 关键字参数；False 时 camera_model 指纹取等效指纹。
- `src/embodied_agent/calibration/compensation_session.py` — `layer_fingerprints` 活读 `config.camera_distortion_apply` 传入（开关翻转 + 重启 → 指纹变 → 经验按失效语义作废）。
- `src/embodied_agent/cli.py` — 组装 OpenCVDetectBackend 处注入 `distortion_apply=config.camera_distortion_apply`。
- `src/embodied_agent/calibration/homography_sweep.py` — 可辨识性闸：新常量 `DISTORTION_IDENTIFIABILITY_MARGIN = 1.0`；`_finish` 读 `camera_distortion_solve`，解畸变后算 `effect_px = max(|raw−rectify|)`，`effect_px <= reproj*MARGIN` → 以零畸变重解 + warnings + `camera_model_distortion_gated` 日志 + 返回 `distortion_gated=True`；主动关闭时零畸变 + `distortion_gated=False`；质量闸对最终发布模型执行。
- `src/embodied_agent/gui/api/homography.py` — status 增 `distortion_active`（= config apply 且存档畸变非全零），distortion 保留存档原值。
- `src/embodied_agent/gui/frontend/src/views/HomographyView.vue` — 模型面板畸变行在 `distortion_active === false` 时追加「已停用」徽标。
- `src/embodied_agent/gui/frontend/src/locales/{zh,en}.json` — 新增 `homography.distortionDisabled` 键。
- `src/embodied_agent/gui/frontend/dist/` — 前端重建（dist 入库约定）。
- 文档：`calibration/AGENTS.md`、`vision/AGENTS.md`、`gui/AGENTS.md` 同步畸变开关与闸说明。
- 测试：`test_camera_model_store.py`（effective_camera_model 三分支/指纹稳定/backend 开关/placement 指纹）、`test_camera_model.py`（solve_distortion=False 零畸变+质量指标+手工重投影）、`test_homography_sweep.py`（闸两分支 + 关闭配置）、`test_calibration_api.py`（status 含 distortion_active）、`test_config_committer.py`（两配置项分类）、`camera_model_testkit.py`（project/consistent_detection 增 distortion 参数）。

## 新增/变更的功能点

- 三级畸变开关：`camera_distortion_apply`（运行时等效零畸变 + 等效指纹，重启生效）、`camera_distortion_solve`（标定求解跳过畸变优化，finish 活读）、可辨识性闸（覆盖内最大畸变效应 ≤ 重投影噪声 → 收缩为零畸变）。

## 测试结果

- 触达范围 13 个测试文件 226 passed（含 `uv run pytest` 于 worktree）；前端 `npm test` 26 passed；`uv run ruff check src/ tests/` 零告警、format 通过。
- 全量 `uv run pytest tests/ -q` 见交付报告（交付前跑一次）。

## 关键实测发现（与 spec 冲突，待主代理裁决）

- 用 `data/logs/20260821_200833.log` 现场 27 点重放 calibrate（3072×2048、focal 2660.4、观测位 z=0.340255、anchor_touch_z=0.098836）：解畸变重投影 0.6384px（spec 0.64 ✓）、零畸变 0.7315px（spec 0.73 ✓）、k2≈0.471（spec 0.47 ✓）——重放与 spec 事实完全吻合。
- 但 `effect_px = max(|raw−rectify|)` 实测 = **6.02px**（spec 记为「效应 ~0.5px」），噪声 0.64px → **ratio 9.4 > MARGIN 1.0 → 闸不触发**。spec 第 8 节「现场闸应判定不可辨识」与第 5 节「效应 ~0.5px < 噪声 0.64px」与实际数据不符：实际畸变效应远大于噪声，按定稿公式闸不会收缩。
- 合成数据上该公式也几乎不触发（ratio 3~127）：Nelder-Mead 畸变解的结构特性使 max 效应恒 > mean 残差。即闸按定稿公式在可构造数据（含现场真实数据）上基本不触发。
- 建议（未实施，模块级决策待主代理）：可辨识性真实信号是「解畸变相对零畸变的重投影改善」（现场 0.73→0.64，仅 0.09px < 噪声），即 `reproj_zero − reproj_distorted ≤ 噪声 × MARGIN` 类判据；或保留现闸但接受其基本不触发（无害，只拦极端收缩场景）。

## 遗留问题或下一步

1. 闸公式与 spec 测试预期的冲突待主代理裁决（见上）。
2. `camera_distortion_solve` 未进 GUI to_groups（spec 只要求进 committer live 组）——若需设置页可见需补 locale configPanel 键。
3. 期 2（光心归中 + 大覆盖扫点）不在本期。
