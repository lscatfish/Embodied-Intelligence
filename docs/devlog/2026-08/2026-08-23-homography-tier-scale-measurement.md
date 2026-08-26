# 2026-08-23 抬高档步长档首实测与角点实拍验证（issue #773）

## 背景

现场实锤：九点标定抬高档步长原按「法兰高度距离比」放大（`tier_step_m`，相似三角形
口径），但光心 ≠ 法兰——安装偏移未知且不定，真机 +10cm 档按距离比放大会过放 12.3%，
外围 6 点全部出画，标定无法收口。修复：抬高档步长改为在该档高度档首实测像素尺度，
按实测比例/重算铺满裁决；自动步长会话再经角点实拍验证兜底。决策全文见 issue #773
评论。

## 修改文件

- `src/embodied_agent/calibration/homography/sweep.py`：`SweepPointScanner.scan()`
  步长选择重构——固定倍率覆盖（`camera_tier_step_scale>0`，US23 物理常数进配置）旧
  语义不变；否则走新方法 `_resolve_tier_steps`（档步长裁决，结果缓存
  `session.measured_tier_steps`，同档重扫不重复实测/验证）：档 0 直接用基准步长
  （locate 反算/手填原值，不做角点验证——保持首点空检记 skipped 语义，#94/#129）；
  抬高档新方法 `_measure_tier_jacobian`——在当档高度、归中观察位 xy 上做 X/Y 各一次
  已知偏移（复用 `locate.ROUGH_OFFSET_M`）实测当档完整像素雅可比；首次抬升前在
  sweep_base 处补测基准高度像素尺度（px/m，缓存 `session.measured_base_px_per_m`，
  一会话一次）作档间比例基准；零检测或比例越 0.5~2.0 显式报错。自动步长会话按当档
  雅可比 `locate.auto_grid_steps_mm` 重算铺满步长，再过新方法 `_fit_steps_to_frame`
  角点实拍验证——逐角点移到位拍帧，块 bbox 连余量（`locate.FRAME_MARGIN_RATIO` ×
  图宽）须在画内，出画/掉检则双轴等比收缩 ×0.9（新常量 `_FIT_SHRINK`）重验至多 3 轮
  （`_FIT_MAX_SHRINK_ROUNDS`），仍出画显式报错；手填步长会话抬高档 = 手填值 ÷ 实测比例（ratio<1 → 放大，
  保持像素覆盖；不重算铺满、不验证）。会话新字段 `steps_auto`/`measured_base_px_per_m`/
  `measured_tier_ratios`（档→实测比例，view 以按档序号对齐的 list 暴露，键名
  `measured_tier_ratios`，view 另新增 `steps_auto`）；`CameraCalibrationSession` 新增
  `base_step_xy_mm` property，`tier_step_xy` 改用它（法兰距离比公式现仅余可达性预估
  （#632，高估=安全方向）与固定倍率覆盖两个消费方）。
- `src/embodied_agent/calibration/homography/locate.py`：`_finalize` 写
  `session.steps_auto`（旧 sweep_base_jacobian 方案废弃删除——粗定位 J 量于观察位而
  非归中位，透视下幅值可差 10%+，不可作档间比例基准）；`_block_half_extents_px`
  更名 `block_half_extents_px`（locate 步长反算与 sweep 档首实测共用）。
- `tests/embodied_agent/calibration/test_homography_sweep.py`：新增 #773 测试段（27 点
  全在画 + `measured_tier_ratios` 贴 oracle 真值且与法兰口径可区分 / 探针掉检报错 /
  `camera_tier_step_scale` 覆盖跳过探针 / 角点持续出画收缩 3 轮后报错）；既有
  `test_sweep_tier_pose_uses_scaled_step` 改实测比例断言（方向 ÷ ratio）、
  `test_quality_gate_scales_with_image_width` 抖动重定标 ±10px → ±14px（详见
  「评审修正」节）。
- `tests/embodied_agent/vision/camera_model_testkit.py`：`project`/
  `consistent_detection` 两 oracle 新增 `cam_offset` 关键字（光心相对法兰偏移覆盖，
  用放大「光心≠法兰」高度差复现真机距离比误放大，issue #773）。
- `tests/embodied_agent/vision/test_calibration_api.py`：`fail_calls` 序号映射更新
  （档 2 首点前探针 5 帧 = 基准高度 2 帧 + 当档 X/Y 探针 3 帧；档 3 首点前 3 帧，
  基准高度已缓存）。
