# 检测层泛白第四档 + 复检空检出默认阈值受控回退（#1890/#1891）

## 变更

### 1. 检测器泛白第四档（detector.py）

档案路径三级（严格 → S/V 放宽 → 去面积窗）全空时新增第四级：S 下限直降 5 再试
（`_WASHED_FALLBACK_MIN_S`），只捞「Hue 仍在窗内、饱和度被光照洗掉」的块。防线：
Hue 档案边界与 V 互斥上限沿用放宽档语义（低饱和像素 H 由噪声主导，放宽即串色）+
**实心性门**（`_detect_with(solid_only=True)`，RETR_CCOMP 顶层无子洞）——亮块被
V 上限剥掉内部后残留的模糊边缘空环（外轮廓面积≈整块、方形约束全过）只有实心门
拦得住（橙块经棕档案串色回归用例锁死）。

### 2. 复检空检出默认阈值受控回退（backend.py + service.py）

`measure_block_on_surface` 档案链空检出时：同帧 DEFAULT_ONLY 复检
（`backend.detect_on_surface_default_prior`），按表面接触高度解算后仅当
expected±20mm（`_DEFAULT_PRIOR_RADIUS_M`）内**恰有一个**候选才采纳——位置先验
+ 唯一性双门防默认域串色（区别于 #182 禁止的无条件回退）；无果维持重拍复核与
not_detected 语义。`SurfaceMeasurement.fallback` 记录检出来源（"default_prior"）。

## 现场事故闭环验证（真实数据离线）

- 22:08 青块叠放漏检→halted（#1891）：事故帧上回退命中 (-740.0,-96.5)mm、距期望
  **1.5mm**（原 not_detected）——青块 H=102 漂出档案窄窗 (86,92) 且 S=148 低于
  放宽下限 156，档案链与泛白档都救不了，由默认域+位置先验兜住
- 21:56 泛白紫帧 / 21:06 红帧：行为逐位不变（1 候选，无新增误检）

## 测试

- tests/embodied_agent/vision/test_opencv_detector_profile.py：泛白第四档 5 例
  （S 崩塌捞起 / H 漂出仍拒 / 纯灰不进 / V 互斥上限保持 / 健康块不变）
- tests/embodied_agent/vision/test_surface_service.py：回退 4 例（命中 / 远候选拒 /
  多候选拒 / 正常检出无标记）；既有橙经棕串色用例成为实心门回归锁
- vision 413 passed / agent 552 passed / 其余目录全量通过

## 遗留

- #1890 的「Hue 已漂出窗」家族（实测同块 H 跨全色轮）任何 H 窗都救不了——
  需要 ROI 局部对比度 + 世界尺寸校验的位先验方案，另票规划
- #1889 底边截断 / #1892 扭转角为独立修复线，本 PR 不涉及
