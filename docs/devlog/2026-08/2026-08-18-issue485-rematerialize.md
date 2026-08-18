# 2026-08-18 issue #485：SimWorld 重物化能力（工具头安装参数运行时重建引擎场景）+ reset 复用重物化

## 背景

仿真世界的引擎场景构造期一次性建完，吸盘安装参数（mount_drop/tilt_sx/tilt_sy/
rest_length，编译期烘焙进 mujoco slide 关节）运行时不可改。issue #469 要让面板滑块
实时调参，世界层必须先有「带着现有世界状态重建引擎场景」的能力。本票交付这个能力
（重物化 rematerialize），并吞并原候选 D：裁判 reset 改为走重物化，删除
`web/app.py` 的 `_reset_world_in_place` 逐字段手抄。#481（运动执行器）/#482（面板
视图）已在主线上，本票在其上施工。

## 修改文件

- `src/simulator/physics/world.py`：新增 `clear_scene()`（清空场景重建——把引擎场景
  重置为空的空 MjSpec，保持对象身份与锁/时间步长/种子，PhysicsTicker 与外部注入的
  PhysicsWorld 引用不失效；全部注册表清空后重新 add_* 即可完整重建）与
  `set_spring_compression()`（恢复吸盘弹簧压缩量，与 get_spring_compression 对称，
  压缩量钳到行程限位内并清零速度）。mujoco API 不泄漏到包外，只增不改。
- `src/simulator/world.py`：新增 `rematerialize(mount=None, *, settle_steps=...)`
  （重物化——重建前从引擎逐刚体读全 3D 位姿含翻倒/托盘板/法兰 mocap/吸盘压缩量 →
  持有中方块先解焊 → 应用新安装参数（新 SuctionSpring 替换 ToolHead.spring，校验沿用
  构造期非法倾角校验，失败不改变世界状态）→ `physics.clear_scene()` 后以新参数重建
  （复用 `_build_physics_scene`/`_build_toolhead` 可重入性）→ 写回全部刚体 3D 位姿
  （不是从实体缓存重镜像——缓存只有 x/y/yaw/z 投影，翻倒姿态会丢）与压缩量 → 持有中
  方块按当前相对位姿重焊（重焊先于沉降，持有方块沉降期不自由落体）→ 沉降）与
  `reset_to_default(mount=None)`（reset 走重物化——从 fresh `default_world()` 状态
  重物化：默认布局/默认安装参数应用到现有实体（世界对象身份不变），镜像到旧引擎后
  `rematerialize(mount, settle_steps=0)` 重建，与 `default_world()` 构造态逐位一致）。
- `src/simulator/web/app.py`：删除 `_reset_world_in_place` 逐字段手抄；
  `POST /api/reset` 改调 `world.reset_to_default()`（reset 走重物化，安装参数一并还原）；
  移除不再使用的 default_world 导入；模块 docstring 同步。
- `tests_simulator/test_world_model.py`：新增「重物化」测试段（见测试结果）。
- `tests_simulator/test_panel_app.py`：新增 reset 还原安装参数端点测试。
- `src/simulator/AGENTS.md`：physics/ 条目补 clear_scene/set_spring_compression、
  world.py 条目加重物化、关键语义新增「重物化」条目、web/ 条目补 reset 走重物化语义。

## 新增/变更功能点

1. `SimWorld.rematerialize(mount=None, *, settle_steps=...)`：带着现有世界状态整体
   重建引擎场景，工具头安装参数运行时调节的唯一通道；mount=None 同参重建（世界状态
   零漂移，snapshot/panel_view 逐位一致）；语义保证「调参不得改变除工具头几何外的
   世界状态」（翻倒方块不「站起来」、持有关系保留、吸盘压缩量恢复）；文档化前提
   「无在途运动」（运动中拒调是 #469 面板端点的 409 职责）。
2. `SimWorld.reset_to_default(mount=None)`：裁判 reset 复用重物化路径——布局回默认 +
   安装参数一并还原（消解 #469 后「reset 不还原参数」的预备 bug），世界对象身份不变。
3. `PhysicsWorld.clear_scene()`：清空场景重建能力，保持对象身份（ticker 与外部注入
   引用不失效），是重物化的引擎侧支撑。走「清空重建」路径而非「新建替换」——SimWorld
   内部持有引用（physics/ticker）语义不变，外部注入引用不失效。

## 测试结果

- `uv run pytest tests_simulator/test_world_model.py tests_simulator/test_panel_app.py`：
  59 passed（新增 7 用例）。
- 全量 `uv run pytest tests_simulator/`：131（既有）+ 7（新增）= 138 passed，全绿。
- `uv run ruff check src/ tests_simulator/` 与 `uv run ruff format`（改动文件）干净。
- 单测试 <5s：world+panel 子集 3.56s。

## 遗留问题 / 下一步

- 面板滑块实时调参端点/UI/YAML 写回归 #469（本票只交世界层能力 + 直测；运动中 409
  拒调也是 #469 职责）。
- reset 还原到**内置默认**安装参数（`default_world()` 同源）；若现场用 `simulator.yaml`
  自定义安装参数启动，reset 后参数回到内置默认而非启动值——#469 落地面板滑块时如需要
  「还原到启动值」可再议（本票按 grilling 定案「从 fresh default_world() 状态重物化」）。
- ADR 0018/0019 中「重启生效」类措辞按定案在 #469 落地时再改，本票未动 ADR。
