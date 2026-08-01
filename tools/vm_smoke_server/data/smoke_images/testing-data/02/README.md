# calibration_20260731 — 2026-07-31 真机九点标定测试集

## 来源

- 运行日志：`data/logs/20260731_102452.log`（issue #125 九点标定自动扫点流程的两次真机标定）
- 原始照片：`data/real/00_YYYYMMDDHHMMSSfff.jpg`（VM CAPTURE 落地，本测试集为副本，重命名后按点组织）
- 标定结果：`data/calibration/homography/{waypoint}/01.json`（各子目录 `homography_result.json` 为副本）

> 说明：本目录现落于 `tools/vm_smoke_server/data/smoke_images/testing-data/02`（git 跟踪，jpg 走 LFS）；原 `data/test_sets/calibration_20260731` 路径仅为本机历史落点，二者内容一致。

## 采集流程

两次标定均为「九点标定自动扫点」：start → anchor 对齐（机械臂移到物块上方测 anchor_z，再回观察位）→ 按 3×3 网格逐点移动物块并拍照检测色块（confirmed/skipped）→ finish 拟合单应矩阵并热更新。

1. **source_area_obs/01**（RED，网格 ±10mm）
   - 10:30:06 start → 10:30:09 anchor（物块世界=(-651.2, 84.2)mm，anchor_z=0.2312m）
   - 10:30:11~10:30:25 首轮 9 点：点 3 skipped（颜色档案未检测到 RED 色块），其余 confirmed
   - 10:30:50~10:33:20 点 3 重扫 7 次，均 skipped（期间 10:32:31 曾做 source_area_obs/ORANGE 颜色采样，与 RED 档案无关）
   - 10:35:18 finish：**8 点**，重投影误差 0.091px
2. **target_area_obs/01**（GREEN，网格 ±40mm）
   - 10:39:22 start → 10:39:25 anchor（物块世界=(-695.2, -203.2)mm，anchor_z=0.2343m）
   - 10:39:28~10:39:50 九点全部 confirmed
   - 10:40:06 finish：**9 点**，重投影误差 0.133px

## 目录结构

```
02/
├── manifest.json                 # 两次标定元信息 + 照片匹配规则/异常 + 窗口内无关照片清单
├── source_area_obs/
│   ├── labels.json               # 9 个点的标注（含点 3 的 8 次尝试历史）
│   ├── homography_result.json    # finish 落地的单应结果副本
│   ├── point_{i}_px{u}x{v}.jpg   # confirmed 点照片（i=点序号 1-9，u/v=检测到的色块像素）
│   └── point_3_skipped_attempt{n}.jpg  # 点 3 八次尝试的照片（n=1 首轮，n=2..8 重扫）
└── target_area_obs/
    ├── labels.json
    ├── homography_result.json
    └── point_{i}_px{u}x{v}.jpg   # 9 张 confirmed 点照片
```

## 字段含义（labels.json）

- `index`：点序号 1-9，行优先；网格相对 anchor 的偏移为 `(+step,0,-step) × (+step,0,-step)`
- `status`：`confirmed`=检出色块并记录像素/世界坐标；`skipped`=未检出色块，无有效像素，不参与单应拟合
- `pixel_xy`：色块质心像素坐标（skipped 时为 null）
- `world_xy`：日志记录的世界坐标 mm（skipped 时为 null）
- `expected_world_xy`：按 anchor+网格推算的理论世界坐标（confirmed 点与 `world_xy` 一致或有 0.1mm 量化差；skipped 点供对照）
- `log_time`：该次尝试的 sweep 日志时间戳
- `attempts`：全部尝试历史（含重扫），`attempt` 从 1 起；**最终有效记录 = 最后一条 attempt**（finish 采用的那批）
- `source_photo` / `photo_dt_s`：匹配到的 `data/real/` 原始文件名及与日志时间的偏差（正常 0.19~0.24s）

## 照片匹配规则

sweep 日志时间 ≈ 拍照完成时间（VM CAPTURE 完成后才检色块写日志）。取 ±2s 窗口内最近照片；最近候选 >0.5s 记缺失，第二近候选 <1.0s 记不唯一。本次 25 条 sweep 记录全部唯一匹配，异常 0 条（见 `manifest.json.matching`）。

## 已知缺失 / 注意事项

- **source 点 3 无有效像素**：8 次尝试均因「颜色档案未检测到 RED 色块」skipped，照片都在（8 张），可作为「检测失败」负样本；该点未参与单应拟合，source 单应为 8 点拟合。打包后做过独立 HSV 阈值复核：8 张点 3 照片里 RED 色块其实都在，质心约 (1396,1378)px，与网格推算位置一致——检测失败确为颜色档案失效而非缺块；全部 confirmed 点复核质心与日志标注偏差 <10px。
- 时间窗口内另有 6 张照片不属于标定（`manifest.json.unrelated_photos_in_window`）：10:32:18 / 10:32:36 / 10:32:42 / 10:33:10 为点 3 排障期间手动拍照或颜色采样辅助帧（10:32:31 有一次 ORANGE 颜色采样），10:41:19 / 10:41:24 两张为后续业务运行拍摄。未收入本测试集。
- `data/real/_preview.jpg` 为 10:37:36 最后一次 preview 抓拍的覆盖式文件，与标定点无关。
