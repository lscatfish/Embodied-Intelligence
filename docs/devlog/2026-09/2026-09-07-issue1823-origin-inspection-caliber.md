# 2026-09-07 origin_inspection 打磨：基准帧环带块体剪影口径 + 四态子函数拆分（issue #1823）

## 背景

工包C（#1813）双轴评审 P3 遗留：基准帧环带用原始像素缩放构造，与当前帧
ROI 的世界足迹重投影口径不一致，评审以「视差 <1mm 被 3mm 缓冲吸收」裁决
为非功能缺口，要求统一口径；同时 `inspect_source_origin` 函数偏长待拆。

## 关键实测发现（决定方案走向）

直接按字面统一（基准帧环带也走台面足迹重投影）在合成斜装场景实测失败：
基准帧里原位块必然在场，其块顶像相对台面足迹像存在视差外扩（合成场景
离光轴 68mm → ~4mm），溢出「足迹+3mm」的新环带内界，块自身候选触发
「基准帧环带被候选覆盖」闸（10/19 测试同因失败）。即「视差 <1mm」前提
只在近轴观测成立，斜装下不成立——基准帧环带须让开的是块的**外观像**
（含视差溢出），而非台面足迹像。

## 变更点

- `vision/opencv/origin_inspection.py`：
  - 新增 `_block_silhouette_px`：世界足迹四角在台面 T 与块顶 SOURCE_BLOCK
    两高度各重投影一次，取八点凸包 = 块体剪影像（竖直棱柱的针孔投影恰为
    顶/底面投影凸包，任意相机倾角下精确；模型对目标面高度严格线性，
    系统误差为零，残留仅标定亚像素残差，3mm 缓冲回归只吸收检测取整伪影
    的本职）。基准帧环带内界改用剪影凸包 + 内缩缓冲，外界仍为台面足迹
    外扩（基准位姿重投影）——两帧环带统一为世界足迹重投影口径，且斜装
    正确。
  - `inspect_source_origin` 拆分为编排入口 + 四个判定子函数：
    `_restore_origin_region`（① 区域还原）/ `_reference_band_background`
    （② 基准帧环带背景证据）/ `_judge_candidate_occupation`（③a 候选占用
    裁决）/ `_judge_background`（③b 背景比较终局裁决）；子函数产出内部
    `_Verdict`，主入口统一装配 `OriginInspection`。对外签名与语义不变。
- 文档：模块 docstring ① 节与 `vision/AGENTS.md` origin_inspection 条目
  同步剪影口径与拆分结构。
- 测试：零改动（曾试移合成场景点位对齐近轴，剪影方案落地后回退——斜装
  场景原样通过正是本方案的设计目标）。

## 测试结果

- `test_origin_inspection.py`：19 通过（含斜装离轴场景，原点位列不变）。
- 消费方回归 `test_surface_service.py` + `test_assembly_recovery.py` +
  `test_logging.py`：65 通过。
- `ruff format` + `ruff check`（改动文件）：通过。

## 遗留

- 无。issue #1823 两条（口径统一、函数拆分）均落地，待 PR 合入后按流程
  关票。
