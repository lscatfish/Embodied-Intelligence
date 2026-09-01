# 2026-09-01 issue #1149 腕部光 emission 测试绝对锚

## 变更点

- `tests/simulator/render/optix/test_params.py` `test_wrist_light_at_camera_with_calibrated_emission`：
  - 去掉 `scale = 0.8 * _WRIST_EMISSION_SCALE` 自证期望（期望由被测常数算出，常数漂移恒绿）；
  - 改为三通道字面量锚 `(0.018, 0.015983, 0.013417) == wrist_emission (rel=1e-3)`，
    字面量按 IEC 61966-2-1 手工导出（0xfff2e0 → 线性 1.0/0.8879/0.7454，× 0.8 强度
    × 0.0225 换算），R 通道 0.018 即 P0 探针（#914）腕部光 emission 标定量级
    （devlog 2026-08-27-pr-c-optix-adapter-selection）；
  - 删除测试文件对生产常数 `_WRIST_EMISSION_SCALE` 的 import（全仓最后一个外部引用），
    与同文件姊妹断言（key light 字面量 (6.5,6.5,6.5)、env 0.6×0.65）的锚定约定对齐。

生产代码零改动：`_WRIST_EMISSION_SCALE = 0.0225` 保持 Python 模块常量。复查评论的可选项
「上收进 simulator.yaml lighting.pathtrace」未做——#916 决议只覆盖 JS 侧 PT 常量，腕部
系数是 native 专属单位换算（WebGL 侧 three.js SpotLight candela 语义无换算），复查自评
「非本票必需」；上收牵连 mount 校验/面板 payload/JS 消费面，违反最小改动纪律。

## 与复查评论的两处数值勘误

- G 通道线性值：评论写 0.88779，精确值 0.8879231（B 通道 0.74549 vs 精确 0.7454042）；
  两者在 rel=1e-3 容差内均可用，本实现取精确计算值导出的 emission 字面量。

## 测试结果

- `uv run pytest tests/simulator/render/optix/test_params.py`：22 passed（46s）。
- 变异验证：临时把 `_WRIST_EMISSION_SCALE` 改 0.225（小数点错位），该测试立即 FAIL
  （0.18 ≠ 0.018）——旧写法同变异恒绿，自证缺陷确认消除；验证后已还原生产文件。
- `uv run ruff check/format`：通过。

## 遗留

- 腕部光绝对亮度在真 GPU 出图链上仍只有相对闸（contract.py §4 `lit > unlit * 1.5`）；
  绝对画质对拍属 PR-D 口径（人眼并排，#743），非本票范围。
