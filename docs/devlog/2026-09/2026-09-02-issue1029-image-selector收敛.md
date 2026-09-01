# 2026-09-02 issue #1029：拍照最新图选择器收敛唯一实现

## 背景与结论

issue #1029 复查结论属实：`VmClient._latest_image`（`vision/vm/client.py`）与
`OpenCVDetectBackend._latest_image`（`vision/opencv/backend.py`）是同一选择逻辑的
手抄重复（glob `00_*.jpeg` + `00_*.jpg` → 文件名倒序 → 取最新），违反「同一功能
禁止重复实现」强制规则。历史实证 `75ac3720`（2026-07-30，.jpg 支持）被迫同时人肉
修改两处 glob，「命名规则变化需双改」已真实发生过一次。

两处无图语义不同且均被正确消费，收敛只动选择器本体：
- VmClient 无图 → `""`（`capture_task_card` 轮询中间态，`test_vm_client.py`/`test_camera_snapshot.py` 锁定）
- OpenCV 无图 → `FileNotFoundError`（检测前无图 = 检测无从进行的终止态）

## 变更

- 新增 `src/embodied_agent/vision/image_selector.py`：纯函数
  `latest_capture_image(image_dir) -> Path | None`（唯一实现，命名规则变化只改一处）
- `vision/vm/client.py` / `vision/opencv/backend.py` 两处 `_latest_image` 改为
  一行语义包装（None → `""` / `FileNotFoundError`），公开行为与错误消息零变化，
  顺带消除 backend 函数体内局部 `from pathlib import Path` import
- 新增 `tests/embodied_agent/vision/test_image_selector.py`：L0 单测（选择器本体唯一锁定点）
- 更新 `vision/AGENTS.md` 文件地图登记新模块

## 测试结果

- ruff check / ruff format --check：全绿
- 新单测 + vm/net 全树 + vision 全树：309 passed
- opencv 后端检测链路（smoke/service/detect_colors/confirm_placed/selection/tracer/review_fixes）：41 passed
- calibration 域拍照路径（homography_cancel/plane_session/homography_sweep）：67 passed

全部通过，无跳过。

## 遗留 / 观察

- `src/simulator/net/vision_server.py::_write_image` 也有同款 `00_*.jpeg/jpg` glob，
  但那是「列全量删最旧维持上限」的修剪操作（不同函数不同语义），不在本 issue 收敛
  范围；若未来统一命名规则，可考虑抽共享枚举原语，暂不开票。
