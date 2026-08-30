# ADR 0028：杯尖偏心双触从相机标定序列拆出为独立工具标定模块

> 日期：2026-08-30
> 状态：已实施（issue #735）。延续 ADR 0023（杯尖偏心双触测量）与 ADR 0024
> （tip 双触暂留 homography 序列的务实安排），按插拔架构落地领域归位。

## 背景

ADR 0023 定案杯尖偏心用双触测量 w，并随相机模型一同发布（`camera_model.json` 的
`cup_eccentricity_xy`，进内容指纹）。ADR 0024 把 tip 双触留在 `HOMOGRAPHY_SEQUENCE`
内是务实选择——复用同一 anchor 触摸，长期拆到独立工具标定模块另行跟踪。

领域错位长期存在：双触测的是**吸盘（工具）的位置外参 w**——与垂直度 ΔR（姿态
外参）同为工具外参的正交分量（任务二文档 §3.2/§3.3），不属于相机标定。w 随相机
模型发布带来两个实际问题：

1. **粒度错位**：相机重标（换视角/重装相机/重做扫点）会连带作废 w，而 w 只与吸盘
   几何相关，与相机视角无关；失效链粗到「相机模型整枚指纹」。
2. **归属错位**：homography 序列被「可选双触步 + 会话内点动」占着，相机标定页的
   流程语义被工具标定能力污染。

## 决定

1. **新子包 `calibration/tool/`（吸盘工具标定域，与 verticality 同级）**：
   - `math.py` = `solve_cup_eccentricity` 纯数学（从 `homography/cup_eccentricity.py`
     平移，守卫不变：yaw 间隔 90°±15° / 姿态倾斜一致 ≤2° / 两触 z 一致 ≤2mm /
     |w|≤20mm）+ `ToolCalibrationStore`；
   - `session.py` = `ToolCalibrationService` + `TOOL_SEQUENCE=(CupTipDualTouchStep,)`
     （步骤 id `"tip"`，可选可跳过；skip = 显式发布 w=None 置零缺省，语义同
     ADR 0023「未测量 = 置零」）+ `ToolCalibrationError`。
2. **w 独立持久化**：`runtime_config/calibration/tool/cup_eccentricity.json`；
   `fingerprint()` 即时计算 sha256（verticality 先例，不落盘指纹字段），文件缺省
   返回 None（指纹键缺省，旧样本不受影响）；w=None 也是有效测量（置零缺省的
   显式发布）。
3. **失效链第三键**：`resolve_calibration_fingerprints(..., cup_eccentricity_fingerprint=...)`
   产出 `fingerprints["cup_eccentricity"]`，placement session / compensation session /
   placement migration 三处接线；粒度从「相机模型整枚指纹」细化为「w 自身」——
   w 重测/置零/删除变化即触发下游放置校正样本与补偿经验作废，相机模型重标不再
   连带作废 w。
4. **anchor 记录抽公共原语**：`calibration/anchor.py`（GETPOSE + z 校验
   `anchor_min_drop_m`），homography 与 tool 两会话 start 旁路共用（同一功能禁止
   重复实现）；tool 会话 start 就位运动走 `HomographyMotion.move_sweep`、会话内
   点动走 `PlacementMotion.jog_translation`（仅 tip 步放行、仅平移）。
5. **相机 store 读兼容与删除时限**：`StoredCameraModel` 删 `cup_eccentricity_xy`
   字段、`publish()` 删该参数；`load()` 保留双 sha 公式读兼容——含键旧文件仍可读、
   值被忽略、无迁移（偏心一次性重测）。删除时限：现场相机模型文件全部重发布为
   无键格式后双公式与 golden 含键用例同删（预计 2026 年秋季赛前复标后）。
6. **REST 与前端**：`/api/tool` 前缀（状态/会话/start/步骤/删除/取消/结束）；统一
   点动 `POST /api/motion/jog {module:"tool"}`；`MOTION_JOG_READY_MODULES` homography
   出、tool 进；前端新增 `ToolCalibView.vue` + 路由 `/tool-calibration` + 导航
   「工具标定」，HomographyView 摘除 tip UI。

## 备选

- **留在 homography 序列（保持现状）**：领域错位持续，相机重标连带作废 w、失效链
  粒度粗；homography 页面语义被工具能力污染。否决。
- **复用 homography 的 anchor 内联**：两处复制 anchor 记录 + z 校验逻辑，违反
  「同一功能禁止重复实现」。否决，抽 `calibration/anchor.py` 单点。
- **指纹并入垂直度（同属工具外参）**：ΔR 与 w 正交、测量时机与重测动因不同，合并
  会相互连动作废（重测垂直度误伤 w 样本）。否决，独立第三键。

## 后果

- w 与相机模型解耦：相机重标不影响已测 w；重测 w 只作废依赖它的样本与经验，失效
  链粒度精确到 w 自身。
- homography 序列缩为三步（locate → sweep → review），tip UI 与会话内 jog 从相机
  标定页摘除；tool 独立成页，标定语义按域归位。
- 现场兼容：旧 `camera_model.json` 含键文件继续可读、值忽略不迁移，无数据丢失；
  首次工具标定落盘独立 store。
- 测试：新增 `tests/embodied_agent/calibration/test_tool_session.py`（15 用例）；
  sweep / motion_control / camera_store 旧测试迁移随本 issue 收口。

## 关联

- issue #735（本 ADR）、#658（杯尖双触，ADR 0023）、#720（标定域子包拆分）、
  #734（anchor 前置，ADR 0024）、#668（会话内 jog）、#672（序列引擎）、
  #690（测试纪律）；CONTEXT.md 术语「杯尖偏心 w / anchor」。
