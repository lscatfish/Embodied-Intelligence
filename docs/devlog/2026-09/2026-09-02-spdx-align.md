# 2026-09-02 building 侧 SPDX 声明补齐（#727 跟进）

## 背景

2026-08-27 的批量注入（#727 / PR #929）之后，`render/` 子包（#923/#925）、`native/simulator_optix/`（#924）等新模块陆续合入 building，文件头未带 SPDX。本次按 #727 注入规则补齐。

## 变更内容

- 全仓审计：644 个目标文件（#727 排除口径：vendor/dist/非源码），注入前 41 个缺失 → 注入后 0 缺失
- 对 41 个缺失文件逐行注入单行 `SPDX-License-Identifier: Apache-2.0`，每文件恰好 +1/-0：
  - `.py` 36 个（`#` 注释）：`native/simulator_optix/`（python 包 3 + tests 4）、`src/simulator/render/`（13 含 optix/webgl 子包）、`tests/simulator/render/`（13）、`tests/simulator/test_panel_optix_profile.py`、`tools/optix_probe/benchmark.py`
  - `.js`/`.mjs` 5 个（`//` 注释）：`src/simulator/web/static/scene/post/` 2 个、`tests/simulator/panel_js/` 3 个
- 全部无 shebang，声明置于首行；注入脚本为临时脚本（不入库）
- 提交拆分：native（7）/ sim（16）/ tests（14）/ tools（1）四个 `chore` 提交

## 测试结果

- `git diff --numstat`：41 文件全部 +1/-0，无行尾/编码/BOM 扰动
- `ruff check`：改动 py 全过；`ruff format --check`：35/36 已格式化
- `node --check`：5 个 js/mjs 全部通过
- 纯注释插入零逻辑变更，未跑全量 pytest（与 #727 首次注入口径一致，交 CI 兜底）

## 遗留 / 下一步

- `native/simulator_optix/python/simulator_optix/desc.py` 存在 building 基线既有格式债务（L128 长条件未按 ruff format 换行，基线即如此，非本次引入），未在本 PR 动格式，待 #727「CI 检查规则」裁决后统一处理
