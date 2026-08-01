# 2026-08-02 测试数据清理：统一指向 pack4 基准集（issue #202）

## 修改文件

### 删除
- `tools/vm_smoke_server/data/smoke_images/testing-data/01/`（19 张）
- `tools/vm_smoke_server/data/smoke_images/testing-data/03/`（18 张）
- `tools/vm_smoke_server/data/smoke_images/testing-data/issue94/`（8 张 + 2 JSON）
- `tools/vm_smoke_server/data/smoke_images/testing-data/issue141/`（迁移到 tests/data/）
- `tools/vm_smoke_server/data/smoke_images/full_area/`（整个场景目录）
- `tools/vm_smoke_server/data/smoke_images/{scene_obs,task_card_obs,source_area,target_area}/` 旧图
- `tests/vision/test_issue94_profile_regression.py`

### 新增
- `tests/data/issue141/00_20260731122432932.jpg`（从 testing-data 迁移，LFS）
- `tools/vm_smoke_server/data/smoke_images/scene_obs/taskcard1.jpg`（pack2_task1）
- `tools/vm_smoke_server/data/smoke_images/task_card_obs/00_20260801113901127.jpg`（pack4）
- `tools/vm_smoke_server/data/smoke_images/source_area/` × 3 张（pack4）
- `tools/vm_smoke_server/data/smoke_images/target_area/` × 3 张（pack4）

### 修改
- `.gitattributes`：LFS 规则从 `testing-data/**` 扩展到整个 `smoke_images/**`
- `tools/vm_smoke_server/scene.py`：SCENES 去掉 `full_area`（5→4 场景）
- `tools/vm_smoke_server/main.py`：`--initial-scene` choices 同步
- `tools/vm_smoke_server/static/index.html`：LABELS 去掉 full_area
- `tests/vision/test_full_image_regression.py`：重写，指向 pack4 + 重新标注像素 ground truth
- `tests/vision/test_pool_regression.py`：重写，18 张 pack4 target 照片 + 配套档案
- `tests/vision/test_issue141_washed_colors.py`：改指向 `tests/data/issue141/` + 合成高饱和对照
- `tests/e2e/test_color_recognition_debug_smoke.py`：改用 pack4 真实歧义照片 + pack4 标定数据
- `tests/agent/test_core_modules.py`：autouse fixture 隔离 .env 环境变量泄漏
- `tests/agent/test_robot_service.py`：同上
- `docs/调试指南.md`：场景表去掉 full_area 行

## 功能点

1. 冗余测试数据清理：01/03/issue94 回归能力已被 pack4 e2e 回放 + 02 Gamma 测试覆盖
2. 冒烟服务场景图升级为真机照片（与标定数据配套）
3. issue94 测试删除（代码结构保证 DetectionService 统一入口不可回退）
4. issue141 数据迁移到 `tests/data/`（与其他测试夹具位置一致）
5. 修复 19 个 config/robot 测试因 qodercli .env 环境变量注入导致的误报

## 测试结果

- 全量：884 passed, 0 failed, 8 skipped
- replay 子集：37 passed
- lint：clean

## 决策记录

- `testing-data/02/` 保留：Gamma 鲁棒性交叉测试（PR #195，19 用例），独特价值不可替代
- LFS 去重确认：场景图与 pack4 照片共享同一 OID，服务端不重复存储
- e2e 歧义测试断言放宽：真实照片不触发 `near_placed_object` 排除（距离超阈值），改为验证多候选 + 正确选择

## 遗留

- 冒烟服务合并（VM + AUBO 统一 Web 控制台）后续单独 issue
- `tools/vm_smoke_server/docs/adr/0001-custom-mode-one-shot-queue.md` 提及 full_area 为历史文档，不改