- 文档：`src/embodied_agent/calibration/AGENTS.md`（sweep.py / reachability.py 两条目
  同步）、`src/embodied_agent/gui/AGENTS.md`（会话视图字段补 `steps_auto`/
  `measured_tier_ratios`），本开发日志。

## 新增/变更功能点

1. **抬高档步长档首实测**（issue #773 核心）：不再信任法兰高度距离比，改为在当档
   高度、归中观察位实测完整像素雅可比（X/Y 各一次 `ROUGH_OFFSET_M` 已知偏移），
   档间比例 = 当档实测 X 列幅值 ÷ 基准高度实测尺度。光心工作高度不定（安装偏移未知
   且不定），法兰距离比会系统过放大高档步长——现场 +10cm 档过放 12.3%。
2. **基准高度像素尺度补测**：首次抬升前在 sweep_base 处补测 px/m（一会话一次，缓存
   `measured_base_px_per_m`）作档间比例基准。粗定位雅可比量于观察位而非归中位，透视
   下两者幅值可差 10%+，不可借用作比例基准（废弃 locate 原 sweep_base_jacobian 方案）。
3. **自动步长角点实拍验证**：自动步长由档中心局部雅可比线性反算，大偏移下透视非线性
   使角点实际位移超线性预测（合成斜装场景实测超冲 4%~17%）——线性模型管不到角点，
   「铺满不出画」硬约束只能靠实拍兜底：`_fit_steps_to_frame` 逐角点移到位拍帧，块
   bbox 连余量须在画内；出画/掉检双轴等比收缩 ×0.9 重验至多 3 轮（覆盖 ~27% 超冲），
   仍出画显式报错，不静默放行。
4. **手填步长会话**：抬高档 = 手填值 ÷ 实测比例（ratio < 1 → 放大，保持像素覆盖；
   方向经 code-review Spec 轴纠正——× ratio 会把步长算反），尊重人工覆盖意图
   （不重算铺满、不验证）；固定倍率覆盖（US23）旧语义零变化，不做档首实测。
5. **失败语义无兜底**：实测帧零检测或比例越物理边界（0.5~2.0）显式报错，不静默退回
   法兰距离比。

## 评审修正（code-review 双轴发现，同 PR 修复）

- **Spec 轴 major**：手填路径步长方向颠倒（× ratio → ÷ ratio），迁移测试同步解锁
  错误断言并补 `ratio < 1.0` 场景不变量断言；`test_quality_gate_scales_with_image_width`
  因方向修正后网格铺开变宽、误差实现值下移，抖动定标 ±10px → ±14px（±10px 在 1280
  已落闸内 ~7px，不再覆盖「基准宽度被拦」语义；±14px 下 2560 = 10.0px 过闸下半区、
  1280 = 21.6px 被拦，两宽度 distortion_gated 均 False，纯质量闸换算语义不变）。
- **Spec/Standards 共同**：cross5 等无对角点形状角点过滤空集 → 验证静默跳过；修为
  「无角点形状退到单轴极值点并集（边中点）」，新增
  `test_sweep_corner_fit_covers_cross5_edge_midpoints` 锁定（验证帧打在 4 个边中点
  方位上）。
- **Standards**：档首三点雅可比数学复用 `solve_pixel_jacobian`（实测位姿样本，同一
  功能单点实现，删除手写差分）；`GridShape.max_indices()` 收敛三处 max |序号| 推导；
  `gui/AGENTS.md` 会话视图字段补 `steps_auto`/`measured_tier_ratios`。
- 判断级未处理项：`_capture_frame` 4 元组返回（Data Clumps，单点解包，暂不收敛）。

## 测试结果

- `tests/embodied_agent/calibration/test_homography_sweep.py`、`tests/.../
  test_calibration_api.py`：新增/更新用例全部通过。
- 全量 `uv run pytest tests/ -q`：**1937 passed + 1 项并行时序 flake
  `test_factory_construction_is_fast`、单跑通过**（与本次改动无关，既有并行 flaky）。
- `ruff check tests/ src/` 零告警。

## 遗留问题

- 真机现场验收待做：90° 安装 + 近物块场景重跑九点标定，三档 27 点全部 confirmed，
  见 issue #773 验收标准。
