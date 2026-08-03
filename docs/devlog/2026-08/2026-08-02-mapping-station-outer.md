# 2026-08-02 issue #208 建图改站位外循环 + 单站位一图多色

> 对应 GitHub issue #208。
> 3 点采样建图（CAPTURE_POSITIONS=3）从"颜色外循环 × 站位内循环"改为"站位外循环 + 每站位一次拍照、同帧识别全部待测色"，建图移动次数与颜色数解耦。

## 背景与动机

`_initial_mapping()`（`src/embodied_agent/agent/tasks/assembly_task.py`）旧循环结构：

```text
for area in (B, T):
    for color in 该区域相关颜色:      # 最多 6 色
        for wp in 3 个采样站位:
            goto(wp)                  # 移动
            detect(color)             # 拍一张照，只识别这一种颜色
```

每个（颜色, 站位）组合都移动一次 + 拍照一张：6 色 × 3 站位 × 2 区最多 36 次移动（2026-08-02 现场观察约 18 次往返），全程数分钟，体验差且磨损机构。

新结构：

```text
for area in (B, T):
    for wp in 3 个采样站位:
        goto(wp)
        image = capture_once()
        for color in 该区域相关颜色:
            detect_from(image, color)   # 同一帧识别全部待测色
```

每区最多 3 次移动、两区最多 6 次，移动次数 = 去重后有效站位数，与颜色数解耦。

## 修改文件清单

| 文件 | 说明 |
| --- | --- |
| `src/embodied_agent/agent/tasks/assembly_task.py` | `_initial_mapping` 改站位外循环：每站位 goto 一次后调 `detect_blocks_multi`/`detect_trays_multi` 同帧多色，样本按色归集；该区域无待测色时整区跳过（与旧结构一致零移动）。#187 退化治理（无效位姿拒往、`_STATION_DEDUP_M` 站位去重、`_accept_samples` 样本合理性门）完整保留——站位外循环下去重天然按站位生效，语义与旧"每色重置"等价（同色样本集不变） |
| `src/embodied_agent/vision/service.py` | 新增 `detect_blocks_multi`/`detect_trays_multi(colors, pose, waypoint=)`：OpenCV 证据后端走 `detect_colors` 一图多色；**VM 后端协议限制（裸颜色命令即触发一次拍照，协议 V2.0）无同帧多色能力，逐色走 `detect_blocks`/`detect_trays` 旧路径——VM 后端行为不变**。托盘路径层/z 语义与 `detect_trays` 业务路径一致（`tray_floor` 作用域 + 放置高度覆写） |
| `src/embodied_agent/vision/backend.py` | `EvidenceBackend` 协议新增 `detect_colors` 成员（只挂证据后端，VM 适配器不实现） |
| `src/embodied_agent/vision/opencv/backend.py` | `detect_with_evidence` 拆出 `_capture_once` + `_detect_from_image`；新增 `detect_colors`：一次 CAPTURE、同一图像路径逐色检测，各色结果与逐色 `detect_with_evidence` 等价 |
| `tools/vm_smoke_server/replay.py` | `load_replay_pool` 新增 `drop_filenames` 参数（按文件名剔除单张照片）——`skip_waypoints` 是点位级剔除，表达不了"同站位保留首张、剔除其余 20 张冗余建图照"；未知文件名抛 `ValueError` |
| `tests/agent/test_mapping_station_outer.py`（新增，5 个用例） | 核心断言 goto 次数 == 去重后站位数（3 互异站位两区 = 6，不再 = 颜色数×站位数 36）；OpenCV 后端每站位只走一次 `detect_colors`（单色 `detect` 被调即失败）；12 个 mapped 键逐键断言与旧逻辑口径一致（同色同站位样本集 → 合理性门 → 平均）；发散样本拒绝、重复站位去重在新结构下仍生效；VM 后端 `detect_count == 36` pinning 逐色行为不变 |
| `tests/agent/test_mapping_guard.py` | 站位外循环新计数：重复站位 24→4、互异站位 36→6、仅 obs 有效 12→2；按需扫描 2 区 × 2 站位 = 4（数值与旧 2 色 × 2 站位巧合相同，注释说明） |
| `tests/agent/test_agent_flow.py` | `MockVm` 新增 `detect_count`（detect_objects 调用计数，VM 逐色行为 pinning 用） |
| `tests/vision/test_detect_colors.py`（新增，2 个用例） | 真 OpenCV 后端 `detect_colors`：CAPTURE 只调一次、各色共用同一图像路径；同色结果与逐色 `detect_with_evidence` 坐标一致 |
| `tests/vision/test_service_opencv.py` | `FakeTrayPurposeBackend` 补 `detect_colors` 协议成员（EvidenceBackend 协议加方法后 isinstance 检查需要） |
| `tests/replay/test_e2e_replay.py` | 回放池按一图多色新 CAPTURE 序列重剪：建图段 24→4（每站位首张录制照，其余 20 张 `drop_filenames` 剔除），`EXPECTED_CAPTURES` 49→29（1 任务卡 + 4 建图 + 18 抓放复测 + 6 复测双帧） |
| `tests/replay/test_smoke_replay.py` | 新增 `drop_filenames` 契约测试（剔除生效、未知文件名报错） |

## 移动/拍照次数对比

| 场景 | 旧（颜色外循环） | 新（站位外循环） |
| --- | --- | --- |
| 3 站位全示教互异 | 36 次 goto | 6 次 goto |
| pack4 实况（left/right 同位姿去重） | 24 次 goto | 4 次 goto |
| 仅 obs 有效 | 12 次 goto | 2 次 goto |
| OpenCV 建图拍照（3 站位互异） | 36 张 | 6 张 |
| VM 建图 detect 调用 | 36 次 | 36 次（协议一次一色，行为不变） |

## 测试结果

- `tests/agent/` + `tests/vision/`：**529 passed, 2 skipped**（2 个 skip 为既有跳过项）。
- `tests/replay/` + `tests/e2e/`：**55 passed**——含真实 LM Studio 全链路回放 `test_e2e_replay.py`：29 张照片按新序全部消费、6 步 GRIP/RELEASE 各 6 次、复测全通过、`world.placed` 与录制当次一致（建图基准正确性的最强回归）。
- `tools/vm_smoke_server/` + `tests/gui/`：**175 passed**。
- `ruff check` 改动文件通过；新增文件 `ruff format` 通过（4 个改动源文件属 main 上既有 format drift，未整体重排）。

## 遗留问题 / 下一步

- [ ] 真机验证建图段耗时与移动次数（预期 pack4 场景 24→4 次 goto）。
- [ ] VM 后端若将来支持同帧多色（VM 侧能力），`detect_blocks_multi`/`detect_trays_multi` 的 VM 分支可切换，任务层无需再改。
