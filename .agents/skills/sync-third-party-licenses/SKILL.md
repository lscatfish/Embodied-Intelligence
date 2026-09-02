---
name: sync-third-party-licenses
description: 全量审计项目第三方依赖许可证，把实测许可同步进 docs/THIRD_PARTY_LICENSES.md 与 native sidecar wheel 声明（盘点 uv.lock/前端/vendor/native 依赖 → 对照文档找缺口 → 核对分发边界与协议义务 → 补齐并构建验证 → 落档）。
disable-model-invocation: true
---

# sync-third-party-licenses

调用时机：依赖变更合入后（`pyproject.toml`/`package.json`/`uv.lock`/`vendor/`/`native/` 任一变化）、发布 wheel 或打包分发前、用户要求"检查/同步第三方许可"或"补 SPDX 声明"时。

本 skill 承接两份职责：**第三方许可同步**（主体流程）+ **SPDX 文件头声明维护**（#727 注入规则，见下节）。

## 唯一真相源

- 第三方许可：`docs/THIRD_PARTY_LICENSES.md`（§0 三类分发边界 A/B/C + §4 合规说明）。整个流程以**分发边界**为口径：先分清组件落在哪一类，再定许可义务。文档结构以实际为准，新增组件按对应 § 插入，不硬编码 § 编号。
- SPDX 声明：注入规则见下节（#727 关闭后本 skill 为唯一口径）。

## SPDX 声明维护（源自 #727）

规则：源码文件头加单行 `SPDX-License-Identifier: Apache-2.0`，每文件恰好 +1/-0。

- 注释风格：`.py`/`.sh` 用 `#`；`.js`/`.mjs`/`.ts` 用 `//`；`.vue`/`.html` 用 `<!-- -->`；`.css` 用 `/* */`；`.aubo`（AUBO Lua）用 `--`
- shebang 保持首行、声明插在其后；保持 BOM 与换行风格
- 排除：`vendor/`（第三方自带许可）、构建产物 `dist/`、json/txt/env/requirements/md 等非源码
- 执行时机：新增源码文件、新分支施工前、全仓注入后复查

## 前置

- 一律在 worktree 中操作（AGENTS.local 约定），完成后提交。
- 本流程是审计 + 补文档：发现缺口即补，不引入代码逻辑变更。

## 步骤 1：盘点全量清单

逐类枚举"实际使用"的第三方，得到 组件 → 版本 → 许可 清单：

- **Python**：`uv.lock` 全量包名 + 已装 dist-info 实测许可（`uv.lock` 无许可字段，以 `.venv` 的 METADATA `License-Expression` 为准）：
  ```bash
  grep '^name = ' uv.lock | sed 's/name = "//;s/"//' | sort
  python - << 'EOF'
  import re, glob
  for meta in glob.glob('.venv/Lib/site-packages/*.dist-info/METADATA'):
      txt = open(meta, encoding='utf-8', errors='replace').read()
      n = re.search(r'^Name:\s*(.+)$', txt, re.M); e = re.search(r'^License-Expression:\s*(.+)$', txt, re.M)
      print(f"{n.group(1):30s} {e.group(1) if e else '?'}")
  EOF
  ```
- **前端**：`src/embodied_agent/gui/frontend/package.json` 依赖 + node_modules 全量扫描 license 字段，挑出非宽松（MIT/BSD/ISC/BlueOak/CC0/Apache-2.0 之外的，含 copyleft/专有）项。
- **vendor**：`src/simulator/web/static/vendor/` 目录内第三方库的版本（`REVISION`/`package.json`）与 LICENSE 文件。
- **native wheel**：`native/simulator_optix/third_party/`（NIS 等随 wheel 分发组件）+ OptiX SDK / CUDA（构建期链接、静态链接组件）。
- **散落**：`deploy/linux/`、`kws/` 的 import 扫描，区分第三方与标准库/内部模块。

完成准则：每类得到完整清单，无目录遗漏。

## 步骤 2：对照文档找缺口

对每个实际组件，检查 `docs/THIRD_PARTY_LICENSES.md` 是否覆盖，三类缺口：
- **遗漏**：新增组件未出现——直接依赖未列 §1.1、copyleft 传递依赖未列 §1.2、vendor/native 未列 §3.x。
- **过期**：版本号与 `uv.lock`/`package-lock.json` 对不上。
- **错标**：许可证标错，以 PyPI/GitHub 官方与文件头 SPDX 为准重新核实。

非宽松项（GPL/专有/LGPL/MPL）必须逐条出现在文档中，不能落在"其余宽松许可"的概括里。

完成准则：清单 vs 文档的 diff 为空（无遗漏/过期/错标）。

## 步骤 3：核对协议义务（分发边界）

按 §0 三类边界逐项核对义务是否已满足：
- **A 类随仓分发**：vendor/NIS 保留各自许可，目录内 LICENSE/版权头满足署名义务；自产代码随 Apache-2.0，无需动作。
- **B 类安装期依赖**：纯源码分发（GitHub 仓库）无再分发义务；GPL（piper-tts）/专有（azure）须确认 §4 已记录打包触发预案。
- **wheel 内再分发**：MIT 编译进二进制须附全文（如 NIS）；专有组件（OptiX/CUDA）附使用声明并保留 NVIDIA 声明；CUDA 静态链接对照 EULA Attachment A 允许性。
- **LGPL/MPL 弱 copyleft**：动态链接/不改动其文件即合规，确认已在 §4 说明。

完成准则：每个非宽松项都有明确的分发边界结论。

## 步骤 4：补齐

- 改 `docs/THIRD_PARTY_LICENSES.md`：按 § 补条目、更新版本号、在"已闭环确认"追加本次结论；措辞与实测一致。
- 若 native wheel 组件变化：同步 `native/simulator_optix/THIRD_PARTY_LICENSES.txt`（含 MIT 全文 / 专有组件声明），必要时更新 `LICENSE`/`NOTICE` 与 `pyproject.toml` 的 `wheel.license-files`。
- 同步 `native/AGENTS.md` 目录地图与分发合规注记（模块文档同步规则）。

完成准则：文档与实测清单一致；改动保持纯文档/注释，无逻辑变更。

## 步骤 5：验证

- wheel 声明：`vsdev uv build --project native/simulator_optix --wheel`，解压确认 `.dist-info/licenses/` 含 LICENSE/NOTICE/THIRD_PARTY_LICENSES.txt。
- 版本核对：脚本比对文档 §1.1 版本与 `uv.lock`，应零差异。

完成准则：构建产物含声明、版本无过期、无逻辑变更。

## 步骤 6：落档

- devlog（`docs/devlog/<YYYY-MM>/`，按 AGENTS.md 格式记录新增/结果/遗留）。
- issue：发现缺口开 issue 记录结论；PR 关联全部相关 issue，为关联 issue 加 `completed`（常开票不加、不关闭）。

完成准则：devlog 与 issue/PR 已落，工作区干净。
