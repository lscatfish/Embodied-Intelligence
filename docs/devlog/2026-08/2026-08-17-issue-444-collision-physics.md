# 2026-08-17 issue #444：添加碰撞体积（全量重构，mujoco 3D 刚体动力学）

> 本文件为 issue #444 全量重构批次（`.scratch/issue-444-collision/` 下 7 张串行票）的共用开发日志，
> 每票施工后追加对应小节。分支 `feat/issue-444-collision-physics`（基于 sim @ 554773c）。
> GitHub 不可用期间仅本地提交、不开 PR；最终由主会话统一 PR 到 sim 并关联 #444。

## 背景

issue #444 要求方块/吸盘/板子之间补充碰撞体积。grilling 结论：现世界是 2.5D 解析模型
（`Block`/`Tray` 只有 x,y,yaw、方块无 z、板尺寸只在渲染层常量），互相穿透，与其打补丁
不如全量重构为 mujoco 全 3D 刚体动力学（ADR 0019）。全局共识、现状事实、票拆分见
`.scratch/issue-444-collision/README.md`。

---

## 票 01：ADR 落笔 + mujoco 依赖引入

**施工日期**：2026-08-17

### 修改文件

- `docs/adr/0019-simulator-3d-physics-mujoco.md`（新增，由主会话 grilling 写就，本票不改动）
- `pyproject.toml`：主依赖 `dependencies` 新增 `mujoco>=3.11`（插在 loguru 与 numpy 之间，保持字母序）
- `uv.lock`：`uv sync` 解析后新增 mujoco 3.11.0（含 cp313 轮子）及相关传递依赖
- `docs/devlog/2026-08/2026-08-17-issue-444-collision-physics.md`（本文件，新增）

### 依赖分组取舍说明

- pyproject 现有分组：主依赖 `dependencies` + 可选 extra `speech-bridge` / `vision` /
  `speech-pc` / `speech` / `dev`；**没有 simulator 专用 extra**（simulator 属主包一部分，
  hatch wheel 直接打包 `src/simulator`）。故 mujoco 按 ADR 0019 决策放**主依赖**，不新建 extra。
- 版本下限 `>=3.11`：以 cp313 轮子可用为准，实际解析到 3.11.0（2026-07-28 发布，含
  cp313 win_amd64 / macosx_11_0_arm64 官方轮子），与 ADR「mujoco 3.11.0 有官方 cp313 轮子」事实一致。
- pybullet（无 cp313 轮子，源码编译不可接受）与自写动力学均已排除，理由落 ADR 0019
  Considered Options，此处不重复。

### 测试结果

- `uv sync --extra speech --extra dev --extra vision`：成功，自建 `.venv`
  （worktree 无 .venv，gitignore 不随 worktree），未用裸 `uv sync`（遵守根 AGENTS.md 铁律）。
- `uv run python -c "import mujoco; print(mujoco.__version__)"`：`mujoco 3.11.0` 通过。
- `uv run pytest tests_simulator/ -v`：**88 passed**（11.09s；16 条 fastapi/starlette
  testclient 弃用警告，与本次改动无关）。无任何运行时行为变化（本票未改运行时代码）。
- `uv run ruff check src/ tests/ tests_simulator/`：**All checks passed!**

### 遗留问题 / 下一步

- 无行为性遗留。下一步为票 02：`physics` 引擎封装模块 + 最小场景 tick
  （`.scratch/issue-444-collision/issues/02-physics-engine-wrapper.md`）。
- 本批后续票若变更 `src/simulator/AGENTS.md` 文件地图/弹簧/吸附/放下/碰撞语义，需同步
  更新该模块文档（ADR 0019 Consequences 已声明）。
