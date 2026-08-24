# 2026-08-24 plane↔homography 顺序敏感循环 import 修复（issue #853）

## 背景与根因

`plane/session.py:41` import `homography.capture_utils` → 触发 `homography/__init__.py`
eager import `sweep` → `sweep.py:66` 反向 `from ...plane.session import is_valid_jog_step_mm`
→ 此时 `plane.session` 尚未初始化完成 → ImportError。homography-first 导入无事
（顺序敏感），此前被测试导入顺序掩盖；以 plane 为入口全新解释器导入即炸。

## 定案方案

calibration 域内中立小模块 `jog.py` 承载点动步长校验原子，两域直连，环断开。

## 新增/变更的功能点

- 新建 `src/embodied_agent/calibration/jog.py`：从 `plane/session.py` 原样迁入
  `JOG_TRANSLATION_STEPS_MM` 与 `is_valid_jog_step_mm`（docstring 原样）；模块头
  docstring 说明定位（plane/homography 两域共享、纯常量+谓词、零依赖，#853 环解）。
- `plane/session.py`：删除 L55-66 两符号定义；新增
  `from embodied_agent.calibration.jog import is_valid_jog_step_mm`；`__all__` 删除
  `"JOG_TRANSLATION_STEPS_MM"`（少兼容不留转发）。
- `plane/__init__.py`：`is_valid_jog_step_mm` 改从 `calibration.jog` 引，包门面导出
  保留（同 homography/__init__ 对 HomographySessionError 的先例）。
- `homography/sweep.py:66`：`from ...plane.session import is_valid_jog_step_mm` →
  `from embodied_agent.calibration.jog import is_valid_jog_step_mm`（环断开关键边，
  本票唯一触碰 sweep.py 的一行）。
- `tests/embodied_agent/calibration/test_plane_session.py`：`is_valid_jog_step_mm`
  import 源由 `plane.session` 改为 `calibration.jog`（断言一字不动）。
- 文档：`src/embodied_agent/calibration/AGENTS.md` 补 `jog.py` 一行，并更新两处
  「唯一实现地」指向（`plane/session` → `calibration/jog`）。

## 测试结果

- 基线复现：修复前 `uv run python -c "import embodied_agent.calibration.plane"` →
  ImportError（cannot import name 'is_valid_jog_step_mm' ... circular import）。
- 修复后：plane / homography / compensation 三个全新解释器 import 全部 OK。
- 定向：`pytest tests/embodied_agent/calibration/ tests/embodied_agent/gui/ -q` →
  651 passed。
- 全量：`pytest tests/ -v` → 2012 passed、21 skipped、5 errors（全部为
  `tests/simulator/render/webgl/test_pathtrace_renderer.py` 的 `@webgl_gpu`
  pathtrace 出图环境问题 #851，与本改动无关，不算失败）。
- ruff format / check 干净；grep 核实全仓再无
  `from embodied_agent.calibration.plane.session import is_valid_jog_step_mm` 与
  `plane.session import JOG` 残留。

## 遗留问题或下一步计划

- sweep.py / plane/session.py 存在在途 PR（#858/#859）同面改动，排序由主代理处理。
- 无其它遗留。
