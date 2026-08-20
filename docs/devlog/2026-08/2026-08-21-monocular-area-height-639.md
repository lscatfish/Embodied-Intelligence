# 2026-08-21 单目估高面积口径与标定质量闸放宽（issue #639）

## 修改文件

- `src/embodied_agent/vision/opencv/camera_model.py`：`estimate_plane_touch_z` 面积口径重写——签名改为 `(area_px, center_px, *, capture_pose, size_mm)`，消费掩码像素面积 + 检测质心，掩码面积在畸变图像域量得，先按质心处畸变映射局部 Jacobian 折算到去畸变域，再按质心世界点处单应 Jacobian 行列式换算世界面积，对「世界面积 − size²」二分求根
- `src/embodied_agent/vision/opencv/backend.py` 与 `src/embodied_agent/calibration/homography_sweep.py`：调用方改传 `det["area"]` 与质心（不再消费角点边长）
- `src/embodied_agent/calibration/homography_sweep.py`：质量闸 `QUALITY_GATE_PX` 1.0→10.0（#639 复审裁决：名义保留只拦灾难性数据，跨档一致性对量化噪声敏感实测上限 7px，方便日后回收；#644 图宽换算保留）
- `tests/embodied_agent/vision/camera_model_testkit.py`：`consistent_detection` 的 `area` 从世界 mm² 修为与生产同语义的像素面积；评审后面积计算收敛为共享 helper `mask_area_px`（cv2.contourArea，与生产 detector 同语义，test_camera_model.py 复用）
- `tests/embodied_agent/vision/test_camera_model.py`：估高测试改面积口径
- `tests/embodied_agent/vision/test_homography_sweep.py`：闸测试改 10.0px 基准 + 新增放宽准入测试（评审后断言加磅为 (1.0, 10.0] 区间，直接证明旧闸必拦场景在新闸放行）；`_ScaledDetection` 补 `area` 按 sx·sy 平方律缩放（评审发现：面积口径下不缩放会静默失真）
- `tests/embodied_agent/vision/test_calibration_api.py`：顺手修存量 F401
- `src/embodied_agent/config.py`、`agent/tasks/assembly_step.py`、`calibration/compensation_session.py`：grip_press 注释语义更新（估高偏早停根因已随面积口径消除，下压量转为弹簧安全余量；评审发现的注释漂移）
- `CONTEXT.md`：单目估高/吸取下压量术语更新

## 新增/变更功能点

#639 根因修复——旧边长口径因掩码含侧面色带系统性偏高 ~8.5mm（槽底→块高 21.5mm→台面 ~2× 偏差），面积口径把边界偏差从对边长的一阶污染降为对面积的二阶小量；标定质量闸大幅放宽。

## 测试结果

- `tests/embodied_agent/vision/` 273 passed
- ruff check / format 通过

## 遗留

- 质心 Jacobian 面积换算的透视非均匀性为 (s/D)² 阶小量（合成场景实测 <2mm）
- 真机侧面色带对面积口径的残余影响待现场验证（验收由现场跑仿真/真机测试）
- #637（抓放高度组装三处重复实现收口）留作后续票
