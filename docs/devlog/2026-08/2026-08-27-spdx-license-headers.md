# 2026-08-27 源码文件头批量注入 SPDX 声明（#727 building 侧）

## 变更内容

- 依据 #727（Apache-2.0 推荐项，承接 #564 协议切换），对 building 分支入库源码文件头批量注入单行 `SPDX-License-Identifier: Apache-2.0`，共 568 个文件，每文件恰好 +1/-0：
  - `.py` 470（含根 `scripts/` 2 个探针脚本）、`.js` 48、`.mjs` 11、`.vue` 26、`.html` 4、`.sh` 7（含 `.githooks/worktree-remove.sh`）、`.aubo` 2（AUBO Lua 脚本，`--` 注释）
  - 注释风格：py/sh 用 `#`、js/mjs/ts 用 `//`、vue/html 用 `<!-- -->`、css 用 `/* */`、aubo 用 `--`；shebang 保持首行、声明插在其后；保持 BOM 与换行风格（全仓目标文件无 BOM）
- 排除（不注入）：`src/simulator/web/static/vendor/`（第三方，自带各自 LICENSE/SPDX）、`src/embodied_agent/gui/frontend/dist/`（构建产物）、json/txt/env/requirements 等 config 数据、md 文档、`.github`/`.githooks`（除 worktree-remove.sh 外的 yaml/无扩展钩子）
- 注入脚本为临时一次性脚本（未入库），规则已落 #727 常开票 body 供 sim 侧复用

## 测试结果

- `git diff --numstat` 全量 568 文件均为 +1/-0，无行尾/编码扰动
- `ruff check`/`ruff format --check`（CI 全覆盖口径 src+tests）：通过；worktree 报 19 处错误与 building 基线逐条一致（tools/scripts/deploy 存量，非本次引入）
- `node --check` 全部 59 个 js/mjs 通过；`bash -n` 全部 7 个 sh 通过
- 纯注释插入零逻辑变更，未单独跑全量 pytest，交 CI 全量兜底

## 遗留 / 下一步

- #727 已转常开票（standing-guidance）：sim 分支待其施工稳定后同规则注入；新增文件模板/CI 检查规则待裁决
