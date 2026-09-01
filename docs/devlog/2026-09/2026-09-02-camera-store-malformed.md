# 2026-09-02 camera/store.py 畸形存档修复（issue #1039）

## 背景与核实结论

issue #1039 原票两条声称，复核结论如下（基于代码通读 + 8 项行为实证）：

- **声称 1（畸形 `cup_eccentricity_xy` 抛 IndexError）属实**：`#658` 引入偏心双触时，
  `_content_sha256` 内 `float(cup_eccentricity_xy[1])`（store.py:298）是 load 中唯一
  会抛 IndexError 的表达式，`#590` 既有的 except 元组当时未同步补 `IndexError`——
  load 契约「损坏 → None」被破坏，畸形 ecc 数组（`[]` / `[x]`）裸抛 IndexError 逃逸。
  经 `_validate_camera_model_file` → `RuntimeConfigError` 链时裸 IndexError 直接穿透，
  启动链（cli `prepare_runtime_config`）无整体 try，报错退化为 `IndexError: list index
  out of range`，一行定位不了「相机模型文件损坏」。
- **新发现同族逃逸**：JSON 顶层非 dict（如 `[1,2,3]`）时 `data.get(...)` 裸抛
  AttributeError（`#590` 起既有），一并修复。
- **声称 2（单边 null 平面存档静默判未标定）为误诊，不改**：单边 null 无法由本仓库
  写路径产生（`PlaneArchives.to_dict()` 写入时 `float(None)` 即抛 TypeError，两字段
  同存同空）；盘上出现必然来自外部改动 → `load()` 返回 None（TypeError 被元组捕获）
  → validate 链报「全局相机模型文件无效（指纹不符或格式损坏）」，不是静默判未标定。
  现行为正确，仅补回归测试锁定。

## 改动

- `src/embodied_agent/camera/store.py`：
  - `load()` 顶层补数据契约校验 `if not isinstance(data, dict): return None`
    （与 schema_version 检查同族，非异常兜底），消除 AttributeError 逃逸；
  - except 元组补 `IndexError`，把 `#658` 漏掉的解析失败族类型归队，恢复
    load 契约「损坏 → None」，validate 链正常转 `RuntimeConfigError`。
- `tests/embodied_agent/camera/test_camera_model_store.py`：增补畸形形态回归
  （先证伪后修复）——ecc 长度 0/1 → `load() is None` 且 validate 抛
  `RuntimeConfigError`；顶层非 dict → `load() is None`；单边 null 平面存档 →
  `load() is None` 且 validate 抛 `RuntimeConfigError`（锁定声称 2 正确行为）；
  ecc 长度 3 宽容解析现状锁定。

## 测试结果

- 受影响文件：`tests/embodied_agent/camera/test_camera_model_store.py` 24 项全过。
- CI 等效门禁（本地全绿）：
  - `ruff format --check`：377 文件已格式化；
  - `ruff check`：通过；
  - `pytest tests/embodied_agent/ tests/robot_protocol/ -n 4`：1785 通过 / 17 跳过。
    （前两轮全量各 1 例失败，均为 `vision/vm/test_vm_client.py::test_capture_returns_new_image`
    既有脆弱测试：`-n 4` 并行负载下新图未在 3s 轮询内落盘即返回空串，单跑/串行通过，
    与本次改动无关。）

## 遗留

- `vision/vm/test_vm_client.py::test_capture_returns_new_image` 在 `-n 4` 并行负载下
  偶发失败（拍照→落盘轮询竞态），建议另行开 issue 加固（不在本 PR 夹带无关改动）。
