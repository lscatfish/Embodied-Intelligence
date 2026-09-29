# task2_verify 浓缩后基线尝试（2026-09-29，受阻留档）

## 命令
EMBODIED_RUNTIME_CONFIG=data/sim_runtime_0927 uv run python tools/task2_verify/main.py
（另一跑不带的默认 runtime_config——同错）

## 结果：rig 构造期失败（未进入任何场景）
ValueError: 重锚越界：台面块 red 局部 (0.970,-0.048) 超出工作台面界 ±0.6——示教 obs 离档案几何过远

## 结论
1. **与 45→19 删除无关**：删除前的原始注册表（45 场景）在当前环境同样死在同一行
   （第一跑实锤），失败发生在 rig 构造（reanchor_layout_to_waypoints），先于场景执行。
2. 根因方向：2026-09-27 夜仿真世界大改（块高固化 16mm / 板厚 2.6mm / 槽距 85×75 /
   相机安装 oracle 重解 dz=-0.094）之后，bj1 布景与重锚假设从未与新世界重对齐——
   套件最后一次全绿（71ae0ae5，9-27 白天）在大改之前。
3. 待办（下一步）：rig 与新仿真世界重对齐（重生成/重标定 bj1 fixture 或重锚口径），
   然后 19 场景基线 → 新增 3 场景（规格见 devlog 2026-09-29-task2verify 浓缩）。
